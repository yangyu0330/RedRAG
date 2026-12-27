"""The directory is a projection, never the authority for a policy decision."""

import hmac
import html
import json
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from test_suite_web import SuiteCase

from redrag.core.provenance import canonical, digest
from redrag.sdk.ledger import LocalError, fingerprint
from redrag.sdk.suite_inventory import (
    MAX_BATCH_BYTES,
    MAX_BATCH_PAGES,
    Corpus,
    check_page,
)
from redrag.service import suite_inventory as directory


def record(n, *, change="", group=None, version="v1"):
    return {
        "doc_id": f"doc{n:05d}",
        "version": version,
        "group": group or f"team-{n % 2}",
        "chunk_id": "main",
        "text": f"local content {n}{change}",
    }


class InventoryWireTests(unittest.TestCase):
    def test_wire_values_match_existing_connections_during_parallel_transfers(self):
        key = bytes(range(32))

        def check(n):
            payload = [
                f"book-{n}",
                "v2",
                "main",
                {"value": "가격\n5,000원😀", "index": n, "bits": [None, False, 3.2]},
            ]
            old = json.dumps(
                payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode("ascii")
            self.assertEqual(canonical(payload), old)
            self.assertEqual(
                fingerprint(key, "fragment", payload),
                hmac.new(key, b"fragment\0" + old, "sha256").hexdigest(),
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(check, range(1024)))
        cycles = []
        cycles.append(cycles)
        for invalid in (float("nan"), float("-inf"), cycles):
            with self.assertRaises(ValueError):
                canonical(invalid)
        self.assertEqual(canonical({}), b"{}")

    def test_alias_page_bytes_and_commitments_match_even_at_limits(self):
        device = SimpleNamespace(key=lambda _: b"app")
        corpus = Corpus(device, (record(i) for i in range(1700)))
        packs = list(corpus._batches(list(corpus.pages)))
        self.assertEqual(sum(map(len, packs)), len(corpus.pages))
        self.assertGreater(len(packs), 1)
        for pages in packs:
            self.assertLessEqual(len(pages), MAX_BATCH_PAGES)
            self.assertLessEqual(
                len(canonical({"revision": corpus.revision, "pages": pages})), MAX_BATCH_BYTES
            )
            for page in pages:
                check_page(page["number"], page["rows"])
                self.assertEqual(corpus.manifest[str(page["number"])], digest(page["rows"]))
        self.assertEqual(corpus.revision, digest(corpus.manifest))
        oversized = [dict(record(0), chunk_id=f"id{n}") for n in range(1025)]
        with self.assertRaises(LocalError):
            Corpus(device, oversized)

    def test_negotiation_old_servers_do_not_receive_batches_and_unknown_ack_aborts(self):
        device = SimpleNamespace(key=lambda _: b"app")
        corpus = Corpus(device, (record(i) for i in range(12)))
        operations = []

        def send(action, data):
            operations.append(action)
            if action == "inventory-status":
                return {"revision": None}
            if action == "inventory-stage":
                return stage
            if action == "inventory-page":
                return {"number": data["number"]}
            if action == "inventory-pages":
                return {"numbers": []}
            if action == "inventory-commit":
                return {"revision": data["revision"]}
            self.fail(action)

        project = SimpleNamespace(_request=send)
        keys = sorted(corpus.pages)
        stage = {"missing": keys}
        result = corpus.sync(project)
        self.assertEqual(operations.count("inventory-page"), len(keys))
        self.assertEqual(result["pages_sent"], len(keys))
        for missing in (keys, keys + keys, ["-1"], [0], None):
            operations.clear()
            stage = {"missing": missing, "page_batch": "v1"}
            with self.assertRaisesRegex(LocalError, "unexpected_page"):
                corpus.sync(project)
            self.assertNotIn("inventory-commit", operations)
            self.assertEqual(operations.count("inventory-pages"), int(missing == keys))

    def test_revision_guard_is_rechecked_even_after_unchanged_status(self):
        revision = [0]
        corpus = Corpus(SimpleNamespace(key=lambda _: b"app"), [record(1)], read_revision=lambda: revision[0])

        def racing_status(action, payload):
            revision[0] += 1
            return {"revision": corpus.revision}

        with self.assertRaisesRegex(LocalError, "source_changed"):
            corpus.sync(SimpleNamespace(_request=racing_status))

    def test_http_connection_never_replays_a_cookie_or_follows_a_redirect(self):
        from redrag.sdk.linked import _send

        called = []

        def invoke(request):
            self.assertNotIn("cookie", request.headers)
            called.append(request.url.path.split("/")[-1])
            if len(called) == 1:
                return httpx.Response(200, json={"revision": None}, headers={"set-cookie": "first=x; path=/"})
            return httpx.Response(307, headers={"location": "https://unused.invalid/"}, json={})

        cfg = {"origin": "https://loopback.invalid", "project": "a" * 32}
        with httpx.Client(transport=httpx.MockTransport(invoke), follow_redirects=False) as client:
            self.assertEqual(_send(client, cfg, "synthetic", "inventory-status", {}), {"revision": None})
            with self.assertRaisesRegex(LocalError, "connection_refused"):
                _send(client, cfg, "synthetic", "inventory-stage", {})
        self.assertEqual(called, ["inventory-status", "inventory-stage"])


class DirectoryTests(SuiteCase):
    def corpus(self, records):
        return Corpus(self.host.device, records)

    def view(self, suffix=""):
        page = self.web.get(self.url + "/sources" + suffix)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("local content", page.text)
        return page.text

    def current(self):
        with self.store._connect() as db:
            return directory.inventory(db, (self.project, self.device))

    def test_diff_is_scoped_to_the_last_two_committed_manifests(self):
        initial = self.corpus([record(i) for i in range(125)])
        initial.sync(self.connection)
        self.assertNotIn("changes", self.current()["summary"])
        active = self.view("?category=team-1&version=v1")
        next_page = html.unescape(re.search(r'href="([^"]+)">다음</a>', active)[1])
        self.assertIn("category=team-1", next_page)
        self.assertIn("version=v1", next_page)
        page2 = self.web.get(next_page).text
        self.assertIn("51–62 / 62개", page2)
        self.assertNotIn("<td>doc00001</td>", page2)
        updated = self.corpus(
            [
                record(0, change="text"),
                record(1, group="moved"),
                record(2, change="and", group="moved"),
                record(3, version="v2"),
                *(record(i) for i in range(5, 125)),
            ]
        )
        updated.sync(self.connection)
        changes = {"added": 1, "removed": 2, "parts": 1, "group": 1, "both": 1}
        self.assertEqual(self.current()["summary"]["changes"], changes)
        recent = self.view("?change=any")
        self.assertIn("1–4 / 4개", recent)
        for n, kind in enumerate(("parts", "group", "both", "added")):
            self.assertIn(f"<td>doc{n:05d}</td>", self.view("?change=" + kind))
        self.assertNotIn("<td>doc00004</td>", recent)
        self.assertIn("조건에 맞는 자료가 없습니다", self.view("?doc=doc00003&version=v1"))
        self.assertIn("<td>doc00003</td>", self.view("?doc=doc00003&version=v2"))
        moved = self.view("?category=moved&change=group")
        self.assertIn("1–1 / 1개", moved)
        self.assertNotIn("<td>doc00002</td>", moved)
        self.assertIn("최신 목록의 첫 페이지", self.web.get(next_page).text)
        self.assertIn("최근 변경 확인", self.web.get(self.url).text)
        self.assertEqual(updated.sync(self.connection)["pages_sent"], 0)
        self.assertEqual(self.current()["summary"]["changes"], changes)
        # An untouched bucket must not keep its previous change marker.
        self.corpus([src.original for src in updated._by_ref.values()] + [record(140)]).sync(self.connection)
        recent = self.view("?change=any")
        self.assertIn("<td>doc00140</td>", recent)
        self.assertNotIn("<td>doc00000</td>", recent)
        self.assertEqual(self.web.get(self.url + "/sources?change=untrusted").status_code, 422)
        self.assertNotIn("<script>bad</script>", self.view("?category=%3Cscript%3Ebad%3C/script%3E"))

    def test_rejected_batch_is_atomic_and_old_page_can_resume(self):
        old = self.corpus([record(0)])
        old.sync(self.connection)
        corpus = self.corpus([record(i, change="next") for i in range(130)])
        opts = {"base": old.revision, "manifest": corpus.manifest}
        stage = self.request("inventory-stage", opts)
        self.assertEqual(stage["page_batch"], "v1")
        a, b = stage["missing"][:2]
        first = {"number": int(a), "rows": corpus.pages[a]}
        second = {"number": int(b), "rows": corpus.pages[b]}

        def batch(parts):
            return self.send("inventory-pages", revision=corpus.revision, pages=parts)

        for parts in (
            [],
            [first, first],
            [first, dict(second, rows=[])],
            [first, dict(second, unknown="x")],
            [first, dict(second, rows=first["rows"])],
            [first] * 13,
        ):
            self.assertNotEqual(batch(parts).status_code, 200)
        self.assertEqual(stage, self.request("inventory-stage", opts))
        with self.store._connect() as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) n FROM redrag.suite_pages WHERE project_id=%s", (self.project,)
                ).fetchone()["n"],
                1,
            )
        for _ in range(2):
            self.assertEqual(batch([first, second]).json(), {"numbers": [int(a), int(b)]})
        self.assertEqual(self.current()["revision"], old.revision)
        self.assertNotIn("<td>doc00001</td>", self.view())
        status = corpus.sync(self.connection)
        self.assertEqual(status["pages_sent"], len(stage["missing"]) - 2)
        self.assertIn("<td>doc00001</td>", self.view())
        self.assertEqual(batch([first]).status_code, 409)

    def test_restart_backfill_and_rollback_exclude_staged_content(self):
        first = self.corpus([record(i) for i in range(23)])
        first.sync(self.connection)
        update = self.corpus([record(9, group="new"), record(79)])
        stage = self.request("inventory-stage", {"base": first.revision, "manifest": update.manifest})
        for key in stage["missing"]:
            self.request(
                "inventory-page", {"revision": update.revision, "number": int(key), "rows": update.pages[key]}
            )
        sql = Path("src/redrag/service/migrations/048_suite_directory.sql").read_text("utf8")
        # Rehearse upgrade using only a second table inside a rolled-back transaction.
        sql = sql.replace("suite_directory", "suite_directory_upgrade_test")
        with self.store._connect() as db, db.transaction(force_rollback=True):
            db.execute(sql)
            result = db.execute(
                """SELECT doc,category FROM redrag.suite_directory_upgrade_test
                       WHERE project_id=%s ORDER BY doc""",
                (self.project,),
            ).fetchall()
            self.assertEqual(len(result), 23)
            self.assertTrue(all(r["category"].startswith("team-") for r in result))
        apply = directory._refresh_directory

        def fail_after_refresh(*args):
            apply(*args)
            raise LocalError("inventory_changed")

        with (
            patch.object(directory, "_refresh_directory", side_effect=fail_after_refresh),
            self.assertRaisesRegex(LocalError, "inventory_changed"),
        ):
            update.sync(self.connection)
        self.assertEqual(self.current()["revision"], first.revision)
        self.assertIn("<td>doc00000</td>", self.view())
        self.assertNotIn("<td>doc00079</td>", self.view())
        self.assertEqual(update.sync(self.connection)["pages_sent"], 0)
        self.assertIn("<td>doc00079</td>", self.view())
        self.assertNotIn("<td>doc00000</td>", self.view())
