"""Deterministic differential checks on synthetic values and edited policies."""

from copy import deepcopy
import json
from pathlib import Path
from random import Random
import unittest

from redrag.core.contracts import ACTIONS, ContractError, _action_lookup, _batch_rows
from redrag.sdk.answer_review.fields import Field, Grammar
from redrag.service.reports import SourcePolicies


def expressions(value):
    yield f"{value:,}원"
    high, rest = divmod(value, 10000)
    thousands, units = divmod(rest, 1000)
    if high:
        yield f"{high:,}만 " + (f"{rest:,}" if rest else "") + "원"
    if thousands:
        yield (f"{high}만 " if high else "") + f"{thousands}천 " + (str(units) if units else "") + "원"


def decisions(policy, build):
    try:
        lookup = build(policy)
    except ContractError:
        return None
    return [lookup(user["identity_id"], doc["doc_id"], doc["version"], action)
            for user in policy["identities"] for doc in policy["catalog"]["documents"] for action in ACTIONS]


class EquivalenceTests(unittest.TestCase):
    def test_flat_row_reuse_matches_the_independent_draft_validator(self):
        base = json.loads((Path(__file__).parent / "fixtures/v2/policy.json").read_text("utf8"))
        rng = Random(221221)
        pages = [SourcePolicies(), SourcePolicies()]
        valid = 0
        for i in range(1200):
            p = deepcopy(base)
            p["revision"] = str(i % 17)
            mode = rng.choice(["rules", "identities", "documents"])
            parent = p["catalog"] if mode == "documents" else p
            rows = parent[mode]
            row = rng.choice(rows)
            field = rng.choice(tuple(row))
            action = i % 12
            if action < 5:
                row[field] = rng.choice([None, False, 0, "", [], {}, ["ALLOW"], "new", "z"*257])
            elif action == 5:
                rows.append(row)
            elif action == 6:
                del row[field]
            elif action == 7:
                row["other"] = None
            elif action == 8:
                parent[mode] = tuple(rows)
            elif action == 9:
                p["model_use"]["allowed_states"] = ["active", "active"]
            elif action == 10:
                rows.remove(row)
            else:
                rng.shuffle(rows)
            expected = decisions(p, _action_lookup)
            valid += expected is not None
            self.assertEqual(decisions(p, pages[i % 2].lookup), expected, i)
            self.assertIsNone(_batch_rows.get())
        self.assertGreaterEqual(valid, 100)
        self.assertGreaterEqual(1200 - valid, 900)

    def test_exact_amounts_round_trip_and_qualified_amounts_hold(self):
        grammar = Grammar((Field("count", "신청 수량", "items"), Field("days", "처리 기간", "business_days"),
                           Field("price", "단가", "KRW"), Field("months", "이용 기간", "months")))
        rng = Random(7331)
        values = [0, 1, 10, 1000, 2000, 9999, 10000, 12000, 12999, 5*10**14, 10**15-1]
        values.extend(rng.randrange(10**15) for _ in range(660))
        for value in values:
            for expression in expressions(value):
                for template in ("단가: {}", "- **단가**는 **{}**이며, 처리 기간은 5영업일입니다.",
                                 "신청 수량,2개 단가,{}", "2. 단가: {}, 이용 기간: 3개월."):
                    text = template.format(expression)
                    parsed = grammar.parse(text)
                    self.assertEqual([c.value for c in parsed.claims if c.field == "price"], [value], text)
                    self.assertEqual(parsed.gaps, 0, text)
                for tail in (" 이하", " 이상입니다", "은 아닙니다", " 한도", "부터", "인가요?",
                             "에서 시작됩니다.", " 또는 무료", "(조건부)", " + 부가세"):
                    text = "단가: " + expression + tail
                    self.assertFalse(grammar.parse(text).claims, text)
