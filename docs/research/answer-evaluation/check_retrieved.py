"""Compare saved synthetic claims to five passages selected by question only."""

import argparse
import http.client
import json
from pathlib import Path
import sqlite3

from check_claims import CASES, STRING, LABELS, infer, record
from plain_text_study import ROOT, corpus, pairs, retrieve


PROMPT = """Decide if the claim is supported, contradicted or unknown from the numbered passages.
Check the exact product, event, time, condition, quantity and property. Other organizations,
other product types, and related rules are not evidence. Narrower coverage without an explicit
counterexample is unknown. If applicable evidence conflicts, return unknown. Use no external
knowledge except simple unit conversions. Select one best passage by number, copying an exact
substring for support or contradiction. For unknown use index 0 and an empty string. Return JSON."""
SCHEMA = record(label=dict(type="string", enum=LABELS),
                index=dict(type="integer", minimum=0, maximum=5), evidence=STRING)


def classify(options, claim, hits, times):
    numbered = {str(i): passage for i, (_, passage) in enumerate(hits, 1)}
    try:
        raw = infer(options, PROMPT, dict(claim=claim, passages=numbered), SCHEMA, times)
        label, number, quote = raw["label"], raw["index"], raw["evidence"]
        if label not in LABELS or type(number) is not int or type(quote) is not str:
            raise ValueError
        if label == "unknown":
            if number != 0 or quote:
                raise ValueError
        elif not quote.strip() or quote not in numbered[str(number)]:
            raise ValueError
        return dict(label=label, index=number, evidence=quote)
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError, http.client.HTTPException):
        return dict(label="error", index=0, evidence="")


def trial(options):
    cases = json.loads(CASES.read_text(encoding="utf8"))
    extraction = json.loads((ROOT / "claim_run.json").read_text(encoding="utf-8-sig"))["results"]
    db = sqlite3.connect(":memory:")
    try:
        pool = retrieve(db, corpus(cases), [c["question"] for c in cases], pairs)
    finally:
        db.close()
    if options.read:
        results = json.loads(options.read.read_text(encoding="utf-8-sig"))["results"]
    else:
        results = []
        for trace, hits in zip(extraction, pool, strict=True):
            times = []
            labels = [classify(options, row["text"], hits, times) for row in trace["claims"]]
            results.append(dict(id=trace["id"], labels=labels, seconds=times))
    valid = correct = sourced = 0
    for case, trace, result, hits in zip(cases, extraction, results, pool, strict=True):
        if not case["id"] == trace["id"] == result["id"]:
            raise ValueError("Nonmatching example")
        claims, gold = trace["claims"], case["expected"]
        if trace["state"] != "ok" or len(claims) != len(gold):
            continue
        if not all(key in c["span"] for (key, _, _), c in zip(gold, claims)):
            continue
        for (_, _, reference), label in zip(gold, result["labels"], strict=True):
            valid += 1
            if label["label"] != reference:
                continue
            correct += 1
            if reference == "unknown":
                sourced += int(label["index"] == 0 and not label["evidence"])
            elif 1 <= label["index"] <= len(hits):
                source, passage = hits[label["index"] - 1]
                sourced += int(source == case["id"] and bool(label["evidence"].strip())
                               and label["evidence"] in passage)
    summary = dict(expected_claims=sum(len(c["expected"]) for c in cases), aligned_claims=valid,
                   correct_label=correct, correct_label_and_reference_or_unknown=sourced,
                   calls=sum(len(r["seconds"]) for r in results), seconds=round(sum(sum(r["seconds"]) for r in results), 3))
    return dict(summary=summary, results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alias", default="redrag-qwen3")
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--read", type=Path, help="Recount a previous synthetic run offline.")
    print(json.dumps(trial(parser.parse_args()), ensure_ascii=False, indent=2))
