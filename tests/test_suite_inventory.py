import os
import re
import unittest

from test_suite_web import App, SuiteCase

from redrag.sdk.ledger import LocalError
from redrag.sdk.suite_inventory import Corpus, Source
from redrag.service.guided_store import GuidedStore


def generated(count):
    for i in range(count):
        for version in ("v1", "v2"):
            for part in ("a", "b", "c"):
                yield Source.document(
                    {"text": f"Private text {i} {part} {version}"},
                    doc=f"d{i:05d}",
                    version=version,
                    group=f"group{i % 8}",
                    chunk=part,
                )


class InventoryTests(SuiteCase):
    def test_bulk_permission_grid_only_applies_after_review_and_rejects_stale_browser(self):
        app = App("F1")
        for i in range(126):
            app.sources.append(
                Source.document({"text": "Synthetic page"}, doc=f"book{i}", version="v1", group=f"g{i:03d}")
            )
            for alias in app.accounts:
                app.rules[alias][f"g{i:03d}"] = "deny"
        client = self.prepare(app)
        case = self.url + "/cases/test-F1"
        settings = self.web.get(case).text
        stamp = re.search('name="expected" value="([a-f0-9]{64})"', settings)[1]
        old = self.queue(client)
        template = self.web.get(case + "/policy.csv")
        self.assertTrue(template.headers["content-type"].startswith("text/csv"))
        cells = template.text.splitlines()
        self.assertEqual(len(cells), 257)
        self.assertTrue(all(line.endswith(",") for line in cells[1:]))
        app.rules["admin"]["g003"] = "allow"
        sheet = [cells[0]]
        fields = {}
        for i, alias in enumerate(app.accounts):
            for j, group in enumerate(client.corpus.groups):
                row = f"{alias},{group},"
                self.assertIn(row, cells)
                fields[f"p{i}_{j}"] = app.rules[alias][group]
                sheet.append(row + app.rules[alias][group])

        def draft(lines, *, excel=False):
            text = "\r\n".join(lines)
            return self.post(
                self.url + "/policy-preview",
                expected=stamp,
                name="test-F1",
                grid=text.replace(",", "\t") if excel else text,
            )

        for invalid in (
            sheet[:-1],
            [*sheet, sheet[1]],
            [*sheet[:-1], "unexpected,g003,allow"],
            [*sheet[:-1], "staff,old,PRIVATE-VALUE"],
            [cells[0], *cells[1:]],
        ):
            response = draft(invalid)
            self.assertEqual(response.status_code, 409)
            self.assertNotIn("PRIVATE-VALUE", response.text)
        for excel in (True, False):
            response = draft(sheet, excel=excel)
            self.assertEqual(response.status_code, 200)
            self.assertIn("아직 저장하지 않았습니다", response.text)
            self.assertIn("변경 전", response.text)

        def status():
            return self.web.get(self.url + "/runs/" + old + "/report.json").json()["status"]

        self.assertEqual(status(), "queued")
        values = dict(expected=stamp, name="test-F1", independent="yes", **fields)
        self.assertEqual(self.post(self.url + "/approve", **values).status_code, 303)
        self.assertEqual(status(), "cancelled")
        self.assertEqual(self.post(self.url + "/approve", **values).status_code, 409)
        self.assertEqual(draft(sheet).status_code, 409)

    def test_staging_is_atomic_resumable_and_invalidates_rules(self):
        app = App("F2")
        suite = self.prepare(app)
        first = self.queue(suite)
        before = suite.corpus.revision
        sources = list(generated(100))
        updated = Corpus(self.host.device, sources)
        value = self.request("inventory-stage", {"base": before, "manifest": updated.manifest})
        number = value["missing"][0]

        def page(items):
            return self.send("inventory-page", revision=updated.revision, number=int(number), rows=items)

        self.assertNotEqual(page([]).status_code, 200)
        self.assertEqual(page(updated.pages[number]).status_code, 200)
        self.assertEqual(
            self.send("inventory-commit", base=before, revision=updated.revision).status_code, 409
        )
        self.assertEqual(self.request("inventory-status", {})["revision"], before)
        self.assertIn("guide", self.web.get(self.url + "/sources").text)
        status = updated.sync(self.connection)
        self.assertEqual(status["pages_sent"], len(updated.pages) - 1)
        self.assertEqual(self.request("inventory-status", {})["revision"], updated.revision)
        self.assertEqual(updated.sync(self.connection)["pages_sent"], 0)
        self.assertEqual(
            self.web.get(self.url + "/runs/" + first + "/report.json").json()["status"], "cancelled"
        )
        self.assertEqual(self.web.get(self.url + "/cases/test-F2").status_code, 404)
        self.assertEqual(
            self.send("inventory-stage", base=before, manifest=updated.manifest).status_code, 409
        )
        sources[0].original["text"] = "changed"
        with self.assertRaisesRegex(LocalError, "source_changed"):
            updated.reference(sources[0].original)
        sources[1].original["text"] = "new version"
        next_revision = Corpus(self.host.device, sources)
        self.assertEqual(next_revision.sync(self.connection)["pages_sent"], 1)
        with self.assertRaisesRegex(LocalError, "unregistered_source"):
            next_revision.reference(dict(sources[0].original))
        self.assertFalse(any("Private text" in str(d) for _, d in self.sent))

    def test_delete_device_erases_runs_and_pages(self):
        client = self.prepare(App("F5", fixed=True))
        self.queue(client)
        client.once("test-F5", allow_change=True)
        self.assertEqual(
            self.post(self.base + "/delete", device=self.device, confirm="delete").status_code, 303
        )
        with self.store._connect() as db:
            for table in (
                "suite_pages",
                "suite_directory",
                "suite_inventory",
                "suite_cases",
                "suite_runs",
                "suite_alerts",
            ):
                self.assertEqual(
                    db.execute(
                        f"SELECT count(*) n FROM redrag.{table} WHERE project_id=%s", (self.project,)
                    ).fetchone()["n"],
                    0,
                )
        self.assertEqual(self.send("inventory-status").status_code, 409)

    def test_old_results_expire_with_access(self):
        suite = self.prepare(App("F1", fixed=True))
        rid = self.queue(suite)
        suite.once("test-F1")
        with self.store._connect() as db:
            db.execute(
                "UPDATE redrag.suite_runs SET created_at=clock_timestamp()-interval '31 days' WHERE project_id=%s",
                (self.project,),
            )
        self.assertEqual(self.web.get(self.url + "/runs/" + rid).status_code, 404)
        GuidedStore(self.store).purge()
        with self.store._connect() as db:
            self.assertFalse(
                db.execute("SELECT 1 FROM redrag.suite_runs WHERE project_id=%s", (self.project,)).fetchone()
            )

    def test_policy_revision_or_missing_baseline_never_closes_a_finding(self):
        target = App("F1")
        client = self.prepare(target)
        baseline = self.queue(client)
        client.once("test-F1")
        target.fixed = True
        target.rules["admin"]["old"] = "allow"
        client = self.prepare(target)
        self.queue(client, baseline)
        result = client.once("test-F1")
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["comparison"], "held")
        self.assertEqual(result["exit_code"], 2)

    def test_reject_raw_fields_even_with_a_real_signature(self):
        client = self.prepare(App("F1"))
        self.queue(client)

        def inject(action, data):
            if action == "suite-finish":
                body = data["packet"]["body"]
                body["observations"][0]["calls"][0]["raw"] = "DUMMY"
                data = {"packet": client._packet("result", body)}
            return self.request(action, data)

        self.connection._request = inject
        with self.assertRaisesRegex(LocalError, "invalid_suite"):
            client.once("test-F1")
        self.connection._request = self.request
        result = client.recover()
        self.assertEqual(result["verdict"], "FAIL")

    @unittest.skipUnless(os.environ.get("REDRAG_SUITE_LARGE") == "1", "opt-in local 60,000-fragment run")
    def test_large(self):
        import time

        start = time.monotonic()
        items = list(generated(10000))
        initial = Corpus(self.host.device, items)
        info = initial.sync(self.connection)
        duration = time.monotonic() - start
        self.assertEqual((info["documents"], info["fragments"]), (20000, 60000))
        print(
            "inventory: 10000 documents, 20000 versions, 60000 fragments,",
            info["pages_sent"],
            "partitions in",
            round(duration, 2),
            "s",
            flush=True,
        )
        self.assertIn("d09999", self.web.get(self.url + "/sources?doc=d09999").text)
        self.assertIn("20,000", self.web.get(self.url).text)
        self.assertEqual(initial.sync(self.connection)["pages_sent"], 0)
        # One update, version removal, group change. Only the changed partitions are needed.
        new = list(items[3:])
        new[0].original["text"] = "replacement"
        from dataclasses import replace

        new[6:9] = [replace(x, group="finance") for x in new[6:9]]
        report = Corpus(self.host.device, new).sync(self.connection)
        self.assertLessEqual(report["pages_sent"], 3)
        self.assertEqual(report["documents"], 19999)
        self.assertIn("finance", self.web.get(self.url + "/sources?doc=d00001").text)
        self.assertNotIn(">v1<", self.web.get(self.url + "/sources?doc=d00000").text)
        print("updated partitions:", report["pages_sent"], flush=True)
