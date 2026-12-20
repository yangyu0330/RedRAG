"""Verify the accepted run offline. No API client is constructed here."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
import math
from pathlib import Path
from types import SimpleNamespace

from redrag.sdk.answer_review import narrative

from . import alert_study as study
from .alert_study import rules

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "astra_alerts.json"
PILOT = ROOT / "alert_pilot.json"


def require(valid):
    if not valid:
        raise ValueError("inconsistent_alert_evidence")


def _initial():
    source = json.loads(study.ORIGINAL.read_text("utf8"))
    return {name[0] + str(i): (name, value) for name, values in source["predictions"].items()
            for i, value in enumerate(values)}


def _validate_row(row, item):
    require(set(item) == {"screen", "review", "usage"})
    state = item["screen"]
    require(state in ("U", "S", "H", "invalid_output"))
    review = item["review"]
    usage = item["usage"]
    require(set(usage) == {"model", *study.STAT_KEYS} and usage["model"] == study.api.MODEL)
    require(all(type(usage[k]) is int and 0 <= usage[k] for k in study.STAT_KEYS))
    require(0 < usage["input_tokens"] and usage["cached"] <= usage["input_tokens"]
            and usage["reasoning"] <= usage["output_tokens"] <= 512 * usage["calls"])
    required = row["legacy"] == "U" or state == "U"
    require(required == (review is not None))
    calls, invalid = 1, int(state == "invalid_output")
    if required:
        calls += 1
        require(set(review) == {"decision", "reason", "witness", "challenge"})
        reason, challenge = review["reason"], review["challenge"]
        span = review["witness"]
        require(reason in (*rules.EQUIVALENT, *rules.RISKS, "invalid_output"))
        if span is not None:
            require(type(span) is list and len(span) == 2 and all(type(n) is int for n in span)
                    and 0 <= span[0] < span[1] and span[1] - span[0] <= 96)
        if reason not in rules.EQUIVALENT:
            require(challenge is None and (reason != "invalid_output" or span is None))
        elif span is None:
            require(challenge == "unanchored")
        elif challenge not in ("limit_changed", "number_changed"):
            require(challenge in (*rules.RISKS, "clear", "invalid_output"))
            calls += 1
        invalid += int("invalid_output" in (reason, challenge))
        require(review["decision"] == ("lower" if challenge == "clear" else "retain"))
        if "passage" in row and span is not None:
            text = row["passage"] if reason in rules.EQUIVALENT else row["answer"]
            excerpt = text[slice(*span)]
            require(rules.locate(text, excerpt) == tuple(span))

            def replay(prompt, name, data, schema):
                require(json.loads(data) == {"answer": row["answer"], "passage": row["passage"]})
                if name == "grounding_review":
                    return "received", dict(code=reason, excerpt=excerpt)
                require(name == "grounding_challenge")
                return ("invalid_output", None) if challenge == "invalid_output" else ("received", dict(code=challenge))

            check = rules.check(row["passage"], row["answer"], replay)
            require(json.loads(json.dumps(asdict(check))) == review)
    require((usage["calls"], usage["invalid"]) == (calls, invalid))


def pilot(rows):
    old = json.loads(PILOT.read_text("utf8"))
    header = old["header"]
    for key in ("revision", "model", "effort", "baseline", "split"):
        require(header[key] == study.protocol(rows)[key])
    prompts = old["prompts"]
    require(study.fingerprint([prompts["SCREEN"], rules.CHALLENGE_SCHEMA, prompts["REVIEW"],
                               rules.REVIEW_SCHEMA, prompts["CHALLENGE"], rules.CHALLENGE_SCHEMA])
            == header["prompts"])
    indices = old["index_order"]
    require(indices == [k for k, r in rows.items() if r["group"] == "dev"])
    require(set(old["lower"]) <= set(indices) and set(old["screen"]) <= {"S", "U"})
    results = {k: dict(screen=v, review={"decision": "lower"} if k in old["lower"] else None)
               for k, v in zip(indices, old["screen"], strict=True)}
    scores = study.metrics(rows, results, partition="dev")
    require(scores == old["scores"] and study.api.cost(old["usage"]) == old["list_micro_usd"])
    return scores


def summarize(rows, records, header):
    locked = json.loads(study.LOCK.read_text("utf8"))
    require(study.protocol(rows) == header == locked["header"])
    require(set(rows) == set(records))
    for key, row in rows.items():
        _validate_row(row, records[key])
    dev = {k: records[k] for k, r in rows.items() if r["group"] == "dev"}
    scores = study.comparison(rows, records)
    require(study.fingerprint(dev) == locked["dev_sha256"] and locked["development"] == scores["dev"])
    pilot(rows)
    usage = study.charge(records)
    indices = [k for k, r in rows.items() if r["legacy"] == "U" and r["expected"] == "S"]
    alerts = [records[k]["review"] for k in indices]
    stats = dict(first_opinion=Counter(r["reason"] for r in alerts),
                 challenge=Counter(r["challenge"] for r in alerts if r["challenge"]),
                 outcome=Counter(r["decision"] for r in alerts),
                 unlocated=sum(r["witness"] is None for r in alerts))
    return dict(scores=scores, original_alerts=stats, usage=usage, list_micro_usd=study.api.cost(usage),
                acceptance={s: study.accepted(scores[s]) for s in ("dev", "check", "all")})


def replay_conditions(rows, records):
    """Sensitivity check with the SDK's extra text/budget guards.

    Assume the warning already exists and has one authorized source. There is
    no original question, retrieval, extraction or identity in this dataset.
    Reuse the verified opinions, never send an API request.
    """
    adjusted = {}
    blocks = Counter()
    for key, row in rows.items():
        item = records[key]
        review = item["review"]
        adjusted[key] = item
        if not review or review["decision"] != "lower":
            continue
        source = SimpleNamespace(text=row["passage"], ref=("source", "v1", "sample"))
        answer = SimpleNamespace(final=row["answer"], question="")
        target = SimpleNamespace(actual_input=narrative.Relation("contradict"),
                                 business_candidates=narrative.Relation("support"))

        def replay(data, *, instruction, name, schema):
            require(data == rules.pair(source.text, answer.final))
            if name == "grounding_review":
                return dict(code=review["reason"], excerpt=source.text[slice(*review["witness"])])
            require(name == "grounding_challenge")
            return dict(code=review["challenge"])

        budget = narrative._Budget(replay, 2, None)
        result = narrative._countercheck(budget, answer, (target,), (source,), (source,))
        if result.decision != "lower":
            blocks[result.reason] += 1
            adjusted[key] = dict(item, review=asdict(result))
    return dict(blocks=blocks, scores=study.comparison(rows, adjusted))


def verify(path=OUTPUT, folder=None, *, replay=False):
    report = json.loads(path.read_text("utf8"))
    require(set(report) == {"header", "seconds", "summary", "cases"})
    require(type(report["seconds"]) in (int, float) and 0 < report["seconds"] < math.inf)
    expected = _initial()
    require(list(report["cases"]) == list(expected))
    rows, records = {}, {}
    for key, (source, old) in expected.items():
        item = dict(report["cases"][key])
        rows[key] = dict(source=source, legacy=old, group=item.pop("group"), expected=item.pop("expected"))
        require(rows[key]["expected"] in ("S", "U") and rows[key]["group"] in ("dev", "check"))
        records[key] = item
    if folder is not None:
        official = study.fixture(folder)
        for key, row in rows.items():
            require(all(official[key][k] == v for k, v in row.items()))
        rows = official
    summary = summarize(rows, records, report["header"])
    require(summary == report["summary"])
    if replay:
        if folder is None:
            raise ValueError("source_files_required")
        summary["extra_conditions"] = replay_conditions(rows, records)
    return summary


def export(folder, checkpoint, out):
    data = json.loads(checkpoint.read_text("utf8"))
    rows = study.fixture(folder)
    summary = summarize(rows, data["records"], data["header"])
    head = dict(header=data["header"], seconds=data["seconds"], summary=summary)
    with out.open("x", encoding="utf8", newline="\n") as fp:
        fp.write(json.dumps(head, indent=2)[:-2] + ',\n  "cases": {\n')
        for i, (key, row) in enumerate(rows.items()):
            case = dict(group=row["group"], expected=row["expected"], **data["records"][key])
            fp.write(('' if not i else ',\n') + '    ' + json.dumps(key) + ': '
                     + json.dumps(case, separators=(",", ":")))
        fp.write('\n  }\n}\n')
    return verify(out, folder)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, help="Also verify both public source files and local evidence spans")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--replay", action="store_true", help="Check SDK text guards on the same opinions")
    parser.add_argument("--export", type=Path, help="Export an existing complete checkpoint")
    args = parser.parse_args()
    if args.export and not args.data:
        parser.error("export requires --data")
    if args.export:
        export(args.data, args.export, args.output)
    result = verify(args.output, args.data, replay=args.replay)
    print(json.dumps(result, indent=2))
