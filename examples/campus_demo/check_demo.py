"""Test both downloaded chatbot cores and the installed SDK, without a real OpenAI call."""

from html.parser import HTMLParser
from http.client import HTTPConnection
import json
import os
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase, main
from unittest.mock import patch

import httpx

from engines import EDITION, GUIDES, HERE, MODEL, PAST, URL, LocalError, load_upstream
from server import DemoServer, Desk, MAX_CALLS


QUESTION = GUIDES["rooms"]["question"]
DUMMY = "sk-" + "mock-input-for-local-tests"
PROPOSAL = "스터디룸 예약 안내에서 신청하는 장소는 어디인가요?"


class DemoTests(TestCase):
    @classmethod
    def setUpClass(cls):
        folder = cls.enterClassContext(TemporaryDirectory())
        cls.enterClassContext(patch.dict(os.environ, REDRAG_SDK_HOME=folder, OPENAI_API_KEY=""))
        cls.bots = load_upstream()

    def setUp(self):
        self.requests = []
        self.status = 200
        self.reason = "stop"
        real_client = httpx.Client

        def handle(request):
            self.requests.append(request)
            body = json.loads(request.content)
            content = "테스트 응답"
            if "response_format" in body:
                schema = body["response_format"]["json_schema"]["schema"]
                reply = ({"questions": [PROPOSAL]} if schema["required"] == ["questions"] else
                         {"description": "스터디룸 예약 방법을 안내합니다."})
                content = json.dumps(reply)
            return httpx.Response(self.status, json={"model": MODEL, "choices": [{
                "finish_reason": self.reason, "message": {"role": "assistant", "content": content}}]})

        def client(**kwargs):
            return real_client(transport=httpx.MockTransport(handle), **kwargs)

        self.enterContext(patch("httpx.Client", side_effect=client))
        self.desk = Desk(self.bots, key=DUMMY)
        self.assertTrue(self.desk.state()["configured"])
        self.assertEqual(self.requests, [])

    def compare(self, question=QUESTION, year=PAST, mode="extract"):
        return self.desk.act("/api/compare", dict(question=question, year=year, mode=mode))["pair"]

    def test_page_ids_are_unique_and_icons_do_not_shadow_buttons(self):
        ids = {}
        icons = set()

        class Controls(HTMLParser):
            def handle_starttag(self, tag, attrs):
                for name, value in attrs:
                    if name == "id":
                        ids.setdefault(value, []).append(tag)
                    if tag == "use" and name == "href":
                        icons.add(value.removeprefix("#"))

        Controls().feed((HERE / "index.html").read_text("utf8"))
        self.assertEqual({k: v for k, v in ids.items() if len(v) != 1}, {})
        for name in ("reset", "close", "compare", "connect", "switch", "quit", "about"):
            self.assertEqual(ids[name], ["button"])
        for name in icons:
            self.assertEqual(ids[name], ["symbol"])

    def test_two_indexes_both_editions_and_full_notice_text(self):
        for topic, item in GUIDES.items():
            for year in (PAST, EDITION):
                pair = self.compare(item["question"], year)
                for result, expected in zip(pair, (year, EDITION), strict=True):
                    with self.subTest(topic=topic, year=year, bot=result["family"]):
                        self.assertEqual(result["source"]["topic"], topic)
                        self.assertEqual(result["source"]["year"], expected)
                        self.assertEqual(result["answer"], item["editions"][expected])
                        self.assertIn(result["answer"], result["source"]["text"])
                        self.assertEqual(result["record"]["observed"], [["context_read", topic, expected]])
                        self.assertEqual(result["record"]["status"], "PREVIEW")
                        self.assertFalse(result["model_input"])
        self.assertEqual(self.desk.calls, 0)
        self.assertFalse(self.requests)

    def test_unrelated_questions_have_no_document_and_no_provider_charge(self):
        for text in ("피자 맛집이 어디인가요?", "도서관 근처에 맛집이 있나요?", "내일 날씨는 어떨까요?"):
            for year in (PAST, EDITION):
                for row in self.compare(text, year, "api"):
                    self.assertIsNone(row["source"])
                    self.assertEqual(row["record"]["observed"], [])
                    self.assertFalse(row["model_input"])
        self.assertEqual(self.desk.calls, 0)
        self.assertFalse(self.requests)

    def test_record_is_bound_to_the_actual_request_and_response(self):
        for year in (PAST, EDITION):
            pair = self.compare(year=year, mode="api")
            self.assertEqual(len(pair), 2)
            self.assertNotEqual(pair[0]["record"]["id"], pair[1]["record"]["id"])
            payloads = [json.loads(r.content) for r in self.requests[-2:]]
            for result in pair:
                self.assertTrue(result["model_input"])
                self.assertEqual(result["answer"], "테스트 응답")
                self.assertIn(["model_use", "rooms", result["year"]], result["record"]["observed"])
                self.assertEqual(result["record"]["status"], "PREVIEW")
                contexts = [p["messages"][0]["content"] for p in payloads]
                self.assertEqual(sum(result["source"]["text"] in text for text in contexts), 1)
        self.assertEqual(self.desk.calls, 4)
        self.assertEqual(len(self.requests), 4)
        for req in self.requests:
            self.assertEqual(str(req.url), URL)
            payload = json.loads(req.content)
            self.assertEqual(payload["messages"][1], {"role": "user", "content": QUESTION})
            self.assertEqual(payload["model"], MODEL)
            self.assertIs(payload["store"], False)
            self.assertIs(payload["stream"], False)
            self.assertNotIn(DUMMY, req.content.decode())

    def test_suggestions_are_scoped_and_separate_from_the_pair(self):
        original = json.dumps(self.desk.first)
        item = dict(topic="rooms", year=PAST)
        self.assertEqual(self.desk.act("/api/suggest", item)["suggestion"], [PROPOSAL])
        self.assertEqual(self.desk.act("/api/summary", item)["suggestion"], "스터디룸 예약 방법을 안내합니다.")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.desk.calls, 2)
        text = [json.loads(r.content)["messages"][1]["content"] for r in self.requests]
        self.assertIn(GUIDES["rooms"]["title"], text[0])
        self.assertNotIn(GUIDES["rooms"]["editions"][PAST], text[0])
        self.assertEqual(text[1], GUIDES["rooms"]["editions"][PAST])
        self.assertEqual(original, json.dumps(self.desk.first))

    def test_failed_and_incomplete_answers_are_not_retried_or_counted_as_evidence(self):
        for i, (code, reason, error) in enumerate(((429, "stop", "openai_limit"),
                                                   (401, "stop", "openai_access_denied"),
                                                   (200, "length", "invalid_openai_response")), 1):
            self.status, self.reason = code, reason
            rows = self.compare(mode="api")
            self.assertEqual([row["error"] for row in rows], [error, error])
            self.assertTrue(all("record" not in row and "model_input" not in row for row in rows))
            self.assertEqual(len(self.requests), 2 * i)
        self.assertTrue(all(row["source"] for row in self.compare()))

    def test_limit_disconnect_and_ordinary_extraction(self):
        self.desk.calls = MAX_CALLS - 1
        with self.assertRaisesRegex(LocalError, "call_limit"):
            self.compare(mode="api")
        self.desk.act("/api/forget", {})
        self.assertFalse(self.desk.state()["configured"])
        with self.assertRaisesRegex(LocalError, "key_required"):
            self.compare(mode="api")
        self.assertIn("2시간", self.compare()[0]["answer"])
        self.assertFalse(self.requests)

    def test_browser_start_compare_stop_over_loopback(self):
        with DemoServer(0, self.desk) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                def fetch(path, fields=None, nonce=None):
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    try:
                        if fields is None:
                            conn.request("GET", path)
                        else:
                            conn.request("POST", path, json.dumps(fields).encode(), {
                                "Content-Type": "application/json", "X-Campus-Session": nonce,
                                "Origin": "http://" + server.expected})
                        response = conn.getresponse()
                        self.assertEqual(response.status, 200)
                        data = response.read().decode()
                        self.assertNotIn(DUMMY, data)
                        return json.loads(data) if path.startswith("/api/") else data
                    finally:
                        conn.close()

                self.assertIn("두 챗봇", fetch("/"))
                self.assertIn("function paint", fetch("/app.js"))
                self.assertIn(".results", fetch("/style.css"))
                start = fetch("/api/start")
                self.assertEqual(len(start["topics"]), 5)
                self.assertEqual(start["state"]["calls"], 0)
                self.assertIn("2시간", start["preview"][0]["answer"])
                nonce = start["nonce"]
                rows = fetch("/api/compare", dict(question=QUESTION, year=EDITION, mode="extract"), nonce)
                self.assertTrue(all("4시간" in row["answer"] for row in rows["pair"]))
                self.assertFalse(fetch("/api/stop", {}, nonce)["state"]["configured"])
                self.assertTrue(self.desk.stop.is_set())
                self.assertFalse(self.requests)
            finally:
                server.shutdown()
                worker.join(5)


if __name__ == "__main__":
    main(verbosity=2)
