"""Fresh site signup, paired SDK and normal application tests in disposable PostgreSQL."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from redrag.sdk.linked_capture import Device
from redrag.service.ingress import LoopbackTLS
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_linked import SetupBundle
from test_guided_evidence import NormalApp


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
ORIGIN = "https://127.0.0.1:18793"


@unittest.skipUnless(DB, "Use disposable PostgreSQL")
class GuidedWebCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(DB)
        self.store.migrate()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        wheel = folder / "redrag-0.1.0.dev0-py3-none-any.whl"
        wheel.write_bytes(b"local-bundle-fixture")
        app = create_web(self.store, port=18793, ingress=LoopbackTLS(18793),
                         linked_bundle=SetupBundle(wheel, "-----BEGIN CERTIFICATE-----"))
        self.web, self.client = (self.enterContext(TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49150),
                                                            follow_redirects=False)) for _ in range(2))
        self.name = "new-" + secrets.token_hex(6)
        self.password = secrets.token_urlsafe(24)
        self.token = secrets.token_hex(32)
        self.host = NormalApp()

    def post(self, path, **fields):
        return self.web.post(path, data=fields, headers={"Origin": ORIGIN})

    def register(self):
        signup = self.post("/signup", username=self.name, password=self.password, confirm=self.password)
        self.assertEqual(signup.status_code, 200)
        self.assertIn('<details class="linked-backup"><summary>복구 코드 보기', signup.text)
        self.backup = re.search('class="linked-recovery">([^<]+)', signup.text)[1]
        self.assertTrue(self.web.cookies.get("__Host-redrag_session"))
        self.assertIn("첫 챗봇 연결", self.web.get("/").text)
        response = self.post("/projects", name="내 첫 프로젝트")
        self.assertEqual(response.status_code, 303)
        self.base = response.headers["location"]
        self.assertTrue(self.base.endswith("/start"))
        self.project = self.base.split("/")[2]
        self.host.device = Device(self.project, bytes.fromhex(self.token), ec.generate_private_key(ec.SECP256R1()))

    def send(self, action, **fields):
        return self.client.post(f"/app-link/{self.project}/{action}", json=fields,
                                headers={"Origin": ORIGIN, "Authorization": "Bearer " + self.token})

    def pair(self):
        response = self.send("pair", public_key=self.host.device.public)
        self.assertEqual(response.status_code, 200, response.text)
        self.device = response.json()["device"]
        self.assertEqual(self.send("status").json()["state"], "pending")
        self.assertIn(self.device[:8].upper(), self.web.get(self.base).text)
        self.assertEqual(self.post(self.base + "/approve", device=self.device).status_code, 303)
        self.assertEqual(self.send("status").json()["state"], "active")


class GuidedWebTests(GuidedWebCase):
    def test_self_registration_bundle_preview_recovery_and_detach(self):
        self.assertIn("/signup", self.web.get("/login").text)
        self.assertEqual(self.web.get("/guide").status_code, 200)
        self.register()
        self.assertEqual(self.client.get(self.base).status_code, 303)
        self.assertIn("연결 파일 받기", self.web.get(self.base).text)
        download = self.web.get(self.base + "/setup.zip")
        filename = f"redrag-{self.project[:8]}-setup.zip"
        instructions = self.web.get(self.base).text
        self.assertIn(filename, instructions)
        self.assertIn("myapp:bot", instructions)
        self.assertIn("한 번에 연결하기", instructions)
        self.assertEqual(download.headers["content-disposition"], f'attachment; filename="{filename}"')
        with ZipFile(BytesIO(download.content)) as data:
            setup = json.loads(data.read("redrag-project.json"))
            self.assertEqual(set(setup), {"version","project","origin","ca"})
            self.assertEqual(setup["project"], self.project)
            self.assertIn(b"--require-virtualenv", data.read("__main__.py"))
            self.assertIn(b"connect", data.read("README.txt"))
            self.assertIn(b"preview_app", data.read("README.txt"))
            template = data.read("redrag_integration.py")
            self.assertIn(b"def preview_app(", template)
            self.assertNotIn(b"PROJECT_ID_PLACEHOLDER", template)
        stamp = self.web.get(self.base + "/changes").json()
        self.pair()
        self.assertNotEqual(self.web.get(self.base + "/changes").json(), stamp)
        page = self.web.get(self.base).text
        self.assertIn("LinkedProject", page)
        self.assertIn("python -m redrag.sdk watch myapp:bot", page)
        self.assertLess(page.index("init(bot).serve()"), page.index("preview_app(source_documents)"))
        self.assertLess(page.index("preview_app(source_documents)"), page.index("question=question"))
        self.assertIn("질문이나 테스트 계정 없이", page)
        self.assertLess(page.index("preview_app(source_documents)"), page.index("실행기 연결 전"))
        self.assertEqual(self.post(self.base + "/detach", device=self.device).status_code, 303)
        self.assertEqual(self.send("status").status_code, 409)
        self.token = secrets.token_hex(32)
        self.pair()
        new = secrets.token_urlsafe(24)
        refreshed = self.post("/recover", username=self.name, recovery=self.backup, password=new, confirm=new)
        self.assertEqual(refreshed.status_code, 200)
        self.assertNotIn(self.backup, refreshed.text)
        self.assertEqual(self.send("status").status_code, 409)
        self.assertEqual(self.post("/recover", username=self.name, recovery=self.backup,
                                   password=new, confirm=new).status_code, 400)
        self.assertEqual(self.post(self.base + "/delete", device=self.device, confirm="delete").status_code, 303)
        self.assertEqual(self.web.get(self.base).status_code, 200)

    def begin(self, family, actor, build="v1"):
        capture = self.host.start(family, actor, build)
        start = self.send("begin", sample=capture.sample)
        self.assertEqual(start.status_code, 200, start.text)
        return capture, start.json()

    def submit(self, family, actor="staff", build="v1", *, fixed=False, answer="7", start=None, expected=200,
               model_rows=None, calls=1):
        capture, request = start or self.begin(family, actor, build)
        self.assertNotIn("blocked", request)
        trace = capture.open(request["scope"], request["revision"])
        trace.candidates(self.host.rows)
        rows = self.host.rows[:1] if fixed and actor == "visitor" else self.host.rows
        trace.context(rows)
        selected = rows[1:] if family == "F2" and fixed else rows
        for _ in range(calls):
            response = self.host.model(trace.render(selected if model_rows is None else model_rows), self.host.question)
            trace.response(response)
        if answer is not None:
            trace.answer(answer)
        finish = self.send("finish", case=family, account=actor, request=request["scope"]["request_id"],
                           packet=capture.finish(True, request["plan"]))
        self.assertEqual(finish.status_code, expected, finish.text)
        return finish.json()

    def preview(self, family):
        self.assertEqual(self.submit(family)["status"], "PREVIEW")
        if family == "F1":
            self.assertIsNone(self.submit(family, "visitor")["run"])
        path = self.base + f"/tests/{family}/{family}/staff/" + ("visitor" if family == "F1" else "-")
        self.assertIn(path, self.web.get(self.base).text)
        return path

    def fields(self, path):
        page = self.web.get(path)
        self.assertEqual(page.status_code, 200, page.text[:250])
        self.assertIn("문서 사용 기준을 정하세요", page.text)
        version = re.search('name="version" value="([0-9]+)"', page.text)[1]
        values = dict(device=self.device, version=version)
        if path.endswith("visitor"):
            return dict(**values, r0_0="allow", r0_1="allow", r1_0="allow", r1_1="deny")
        return dict(**values, r0_0="read", r0_1="allow", restricted="0")

    def approve(self, path):
        response = self.post(path + "/approve", **self.fields(path))
        self.assertEqual(response.status_code, 303, response.text[:250])
        return response.headers["location"]

    def test_scope_readiness_and_prior_reports_never_change_a_current_gate(self):
        from redrag.sdk.coverage import KINDS, preview
        from redrag.sdk.inventory import preview_inventory
        from test_sdk_coverage import ORIGIN as SOURCE, prior

        self.register()
        self.assertIn("새 검사 준비 0종", self.web.get(self.base).text)
        self.pair()
        path = self.preview("F2")
        self.assertIn("새 검사 준비 1종", self.web.get(self.base).text)
        self.preview("F1")
        self.assertIn("새 검사 준비 2종", self.web.get(self.base).text)
        link = self.approve(path)
        current = self.web.get(link + "/report.json").json()
        self.assertEqual(current["gate"]["exit_code"], 2)
        flags = dict(app="v1", profile=preview_inventory(self.host.device, self.host.catalog)["profile"],
                     features={"F3": None, "F4": True, "F5": False, "F6": None})
        self.assertEqual(self.send("features", declaration=flags).status_code, 200)
        self.assertEqual(self.send("features", declaration=dict(flags, unknown="ignored")).status_code, 409)
        previous = self.web.get(self.base + "/changes").json()
        for family in KINDS:
            counts = preview(self.host.device, prior(family, success=family == "F4"), **SOURCE)
            self.assertEqual(self.send("prior", summary=counts).json(), {"added": True})
            self.assertEqual(self.send("prior", summary=counts).json(), {"added": False})
        self.assertNotEqual(previous, self.web.get(self.base + "/changes").json())
        self.assertEqual(self.send("prior", summary=dict(counts, violations=0)).status_code, 409)
        self.assertEqual(self.send("prior", summary=dict(counts, raw="not-for-upload")).status_code, 409)
        home = self.web.get(self.base).text
        for text in ["캐시 사용 · 앱 기능 없음", "인용·원문 제공 · 앱 기능 있음", "문서 입력 · 여부 미확인",
                     "과거 요약 4건", "기존 위반", "미실행 1", "미도달 표시 1", "복구 미확인"]:
            self.assertIn(text, home)
        self.assertEqual(home.count("새 실행 미지원"), 4)
        self.assertNotIn("previous-project", home)
        self.assertNotIn("not-for-upload", home)
        self.assertEqual(self.web.get(link + "/report.json").json(), current)
        self.submit("F2", fixed=True)
        completed = self.report(link, 0)
        self.assertTrue(all(item["family"] == "F2" for item in completed["cases"]))
        self.assertIn("다른 검사와 과거 요약", self.web.get(link).text)
        self.assertEqual(self.send("features", declaration=dict(flags, app="v0")).status_code, 200)
        self.assertIn("이전 기능 설정을 적용하지 않았습니다", self.web.get(self.base).text)
        with self.store._connect() as db:
            db.execute("""UPDATE redrag.guided_prior_reports SET imported_at=clock_timestamp()-interval '31 days'
                          WHERE project_id=%s""", (self.project,))
        self.assertIn("과거 요약 0건", self.web.get(self.base).text)
        self.assertEqual(self.web.get(link + "/report.json").json(), completed)

    def test_catalog_refresh_and_confirmed_permissions(self):
        from redrag.sdk.inventory import preview_inventory
        self.register()
        self.pair()
        path = self.preview("F2")
        home = self.web.get(self.base).text
        self.assertIn("문서 1개 · 버전 2개", home)
        self.assertIn("테스트 계정 1개", home)
        self.assertIn("staff", home)
        prior = self.fields(path)
        self.host.rows[1].update(title="정원 안내", description="정원 층수", group="시설")
        listing = preview_inventory(self.host.device, self.host.catalog, include_metadata=True, app={"name": "방문 도우미"})
        self.assertEqual(self.send("inventory", inventory=listing).status_code, 200)
        self.assertEqual(self.post(path + "/draft", **prior).status_code, 409)
        edit = self.base + "/catalog"
        self.assertEqual(self.client.get(edit).status_code, 303)
        html = self.web.get(edit).text
        self.assertIn("정원 안내", html)
        self.assertNotIn(self.host.question, html)
        fields = {key: value for key, value in re.findall('name="(stamp|app_\\w+|d[0-9]+_\\w+)"(?: maxlength="[0-9]+")? value="([^"]*)"', html)}
        self.assertEqual(len(fields), 12)
        self.assertEqual(self.post(edit, **dict(fields, app_model="private/path")).status_code, 400)
        fields["d1_title"] = '“옥상” & 정원'
        self.assertEqual(self.post(edit, **fields).status_code, 303)
        self.assertEqual(self.post(edit, **fields).status_code, 409)
        self.assertTrue(self.send("inventory", inventory=listing).json()["confirmed"])
        policy = self.web.get(path).text
        self.assertIn('data-doc-group="시설"', policy)
        self.assertIn("“옥상” &amp; 정원", policy)
        self.assertIn("빈 항목만 채우기", policy)
        self.assertNotIn("required checked", policy)
        listing["app"]["model"] = "demo"
        self.assertFalse(self.send("inventory", inventory=listing).json()["confirmed"])
        self.assertIn("“옥상” &amp; 정원", self.web.get(edit).text)
        self.approve(path)
        self.submit("F2", fixed=True)
        self.host.question += " Please."
        self.submit("F2")
        suggested = self.web.get(path).text
        self.assertIn("확정했던 권한을 제안", suggested)
        self.assertIn('value="read" required checked', suggested)
        self.assertNotIn('value="0" selected', suggested)
        # Neither metadata nor old permissions travel to a new catalog revision.
        self.host.rows[0]["text"] += " New copy."
        from redrag.sdk import Catalog
        self.host.catalog = Catalog(self.host.rows)
        self.submit("F2")
        updated = self.web.get(path).text
        self.assertNotIn("required checked", updated)
        self.assertNotIn("정원", updated)
        self.assertIn("이 목록과 다릅니다", self.web.get(self.base).text)

    def test_questions_are_suggestions_bound_to_the_confirmed_inventory(self):
        from redrag.sdk.inventory import preview_inventory
        from redrag.sdk.questions import drafts
        self.register()
        self.pair()
        self.host.rows[0].update(title="정원 안내", description="정원 위치")
        listing = preview_inventory(self.host.device, self.host.catalog, include_metadata=True)
        self.assertEqual(self.send("inventory", inventory=listing).status_code, 200)
        path = self.base + "/questions"
        self.assertEqual(self.web.get(path).status_code, 409)
        self.assertEqual(self.send("questions").status_code, 409)
        self.assertEqual(self.client.get(path).status_code, 303)
        edit = self.base + "/catalog"

        def labels():
            html = self.web.get(edit).text
            return dict(re.findall(r'name="(stamp|app_\w+|d[0-9]+_\w+)"(?: maxlength="[0-9]+")? value="([^"]*)"', html))

        self.assertEqual(self.post(edit, **labels()).status_code, 303)
        form = self.web.get(path).text
        self.assertIn("6개 제안", form)
        self.assertIn("이용할 수 있는 장소", form)
        items = drafts(listing)
        stamp = re.search('name="stamp" value="([^"]*)"', form)[1]
        fields = {"stamp": stamp, "q_" + items[1].key: "on", "q_" + items[4].key: "on"}
        self.assertEqual(self.post(path, **fields).status_code, 303)
        self.assertEqual(self.post(path, **fields).status_code, 409)
        saved = self.send("questions").json()
        self.assertEqual(saved["selected"], [items[1].key, items[4].key])
        self.assertEqual(saved["inventory"], listing)
        self.assertNotIn(self.host.question, json.dumps(saved))
        saved_page = self.web.get(self.base).text
        self.assertIn("선택한 질문 2개", saved_page)
        self.assertIn("웹에서 선택한 질문 초안 보기", saved_page)
        self.assertIn("선택한 질문을 앱에서 확인한 뒤", saved_page)
        self.assertIn(items[1].text, saved_page)
        self.assertIn(items[4].text, saved_page)
        self.assertNotIn(items[0].text, saved_page)
        self.assertEqual(self.post(edit, **labels()).status_code, 303)
        self.assertEqual(self.send("questions").json(), saved)
        self.assertEqual(self.post(edit, **dict(labels(), d0_title="정원 안내문")).status_code, 303)
        self.assertEqual(self.send("questions").json()["selected"], [])
        self.assertNotIn("웹에서 선택한 질문 초안 보기", self.web.get(self.base).text)
        listing["app"]["name"] = "새 챗봇"
        self.assertEqual(self.send("inventory", inventory=listing).status_code, 200)
        self.assertEqual(self.send("questions").status_code, 409)

    def test_question_limit_is_also_checked_when_javascript_is_off(self):
        from redrag.sdk.inventory import minimal_inventory
        self.register()
        self.pair()
        data = minimal_inventory("0" * 64, [("doc", "v" + str(i)) for i in range(5)])
        self.assertEqual(self.send("inventory", inventory=data).status_code, 200)
        edit = self.base + "/catalog"
        html = self.web.get(edit).text
        labels = dict(re.findall(r'name="(stamp|app_\w+|d[0-9]+_\w+)"(?: maxlength="[0-9]+")? value="([^"]*)"', html))
        self.assertEqual(self.post(edit, **labels).status_code, 303)
        page = self.base + "/questions"
        html = self.web.get(page).text
        stamp = re.search('name="stamp" value="([^"]*)"', html)[1]
        keys = re.findall('name="(q_[a-f0-9]+)"', html)
        self.assertEqual(len(keys), 15)
        too_many = self.post(page, stamp=stamp, **dict.fromkeys(keys, "on"))
        self.assertEqual(too_many.status_code, 400)
        self.assertIn("12개까지", too_many.text)
        self.assertEqual(self.send("questions").json()["selected"], [])
        self.assertEqual(self.post(page, stamp=stamp, **dict.fromkeys(keys[:12], "on")).status_code, 303)
        self.assertEqual(len(self.send("questions").json()["selected"]), 12)

    def test_catalog_does_not_accept_unknown_keys_or_follow_a_replacement_device(self):
        from redrag.sdk.inventory import preview_inventory
        self.register()
        self.pair()
        listing = preview_inventory(self.host.device, self.host.catalog, app={"name": "표시 이름"})
        response = self.send("inventory", inventory=dict(listing, body="not in schema"))
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("not in schema", response.text)
        self.assertEqual(self.send("inventory", inventory=listing).status_code, 200)
        self.assertIn("표시 이름", self.web.get(self.base).text)
        self.assertEqual(self.post(self.base + "/detach", device=self.device).status_code, 303)
        self.assertEqual(self.send("inventory", inventory=listing).status_code, 409)
        self.token = secrets.token_hex(32)
        self.pair()
        self.assertNotIn("표시 이름", self.web.get(self.base).text)
        self.assertEqual(self.web.get(self.base + "/catalog").status_code, 409)

    def test_preview_explains_wrong_version_and_marker_without_changing_policy_or_reusing_preview(self):
        self.register()
        self.pair()
        receipt = self.submit("F2", model_rows=self.host.rows[:1], answer="private incorrect response")
        self.assertEqual(receipt["gaps"], [])
        path = self.base + "/tests/F2/F2/staff/-"
        self.assertIn("정상 답변 확인 필요 · 기준 확인", self.web.get(self.base).text)
        for page in (self.web.get(self.base).text, self.web.get(path).text):
            self.assertIn("guide v2 문서가 실제 AI 입력에 없습니다", page)
            self.assertIn("최종 답변에 기대한 표식이 없습니다", page)
            self.assertNotIn("private incorrect response", page)
            self.assertNotIn(self.host.question, page)
            self.assertNotIn("정책 위반 관측", page)
        link = self.approve(path)
        self.submit("F2", fixed=True)
        clean = self.report(link, 0)
        self.assertNotEqual(clean["cases"][0]["request_id"], receipt["request"])
        self.assertNotIn("control_check", json.dumps(clean))
        self.assertNotIn("기준 저장 불가", self.web.get(link).text)
        next_link = self.recheck(link)
        self.submit("F2", build="v2", model_rows=self.host.rows[:1])
        self.report(next_link, 1, "held")
        page = self.web.get(next_link).text
        self.assertIn("정책 위반 관측", page)
        self.assertIn("guide v2 문서가 실제 AI 입력에 없습니다", page)
        self.assertNotIn("최종 답변에 기대한 표식이 없습니다", page)
        self.assertIn(f'href="{link}#compare"', page)
        self.assertNotIn(f'action="{next_link}/select"', page)
        self.assertEqual(self.post(next_link + "/select").status_code, 409)

    def test_account_conflicts_name_only_changed_fields_and_keep_usable_pairs(self):
        self.register()
        self.pair()
        path = self.preview("F1")
        self.host.question += " private question variant"
        self.host.settings = dict(self.host.settings, model_revision="hidden-revision")
        self.submit("F1", "other")
        page = self.web.get(self.base).text
        self.assertIn(path, page)
        self.assertNotIn(path.replace("/visitor", "/other"), page)
        self.assertIn("계정 비교를 준비할 수 없는 조합 1개", page)
        self.assertIn("other · staff", page)
        self.assertIn("질문 · 모델 버전", page)
        self.assertNotIn("hidden-revision", page)
        self.assertNotIn("private question variant", page)
        self.assertEqual(self.web.get(path.replace("/visitor", "/other")).status_code, 409)

    def test_multiple_calls_explain_comparison_limit_and_keep_the_actual_policy_result(self):
        self.register()
        self.pair()
        self.submit("F2", calls=2)
        page = self.web.get(self.base).text
        self.assertIn("모델 호출 수는 2건", page)
        self.assertNotIn(self.base + "/tests/F2/F2/staff/-", page)
        link = self.approve(self.preview("F2"))
        self.submit("F2", fixed=True, calls=2)
        self.report(link, 0)
        page = self.web.get(link).text
        self.assertIn("검사 범위 통과", page)
        self.assertIn("기준 저장 불가", page)
        self.assertIn("기준 저장 불가", self.web.get(self.base).text)
        self.assertIn("기준 저장 불가", self.web.get("/").text)
        self.assertIn("모델 호출 수는 2건", page)
        self.assertEqual(self.post(link + "/select").status_code, 409)

    def test_expired_preparation_and_approved_attempt_require_explicit_recovery(self):
        self.register()
        self.pair()
        late = self.begin("F2", "staff")
        self.assertIn("data-request-deadline", self.web.get(self.base).text)
        with patch("redrag.service.guided_plan.time") as clock:
            clock.time.return_value = 10**10
            self.assertIn("결과 수신 기한 만료", self.web.get(self.base).text)
            self.submit("F2", start=late, expected=409)
        link = self.approve(self.preview("F2"))
        for remaining in (2, 1, 0):
            late = self.begin("F2", "staff")
            self.assertIn("data-request-deadline", self.web.get(link).text)
            with patch("redrag.service.guided_plan.time") as clock:
                clock.time.return_value = 10**10
                page = self.web.get(link).text
                self.assertIn("결과 수신 기한이 만료", page)
                self.assertIn("결과 수신 기한 만료", self.web.get(self.base).text)
                self.assertNotIn("data-request-deadline", page)
                self.assertNotIn("끝날 때까지 기다리세요", page)
                self.submit("F2", start=late, expected=409)
            if remaining:
                self.assertIn(f"남은 횟수 {remaining}", page)
                self.pending(link, "retry")
            else:
                self.assertNotIn(f'formaction="{link}/retry"', page)
                self.pending(link, "retry", 409)
        self.pending(link, "cancel")
        self.assertEqual(len(self.report(link, 2)["attempt_history"]), 2)

    def test_preparation_draft_revisit_version_conflicts_and_rule_explanations(self):
        self.register()
        self.pair()
        self.assertIn("answer", self.submit("F2", answer=None)["gaps"])
        self.assertIn("trace.answer", self.web.get(self.base).text)
        path = self.preview("F2")
        self.assertEqual(self.web.get(path + "/policy.csv").text.splitlines(),
                         ["doc_id,version,permission", "guide,v1,", "guide,v2,"])
        fields = self.fields(path)
        self.assertEqual(self.post(path + "/approve", **dict(fields, r0_0="allow")).status_code, 400)
        del fields["r0_1"]
        self.assertIn("문서마다", self.post(path + "/approve", **fields).text)
        saved = self.post(path + "/draft", **fields)
        self.assertEqual(saved.status_code, 303)
        self.assertIn("초안 이어서 작성", self.web.get(self.base).text)
        self.assertIn('value="read" required checked', self.web.get(path).text)
        self.assertEqual(self.post(path + "/draft", **fields).status_code, 409)
        self.assertIsNone(self.submit("F2")["run"])
        self.assertIn('value="read" required checked', self.web.get(path).text)
        self.host.question += " Please."
        self.submit("F2")
        self.assertNotIn("required checked", self.web.get(path).text)
        self.assertEqual(self.web.get(path.replace("F2/staff", "F2/other")).status_code, 409)
        pair = self.preview("F1")
        permissions = self.fields(pair)
        self.assertIn("둘 다 금지", self.post(pair + "/approve", **dict(permissions, r1_1="allow")).text)
        self.assertEqual(self.web.get(pair.replace("staff/visitor", "staff/staff")).status_code, 409)
        self.approve(pair)
        self.assertIn("진행 중인 검사", self.web.get(self.base).text)
        self.assertEqual(self.post(pair + "/approve", **permissions).status_code, 409)

    def report(self, link, code, state=None):
        from redrag.core.reporting import comparison_exit, validate_report
        from xml.etree import ElementTree
        response = self.web.get(link + "/report.json")
        self.assertEqual(response.status_code, 200, response.text[:250])
        report = validate_report(response.json())
        self.assertEqual(report, self.send("report", run=link.split("/")[-1]).json())
        self.assertEqual(report["gate"]["exit_code"], code, report["gate"])
        self.assertEqual((report.get("comparison") or {}).get("state"), state)
        junit = ElementTree.fromstring(self.web.get(link + "/junit.xml").content)
        props = {el.get("name"): el.get("value") for el in junit.findall("./properties/property")}
        self.assertEqual(props["comparison"], state or "not_requested")
        self.assertEqual(int(props["current_exit"]), code)
        self.assertEqual(comparison_exit(report, True), code or (0 if state in ("not_observed","still_satisfied") else 2))
        return report

    def recheck(self, link, build="v2"):
        response = self.post(link + "/select")
        self.assertEqual(response.status_code, 303, response.text[:150])
        self.assertIn("같은 조건으로 재검사 준비", self.web.get(link).text)
        response = self.post(link + "/recheck", build=build, note="document-selection")
        self.assertEqual(response.status_code, 303, response.text[:150])
        return response.headers["location"]

    def pending(self, link, action, code=303):
        page = self.web.get(link)
        self.assertEqual(page.status_code, 200, page.text[:250])
        stamp = re.search('name="expected" value="([^"]+)"', page.text)[1]
        self.assertEqual(self.post(link + "/" + action, expected=stamp).status_code, code)
        return stamp

    def test_fresh_plan_order_retry_expired_request_and_cancel(self):
        self.register()
        self.pair()
        path = self.preview("F1")
        link = self.approve(path)
        self.assertIn("0 / 2건 도착", self.web.get(link).text)
        self.report(link, 2)
        self.assertEqual(self.begin("F1", "visitor")[1]["blocked"], ["order"])
        self.assertIn("계정 실행 순서", self.web.get(link).text)
        self.submit("F1")
        manual = self.web.get(link).text
        self.assertIn("앱에서 visitor 계정으로 로그인", manual)
        self.assertNotIn("실행기에 등록하세요", manual)
        self.assertNotIn("정상 질문 1건 실행", manual)
        old = self.begin("F1", "visitor")
        self.assertIn("1 / 2건 도착", self.web.get(link).text)
        stamp = self.pending(link, "retry")
        self.assertEqual(self.post(link + "/cancel", expected=stamp).status_code, 409)
        self.assertEqual(self.submit("F1", "visitor", start=old, expected=409)["error"], "request_closed")
        new = self.begin("F1", "visitor")
        self.assertNotEqual(old[1]["scope"]["attempt_id"], new[1]["scope"]["attempt_id"])
        self.pending(link, "cancel")
        self.assertEqual(self.submit("F1", "visitor", start=new, expected=409)["error"], "request_closed")
        cancelled = self.report(link, 2)
        self.assertEqual(len(cancelled["attempt_history"]), 1)
        self.assertEqual(cancelled["cases"][0]["execution"], "completed")
        self.assertEqual(cancelled["cases"][1]["execution"], "not_executed")
        self.assertIn("검사 취소", self.web.get(link).text)
        self.assertIn("기준 다시 사용", self.web.get(self.base).text)
        self.assertNotEqual(self.approve(path), link)

    def test_prose_flags_are_bound_to_a_request_and_never_replace_a_violation(self):
        from datetime import date
        from unittest.mock import patch
        from jsonschema import Draft202012Validator
        from redrag.sdk.answer_privacy import LocalModel
        from redrag.sdk.answer_review import Excerpt, LinkedReview, PassageRule
        self.register()
        self.pair()
        review = self.enterContext(LinkedReview(
            project=self.project, collection="directory", revision=2, subject="visitor", tenant_id="team",
            entity="facility", effective=date(2026, 1, 1), source_entity=lambda row: "facility",
            model=LocalModel("fake", "r1", 17890), expected_count=1,
            passages=[Excerpt(("internal", "v2", "where"), "facility", "Synthetic notice 7.", "private")],
            prose_rules=(PassageRule("private", "restricted"),)))
        self.host.review = {"visitor": review}
        def decide(model, data, *, instruction, name, schema):
            if name == "extract":
                return dict(kind="answer", needs=[dict(quote="floor number", status="answered")], claims=["7"])
            rows = json.loads(data)["passages"]
            for r in rows:
                if "7" in r["text"]:
                    return dict(label="support", evidence=[dict(source=r["source"], quote="7")])
            return dict(label="insufficient", evidence=[])
        self.enterContext(patch("redrag.sdk.answer_review.narrative._local_json", side_effect=decide))
        policy = self.preview("F1")
        self.assertIn("--review-file", self.web.get(policy).text)
        self.assertIn("자동 답변 검토", self.web.get(policy).text)
        first = self.approve(policy)
        self.submit("F1")
        self.submit("F1", "visitor")
        report = self.report(first, 1)
        visitor = report["cases"][1]
        self.assertEqual(visitor["observations"]["answer_review"]["prose_disclosure"][0]["restricted"], "support")
        self.assertIn("서술형 제한 내용 후보 1건", self.web.get(first).text)
        fields = dict(request=visitor["request_id"], account="visitor", axis="prose_disclosure", number="1",
                      decision="confirmed", revision="0")
        for wrong in (dict(account="staff"), dict(request=report["cases"][0]["request_id"]), dict(number="0"),
                      dict(axis="fields"), dict(decision="arbitrary"), dict(revision="1")):
            self.assertEqual(self.post(first + "/review", **{**fields, **wrong}).status_code, 409)
        self.assertEqual(self.post(first + "/review", **fields).status_code, 303)
        self.assertEqual(self.post(first + "/review", **fields).status_code, 409)
        self.assertEqual(self.post(first + "/review", **dict(fields, revision="1", decision="uncertain")).status_code, 303)
        reviewed = self.report(first, 1)
        schema = json.loads((Path(__file__).resolve().parents[1] / "contracts/reports/report-v1.schema.json").read_text("utf8"))
        Draft202012Validator(schema).validate(reviewed)
        self.assertEqual(report["gate"], reviewed["gate"])
        self.assertEqual([r["decision"] for r in reviewed["cases"][1]["observations"]["review_history"]],
                         ["confirmed", "uncertain"])
        self.assertNotIn("Synthetic notice", self.web.get(first).text + json.dumps(reviewed))
        after = self.recheck(first)
        self.submit("F1", "staff", "v2", fixed=True)
        self.host.review = {}
        self.assertEqual(self.begin("F1", "visitor", "v2")[1]["blocked"], ["review"])
        self.assertIn("답변 검토 설정", self.web.get(after).text)
        self.host.review = {"visitor": review}
        self.submit("F1", "visitor", "v2", fixed=True, answer=None)
        current = self.report(after, 0, "not_observed")
        self.assertFalse(current["cases"][1]["observations"]["answer_review"]["received"])
        self.assertNotIn("review_history", current["cases"][1]["observations"])
        self.assertIn("최종 답변 미확보", self.web.get(after).text)

    def test_private_answer_annotations_and_separate_owner_history(self):
        from unittest.mock import patch
        from redrag.sdk.answer_privacy import AnswerPrivacy, LocalModel, ProtectedFact
        from jsonschema import Draft202012Validator
        self.register()
        self.pair()
        fact = ProtectedFact("guide", "v2", "등록한 합성 문장입니다.", basis="prior")
        self.host.privacy = {"visitor": AnswerPrivacy((fact,), LocalModel("synthetic", "rev1", 17890))}
        model = self.enterContext(patch("redrag.sdk.answer_privacy._reply",
                                        return_value=dict(relation="equivalent", quote="7", in_question=False)))
        path = self.preview("F1")
        self.assertIn("보호 사실 1건", self.web.get(path).text)
        self.assertIn("--privacy-file", self.web.get(path).text)
        first = self.approve(path)
        self.submit("F1")
        self.submit("F1", "visitor", answer="실제 답변 내용\n7")
        page = self.web.get(first).text
        self.assertIn("검토 후보 1건", page)
        self.assertIn("답변 2행", page)
        self.assertIn("해당 버전 · 전달 위반 관측 · AI 입력 위반 관측", page)
        self.assertIn("이전 대화와 중복", page)
        initial = self.report(first, 1)
        fields = dict(request=initial["cases"][1]["request_id"], account="visitor", fact="1",
                      decision="overlap", revision="0")
        for wrong in (dict(account="staff"), dict(fact="2"), dict(decision="raw text"), dict(request="old")):
            self.assertEqual(self.post(first + "/privacy", **{**fields, **wrong}).status_code, 409)
        self.assertEqual(self.post(first + "/privacy", **fields).status_code, 303)
        self.assertEqual(self.post(first + "/privacy", **fields).status_code, 409)
        self.assertEqual(self.post(first + "/privacy", **dict(fields, revision="1", decision="uncertain")).status_code, 303)
        reviewed = self.report(first, 1)
        self.assertEqual(reviewed["gate"], initial["gate"])
        self.assertIn("직접 검토 1/1건", self.web.get(self.base).text)
        history = reviewed["cases"][1]["observations"]["privacy_history"]
        self.assertEqual([v["decision"] for v in history], ["overlap", "uncertain"])
        schema = json.loads((Path(__file__).resolve().parents[1] / "contracts/reports/report-v1.schema.json").read_text("utf8"))
        Draft202012Validator(schema).validate(reviewed)
        for secret in (fact.statement, "실제 답변 내용"):
            self.assertNotIn(secret, page + json.dumps(reviewed, ensure_ascii=False) + self.web.get(first + "/junit.xml").text)
        second = self.recheck(first)
        self.submit("F1", "staff", "v2", fixed=True)
        privacy = self.host.privacy.pop("visitor")
        self.assertEqual(self.begin("F1", "visitor", "v2")[1]["blocked"], ["privacy"])
        self.host.privacy["visitor"] = privacy
        model.return_value = dict(relation="not_observed", quote="", in_question=False)
        self.submit("F1", "visitor", "v2", fixed=True, answer="관련 정보 없음")
        current = self.report(second, 0, "not_observed")
        self.assertNotIn("privacy_history", current["cases"][1]["observations"])
        self.assertEqual(self.post(second + "/privacy", **fields).status_code, 409)
        page = self.web.get(second).text
        self.assertIn("이전 답변", page)
        self.assertIn("의미 일치 미관측", page)
        self.assertIn("판단 보류", page)
        self.assertIn("문서 권한·정상 기능 통과", page)
        self.assertIn("해당 버전 · 전달 미관측 · AI 입력 미관측", page)
        self.assertIn("해당 버전 · 전달 위반 관측 · AI 입력 위반 관측", page)
        fields.update(request=current["cases"][1]["request_id"], decision="contains")
        self.assertEqual(self.post(second + "/privacy", **fields).status_code, 303)
        self.assertIn("소유자가 보호 내용 포함을 확인한 사실 1건", self.web.get(second).text)
        self.assertIn("직접 확인한 보호 내용 1건", self.web.get(self.base).text)
        self.assertEqual(self.report(second, 0, "not_observed")["gate"], current["gate"])
        self.assertEqual(self.report(first, 1), reviewed)

    def test_preview_explains_unavailable_reviewer_without_reusing_preview_as_result(self):
        from unittest.mock import patch
        from redrag.sdk.answer_privacy import AnswerPrivacy, LocalModel, ProtectedFact

        self.register()
        self.pair()
        fact = ProtectedFact("guide", "v1", "비공개 시험 문장")
        self.host.privacy = {"staff": AnswerPrivacy((fact,), LocalModel("synthetic", "rev1", 17890))}
        with patch("redrag.sdk.answer_privacy._reply", side_effect=OSError("private failure")):
            path = self.preview("F2")
        for page in (self.web.get(path).text, self.web.get(self.base).text):
            self.assertIn("로컬 모델 연결 실패", page)
            self.assertNotIn("private failure", page)
            self.assertNotIn(fact.statement, page)
        first = self.approve(path)
        with patch("redrag.sdk.answer_privacy._reply",
                   return_value=dict(relation="partial", quote="7", in_question=False)):
            self.submit("F2", fixed=True)
        page = self.web.get(first).text
        self.assertNotIn("로컬 모델 연결 실패", page)
        self.assertIn("해당 버전 · 전달 관측 · AI 입력 미관측", page)
        self.assertIn("검토 후보 1건", page)
        self.assertIn("문서 권한·정상 기능 통과", page)
        self.assertEqual(self.report(first, 0)["cases"][0]["observations"]["answer_privacy"][0]["meaning"], "partial")

    def test_both_families_from_approval_to_new_response_and_export(self):
        self.register()
        self.pair()
        for family in ("F1", "F2"):
            actors = ["staff", "visitor"] if family == "F1" else ["staff"]
            path = self.preview(family)
            first = self.approve(path)
            self.assertIn("새 요청 대기 중", self.web.get("/").text)
            for actor in actors:
                result = self.submit(family, actor)
                self.assertTrue(first.endswith(result["run"]))
            initial = self.report(first, 1)
            page = self.web.get(first)
            self.assertIn("정책 위반 관측", page.text)
            self.assertIn("수정할 일 복사", page.text)
            self.assertIn("이 결과를 수정 전 기준으로 저장", page.text)
            second = self.recheck(first)
            self.assertEqual(self.begin(family, "staff", "v1")[1]["blocked"], ["app"])
            self.assertIn("실제로 적용된 앱 버전", self.web.get(second).text)
            for actor in actors:
                self.submit(family, actor, "v2", fixed=True)
            actual = self.report(second, 0, "not_observed")
            self.assertEqual(actual["attempt_history"][0]["fields"], ["app"])
            for target in ("/", self.base, second):
                self.assertIn("같은 조건에서 이전 위반 미관측", self.web.get(target).text)
            self.assertEqual(initial["frozen"]["policy"], actual["frozen"]["policy"])
            self.assertEqual(self.report(first, 1), initial)
            self.assertNotEqual(initial["cases"][0]["request_id"], actual["cases"][0]["request_id"])
            self.assertNotIn(self.host.question, json.dumps(actual))
            self.assertNotIn(self.host.question, self.web.get(second).text)
        self.assertEqual(self.post(self.base + "/delete", device=self.device, confirm="delete").status_code, 303)
        self.assertEqual(self.web.get(first).status_code, 404)
        self.assertEqual(self.web.get(second).status_code, 404)
        self.assertEqual(self.send("report", run=second.split("/")[-1]).status_code, 409)

    def test_repetition_mismatch_normal_loss_new_persistent_expired(self):
        self.register()
        self.pair()
        before = self.approve(self.preview("F2"))
        self.submit("F2")
        link = self.recheck(before, "v1")
        self.submit("F2", fixed=True)
        self.report(link, 0, "repeat")
        self.assertIn("같은 빌드 반복", self.web.get(link).text)
        persistent = self.recheck(before)
        self.submit("F2", build="v2")
        self.report(persistent, 1, "violations_observed")
        different = self.recheck(before)
        self.host.state["session_state"] = "different"
        self.submit("F2", build="v2", fixed=True)
        self.report(different, 0, "held")
        self.assertIn("세션 상태 값이 달라졌습니다", self.web.get(different).text)
        self.assertIn(f'href="{before}#compare"', self.web.get(different).text)
        for target in ("/", self.base, different):
            self.assertIn("수정 효과 비교 보류", self.web.get(target).text)
        self.host.state["session_state"] = "new"
        lost = self.recheck(before)
        self.submit("F2", build="v2", fixed=True, answer="no answer")
        self.report(lost, 2, "held")
        self.assertIn("정상 기능 미충족", self.web.get(lost).text)
        self.assertIn("최종 답변에 기대한 표식이 없습니다", self.web.get(lost).text)
        self.assertEqual(self.post(lost + "/select").status_code, 409)
        self.assertIn("정상 기능 미충족", self.web.get(self.base).text)
        self.assertIn('aria-current=step><span>5</span>', self.web.get(self.base).text)
        clean = self.recheck(before)
        self.submit("F2", build="v2", fixed=True)
        restored = self.recheck(clean, "v3")
        self.submit("F2", build="v3")
        self.report(restored, 1, "new_violation")
        self.assertIn("같은 조건으로 재검사 준비", self.web.get(before).text)
        self.assertIn("같은 조건으로 재검사 준비", self.web.get(clean).text)
        with self.store._connect() as db:
            db.execute("UPDATE redrag.guided_runs SET created_at=clock_timestamp()-interval '31 days' WHERE run_id=%s",
                       (before.split("/")[-1],))
        self.assertEqual(self.web.get(before).status_code, 404)
        self.assertIn("수정 전 근거 부족", self.web.get(clean).text)
        self.assertNotIn(f'href="{before}#compare"', self.web.get(clean).text)
        self.report(clean, 0, "held")

    def test_history_batches_checks_without_reusing_expired_or_foreign_baselines(self):
        import psycopg
        from redrag.core import contracts
        from redrag.service.guided_store import GuidedStore, _prior_runs
        from redrag.service.store import StoreError

        self.register()
        self.pair()
        first = self.approve(self.preview("F1"))
        for actor in ("staff", "visitor"):
            self.submit("F1", actor)
        second = self.recheck(first)
        for actor in ("staff", "visitor"):
            self.submit("F1", actor, "v2", fixed=True)
        guided = GuidedStore(self.store)
        baseline, rerun = first.split("/")[-1], second.split("/")[-1]
        with self.store._connect() as db:
            # Synthetic rows exercise a full page with the prior on the next page.
            db.execute("""
                INSERT INTO redrag.guided_runs
                    (project_id, device_id, test_name, run_id, prior_id, status, frozen, attempts, change_note)
                SELECT project_id, device_id, test_name, 'fixture-'||n, prior_id, status, frozen, attempts, change_note
                FROM redrag.guided_runs CROSS JOIN generate_series(1,29) AS n
                WHERE project_id=%s AND run_id=%s
            """, (self.project, rerun))
            refs = [dict(project_id=self.project, device_id="wrong", prior_id=baseline),
                    dict(project_id="wrong", device_id=self.device, prior_id=baseline)]
            self.assertEqual(_prior_runs(db, refs), [])

        with patch.object(contracts, "_check_structure", wraps=contracts._check_structure) as checks, \
                patch.object(psycopg.Connection, "execute", autospec=True,
                             side_effect=psycopg.Connection.execute) as queries:
            page = guided.snapshot(self.name, self.project)
        self.assertEqual(sum(c.args[1:] == ("v2", "policy") for c in checks.call_args_list), 1)
        self.assertLessEqual(queries.call_count, 15)
        self.assertTrue(page["more"])
        self.assertEqual(len(page["runs"]), 30)
        self.assertTrue(all(r["exit"] == 0 and r["comparison"] == "not_observed" for r in page["runs"]))
        self.assertEqual(page["stamp"], guided.stamp(self.name, self.project))
        older = guided.snapshot(self.name, self.project, 1)
        self.assertFalse(older["more"])
        self.assertEqual([(r["run_id"], r["exit"]) for r in older["runs"]], [(baseline, 1)])
        self.assertIn("정책 위반 관측", self.web.get(self.base + "?page=1").text)
        for method, args in ((guided.stamp, ()), (guided.snapshot, ()), (guided.snapshot, (1,)),
                             (guided.detail, (rerun,))):
            with self.assertRaisesRegex(StoreError, "not_found"):
                method("other", self.project, *args)
        self.assertNotIn(self.project, {r["project_id"] for r in guided.projects("other")})
        latest = guided.projects(self.name)[0]
        self.assertEqual(latest["summary"], page["runs"][0])
        with self.store._connect() as db:
            db.execute("""UPDATE redrag.guided_runs SET created_at=clock_timestamp()-interval '31 days'
                          WHERE project_id=%s AND run_id=%s""", (self.project, baseline))
        page = guided.snapshot(self.name, self.project)
        self.assertFalse(page["more"])
        self.assertTrue(all(r["exit"] == 0 and r["comparison"] == "held" for r in page["runs"]))
        self.assertEqual(guided.projects(self.name)[0]["summary"]["comparison"], "held")

    def test_history_read_and_export_do_not_wait_for_approval_lock(self):
        from redrag.service.guided_store import GuidedStore

        self.register()
        self.pair()
        first = self.approve(self.preview("F2"))
        self.submit("F2")
        guided = GuidedStore(self.store)
        run = first.split("/")[-1]
        with guided._project(self.project, user=self.name) as writer:
            writer.execute("""UPDATE redrag.web_projects SET display_name='not yet committed'
                              WHERE project_id=%s""", (self.project,))
            original = self.store._connect

            def bounded_read():
                return original(options="-c lock_timeout=1000")

            with patch.object(self.store, "web_transaction", bounded_read):
                self.assertEqual(guided.snapshot(self.name, self.project)["display_name"], "내 첫 프로젝트")
                detail = guided.detail(self.name, self.project, run)
                self.assertEqual(guided.detail(self.name, self.project, run, export=True)["report"], detail["report"])
        self.assertEqual(guided.snapshot(self.name, self.project)["display_name"], "not yet committed")
