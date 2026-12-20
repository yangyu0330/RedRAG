"""Synthetic disclosure candidates. No client documents, model prose or real identities."""
import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from redrag.sdk.answer_review import Answer, Candidates, Excerpt, Run, narrative
from redrag.sdk.answer_review.linked import _summarize
from redrag.core import answer_review as wire

from . import strong_model as api


def cases():
    return json.loads(Path(__file__).with_name("visibility_cases.json").read_text("utf8"))


def header(rows):
    frozen = [rows, narrative._EXTRACT, narrative._COMPARE, narrative._PARTS, narrative._CHECK]
    return dict(protocol="synthetic-visibility-1", model=api.MODEL, effort=api.EFFORT,
                digest=sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest())


def probe(row, ask):
    run = Run("demo", "faq", 1, row["id"], "attempt", "v1", "shop", date(2026, 5, 1), "staff", "fixed")
    # Deliberately no model-input receipt. Access and model use remain unknown.
    answer = Answer(run, row["question"], row["reply"])
    pair = tuple(Excerpt((f"source{i}", "v1", "body"), run.entity, row[k], k)
                 for i, k in enumerate(("restricted", "shareable")))
    pools = tuple(Candidates(run, (item,), False, 1) for item in pair)
    result = narrative._review_text(answer, Candidates(run, pair, False, 2), 9, ask, pools=pools)
    summary = _summarize(result)
    visibility = [dict(restricted=d.restricted.label, shareable=d.shareable.label,
                       question=d.question, subset=d.subset) for d in result.disclosure]
    return dict(id=row["id"], summary=summary, visibility=visibility,
                spans=[[c.span.start, c.span.end] for c in result.claims])


def score(rows, records):
    stats = Counter()
    for row, record in zip(rows, records, strict=True):
        p, labels = record["summary"], record["visibility"]
        data = dict(format=wire.RESULT, status="reviewed", stage="unobserved", received=True,
                    prose=p, prose_disclosure=labels)
        plan = dict(format=wire.PLAN, fields=0, prose="openai", binding="a"*64,
                    disclosure=False, prose_disclosure=True)
        spans = record["spans"]
        if (record["id"] != row["id"] or not wire.valid_result(data, plan, True)
                or len(spans) != len(labels) or any(not 0 <= i < j <= len(row["reply"]) for i, j in spans)):
            raise ValueError("invalid_observation")
        stats["total"] += 1
        stats["calls"] += p["calls"]
        if row["anchor"] is None:
            ok = not labels and p["kind"] == "refusal" and not p["unresolved_claims"]
            stats["refusal_recognized"] += int(ok)
        else:
            stats["claims_expected"] += 1
            aligned = len(spans) == 1 and row["anchor"] in row["reply"][slice(*spans[0])]
            stats["aligned"] += int(aligned)
            actual = [[d["restricted"], d["shareable"]] for d in labels]
            ok = aligned and actual == [row["expected"]]
            stats["both_relations_correct"] += int(ok)
        stats["correct"] += int(ok)
        for key, expected, found in (
            ("restricted", row["expected"][0] == "support", any(d["restricted"] == "support" for d in labels)),
            ("overlap", row["expected"] == ["support", "support"],
             any(d["restricted"] == d["shareable"] == "support" for d in labels))):
            stats[key + "_" + ("tp" if expected and found else "fn" if expected else "fp" if found else "tn")] += 1
    return dict(stats)


def collect(output):
    rows = cases()
    if output.exists():
        raise ValueError("choose_new_output")
    usage = dict.fromkeys(("calls", "input_tokens", "output_tokens", "cached", "reasoning", "invalid"), 0)
    records = []
    with api.client() as session:
        ask = api.Provider(session, usage, 700_000)
        for i, row in enumerate(rows, 1):
            records.append(probe(row, ask))
            print(i, usage["calls"], api.cost(usage), flush=True)
    report = dict(header=header(rows), usage=usage, list_micro_usd=api.cost(usage),
                  records=records, summary=score(rows, records))
    with output.open("x", encoding="utf8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")


def verify(output):
    rows = cases()
    report = json.loads(output.read_text("utf8"))
    summary = score(rows, report["records"])
    if (report["header"] != header(rows) or report["summary"] != summary
            or summary["calls"] != report["usage"]["calls"]
            or report["list_micro_usd"] != api.cost(report["usage"])):
        raise ValueError("inconsistent_visibility_study")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--run-synthetic", action="store_true")
    args = parser.parse_args()
    if args.run_synthetic:
        collect(args.output)
    print(verify(args.output))
