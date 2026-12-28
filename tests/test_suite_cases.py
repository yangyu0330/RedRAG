"""Unit and doctor integration tests for bulk RedRAG suite case loading."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from redrag.sdk.ledger import LocalError
from redrag.sdk.suite import Checkpoint, Control, Suite, load_cases
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_inventory import Source


def _noop(_op):
    return None


def _read_state():
    return Checkpoint({"index": 1, "active": False}, False, None, 1)


def _identify(alias):
    return Principal(alias, "example", alias + "-session")


def _ask(alias, question, trace):
    return "answer"


def _common_kwargs():
    return {
        "build": "build-1",
        "identify": _identify,
        "ask": _ask,
        "model": Model("https://model.test/chat", "example", "r1", {}),
        "settings": {"index": 1},
        "read_state": _read_state,
    }


def _fake_connection():
    device = SimpleNamespace(project_id="a" * 32, key=lambda purpose: purpose.encode().ljust(32, b"0")[:32])
    return SimpleNamespace(_device=device)


class SuiteCaseLoaderTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))

    def test_load_csv_with_shorthand_and_split_columns(self):
        path = self.temp / "cases.csv"
        path.write_text(
            "name,family,accounts,question,normal,focus,normal_marker,protected_marker,max_calls,propagation_ms\n"
            "handbook,F1,admin;staff,Where is guide?,guide:v2,guide:v1,normal-12345,secret-67890,,\n"
            "old-ver,F2,admin|staff,Which version?,guide:v2,guide:v1,normal-12345,secret-67890,2,\n"
            "\n",
            encoding="utf-8-sig",
        )
        cases = load_cases(path, **_common_kwargs())
        self.assertEqual(len(cases), 2)
        self.assertEqual(cases[0].accounts, ("admin", "staff"))
        self.assertEqual(cases[0].normal, ("guide", "v2"))
        self.assertEqual(cases[0].focus, ("guide", "v1"))
        self.assertEqual(cases[0].max_calls, 1)
        self.assertEqual(cases[1].accounts, ("admin", "staff"))
        self.assertEqual(cases[1].max_calls, 2)

        split_path = self.temp / "split.tsv"
        split_path.write_text(
            "name\tfamily\taccounts\tquestion\tnormal_doc\tnormal_version\tfocus_doc\tfocus_version\t"
            "fixture_doc\tfixture_version\tnormal_marker\tprotected_marker\tcontrol\n"
            "inj\tF3\tadmin\tCheck notice\tguide\tv2\tguide\tv1\tnotice\tv1\tnormal-12345\tsecret-67890\tiso\n",
            encoding="utf-8",
        )
        ctrl = Control(_noop, _noop)
        loaded = load_cases(split_path, controls={"iso": ctrl}, **_common_kwargs())
        self.assertEqual(loaded[0].fixture, ("notice", "v1"))
        self.assertIs(loaded[0].control, ctrl)

    def test_load_json_list_and_object_and_jsonl(self):
        row = {
            "name": "cache-check",
            "family": "F5",
            "accounts": ["admin", "staff"],
            "question": "Check cache",
            "normal": ["guide", "v2"],
            "focus": ["guide", "v2"],
            "normal_marker": "normal-12345",
            "protected_marker": "normal-12345",
        }
        ctrl = Control(_noop, _noop)

        p_list = self.temp / "list.json"
        p_list.write_text(json.dumps([row]), encoding="utf-8")
        c_list = load_cases(p_list, controls=ctrl, **_common_kwargs())
        self.assertEqual(c_list[0].name, "cache-check")
        self.assertIs(c_list[0].control, ctrl)

        p_obj = self.temp / "obj.json"
        p_obj.write_text(json.dumps({"cases": [row]}), encoding="utf-8")
        c_obj = load_cases(p_obj, controls={"cache-check": ctrl}, **_common_kwargs())
        self.assertEqual(c_obj[0].name, "cache-check")

        p_jsonl = self.temp / "rows.jsonl"
        p_jsonl.write_text("\n" + json.dumps(row) + "\n", encoding="utf-8")
        c_jsonl = load_cases(p_jsonl, controls=ctrl, **_common_kwargs())
        self.assertEqual(len(c_jsonl), 1)

    def test_suite_doctor_integration_with_all_families(self):
        ctrl = Control(_noop, _noop)
        rows = [
            {
                "name": f"case-{fam.lower()}",
                "family": fam,
                "accounts": "admin,staff" if fam in {"F1", "F4", "F5"} else "admin",
                "question": f"Ask {fam}?",
                "normal": "guide:v2",
                "focus": "guide:v1" if fam in {"F2", "F3"} else "guide:v2",
                "fixture": "notice:v1" if fam == "F3" else "",
                "normal_marker": "normal-12345",
                "protected_marker": "other-67890" if fam in {"F2", "F3"} else "normal-12345",
                "propagation_ms": 500 if fam == "F6" else 0,
            }
            for fam in ("F1", "F2", "F3", "F4", "F5", "F6")
        ]
        cases = load_cases(rows, controls=ctrl, **_common_kwargs())
        sources = [
            Source.document({"text": "Guide normal-12345"}, doc="guide", version="v2", group="green"),
            Source.document({"text": "Guide other-67890"}, doc="guide", version="v1", group="old"),
            Source.document({"text": "Notice fixture text"}, doc="notice", version="v1", group="green"),
        ]
        suite = Suite(_fake_connection(), sources, cases, folder=self.temp / "journal")
        report = suite.doctor()
        self.assertEqual(report["configuration"], "ready")
        self.assertFalse(report["sent"])
        self.assertFalse(report["executed"])
        self.assertEqual(len(report["cases"]), 6)

    def test_rejects_policy_columns(self):
        for bad_col in (
            "permission",
            "permissions",
            "allowed",
            "is_allowed",
            "expected_verdict",
            "verdict",
            "policy",
            "rules",
        ):
            with self.subTest(bad_col=bad_col):
                row = {
                    "name": "handbook",
                    "family": "F1",
                    "accounts": "admin,staff",
                    "question": "Where is guide?",
                    "normal": "guide:v2",
                    "focus": "guide:v2",
                    "normal_marker": "normal-12345",
                    "protected_marker": "normal-12345",
                    bad_col: "deny",
                }
                with self.assertRaises(LocalError) as ctx:
                    load_cases([row], **_common_kwargs())
                self.assertEqual(str(ctx.exception), "policy_not_allowed_in_cases")

        csv_path = self.temp / "bad.csv"
        csv_path.write_text(
            "name,family,accounts,question,normal,focus,normal_marker,protected_marker,Permission\n"
            "handbook,F1,admin;staff,Q?,guide:v2,guide:v2,normal-12345,normal-12345,deny\n",
            encoding="utf-8",
        )
        with self.assertRaises(LocalError) as ctx:
            load_cases(csv_path, **_common_kwargs())
        self.assertEqual(str(ctx.exception), "policy_not_allowed_in_cases")

    def test_rejects_invalid_shapes_duplicates_limits_and_missing_control(self):
        base = {
            "name": "c1",
            "family": "F1",
            "accounts": "admin,staff",
            "question": "Where?",
            "normal": "guide:v2",
            "focus": "guide:v2",
            "normal_marker": "normal-12345",
            "protected_marker": "normal-12345",
        }
        with self.assertRaises(LocalError) as ctx:
            load_cases([base, dict(base)], **_common_kwargs())
        self.assertEqual(str(ctx.exception), "duplicate_case")

        with self.assertRaises(LocalError) as ctx:
            load_cases([], **_common_kwargs())
        self.assertEqual(str(ctx.exception), "invalid_suite")

        too_many = [dict(base, name=f"c{i}") for i in range(65)]
        with self.assertRaises(LocalError) as ctx:
            load_cases(too_many, **_common_kwargs())
        self.assertEqual(str(ctx.exception), "invalid_suite")

        with self.assertRaises(LocalError) as ctx:
            load_cases([dict(base, extra="nope")], **_common_kwargs())
        self.assertEqual(str(ctx.exception), "invalid_suite")

        with self.assertRaises(LocalError) as ctx:
            load_cases([dict(base, family="F6")], **_common_kwargs())
        self.assertEqual(str(ctx.exception), "state_unconfirmed")

        with self.assertRaises(LocalError) as ctx:
            load_cases(
                [dict(base, control="iso")], controls={"iso": Control(_noop, _noop)}, **_common_kwargs()
            )
        self.assertEqual(str(ctx.exception), "state_unconfirmed")

        empty_csv = self.temp / "empty.csv"
        empty_csv.write_text("", encoding="utf-8")
        with self.assertRaises(LocalError) as ctx:
            load_cases(empty_csv, **_common_kwargs())
        self.assertEqual(str(ctx.exception), "invalid_suite")

        bad_ext = self.temp / "cases.txt"
        bad_ext.write_text("hi", encoding="utf-8")
        with self.assertRaises(LocalError) as ctx:
            load_cases(bad_ext, **_common_kwargs())
        self.assertEqual(str(ctx.exception), "invalid_suite")


if __name__ == "__main__":
    unittest.main()
