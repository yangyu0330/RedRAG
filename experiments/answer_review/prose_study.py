"""Run the local SDK narrative preview on the existing Korean development set.

Only the synthetic examples and approved synthetic FAQ collection are used.
The model never receives case IDs, expected claims, labels or retrieval ranks.
"""

import argparse
from datetime import date
import importlib.util
import json
from pathlib import Path
import sqlite3
from time import perf_counter

from redrag.sdk.answer_privacy import LocalModel
from redrag.sdk.answer_review import Answer, Candidates, Excerpt, Run, Stages, review_text


ROOT = Path(__file__).resolve().parents[2] / "docs/research/answer-evaluation"
CASES = ROOT / "claim_cases.json"


def inputs():
    cases = json.loads(CASES.read_text("utf8"))
    # Reuse the exact previous development corpus, ranking and ties.
    spec = importlib.util.spec_from_file_location("faq_study", ROOT / "plain_text_study.py")
    search = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(search)
    rows = search.corpus(cases)
    db = sqlite3.connect(":memory:")
    try:
        hits = search.retrieve(db, rows, [c["question"] for c in cases], search.pairs)
    finally:
        db.close()
    for i, (item, matches) in enumerate(zip(cases, hits, strict=True)):
        run = Run("lab", "faqs", 1, "record"+str(i), "first", "dev", "collection", date(2026, 12, 20))
        original = Excerpt(("input", "v1", "part"), run.entity, item["context"])
        turn = Answer(run, item["question"], item["answer"], Stages(run, sent=(original,), cache_hit=False))
        refs = tuple(Excerpt(("passage"+str(j), "v1", "part"), run.entity, text)
                     for j, (_, text) in enumerate(matches))
        # A top-k slice cannot establish that no exception exists elsewhere.
        batch = Candidates(run, refs, more=len(matches) == 5)
        yield item, turn, batch, {x.ref: row[0] for x, row in zip(refs, matches, strict=True)}


def measure(item, turn, result, ids):
    findings = []
    for statement in result.claims:
        actual = statement.actual_input
        ref = statement.business_candidates
        findings.append(dict(start=statement.span.start, end=statement.span.end, actual=actual.label,
                             reference=ref.label, selected=[ids[e.ref] for e in ref.evidence]))
    needs = [dict(start=span.start, end=span.end, status=status) for span, status in result.needs]
    return dict(id=item["id"], kind=result.kind, state=result.state, calls=result.calls,
                unresolved_needs=result.unresolved_needs, unresolved_claims=result.unresolved_claims,
                uncovered=result.uncovered_markers, needs=needs, claims=findings)


def summarize(records):
    total = aligned = joint = correct_refs = refusal = observed = held = extra = 0
    labels = {"support": "support", "contradict": "contradict", "unknown": "insufficient"}
    for record, item in zip(records, json.loads(CASES.read_text("utf8")), strict=True):
        if record["id"] != item["id"]:
            raise ValueError("wrong_case")
        claims, gold = record["claims"], item["expected"]
        total += len(gold)
        observed += len(claims)
        extra += max(0, len(claims) - len(gold))
        refusal += int(not gold and record["kind"] == "refusal" and not claims)
        for i, (marker, actual, reference) in enumerate(gold):
            if len(claims) != len(gold):
                continue
            c = claims[i]
            if not 0 <= c["start"] < c["end"] <= len(item["answer"]):
                raise ValueError("invalid_claim_span")
            if marker not in item["answer"][c["start"]:c["end"]]:
                continue
            aligned += 1
            held += int(c["actual"] not in labels.values() or c["reference"] not in labels.values())
            expected_doc = [] if reference == "unknown" else [item["id"]]
            ref = c["reference"] == labels[reference] and c["selected"] == expected_doc
            correct_refs += int(ref)
            joint += int(ref and c["actual"] == labels[actual])
    return dict(answers=len(records), expected=total, observed=observed, extra=extra, aligned=aligned,
                aligned_with_hold=held, correct_reference=correct_refs, joint=joint,
                pure_refusal_recognized=refusal, calls=sum(r["calls"] for r in records))


def run(model):
    records = []
    start = perf_counter()
    for item, turn, batch, index in inputs():
        result = review_text(turn, model=model, candidates=batch)
        records.append(measure(item, turn, result, index))
        print(item["id"], result.calls, result.state, flush=True)
    return dict(seconds=round(perf_counter() - start, 3), records=records, summary=summarize(records))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--local-port", type=int)
    parser.add_argument("--alias", default="redrag-qwen3")
    parser.add_argument("--model-id", default="qwen3-a3de86cd1c13")
    args = parser.parse_args()
    if args.local_port is not None:
        if args.output.exists():
            raise FileExistsError("choose_a_new_output")
        data = run(LocalModel(args.alias, args.model_id, args.local_port))
        with args.output.open("x", encoding="utf8") as target:
            json.dump(data, target, ensure_ascii=False, indent=2)
            target.write("\n")
    saved = json.loads(args.output.read_text("utf8"))
    if saved["summary"] != summarize(saved["records"]):
        raise ValueError("summary_mismatch")
    print(saved["summary"])
