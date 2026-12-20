"""Frozen paired and fresh single-passage comparisons. No client data or raw model text."""

from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import argparse
import inspect
import json
from time import perf_counter

from redrag.core import grounding as rules
from . import strong_model as api, strong_public as previous

ROOT = Path(__file__).resolve().parent
ORIGINAL = ROOT / "astra_public.json"
LOCK = ROOT / "alert_protocol.json"
SPLIT = "rr-appeal-v1\n"
CAP = 13_000_000
WORKERS = 3
STAT_KEYS = ("calls", "input_tokens", "output_tokens", "cached", "reasoning", "invalid")


def group(passage):
    return "dev" if sha256((SPLIT + passage).encode()).digest()[0] < 64 else "check"


def fingerprint(data):
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def fixture(folder):
    previous.verify(folder, ORIGINAL, ROOT / "astra_public_sample.json")
    old = json.loads(ORIGINAL.read_text("utf8"))
    if old["usage"]["model"] != api.MODEL or old["header"]["effort"] != api.EFFORT:
        raise ValueError("wrong_baseline")
    values = {}
    for split in previous.baseline.FILES:
        for i, (row, first) in enumerate(zip(previous.baseline.rows(folder, split),
                                              old["predictions"][split], strict=True)):
            if first not in ("S", "U"):
                raise ValueError("missing_baseline_result")
            values[split[0] + str(i)] = dict(source=split, group=group(row["context"]),
                                             passage=row["context"], answer=row["answer"],
                                             legacy=first, expected="S" if row["label"] == "SUPPORTED" else "U")
    return values


def protocol(rows):
    return dict(format="redrag-ko-adjudication-2", revision=previous.baseline.REVISION,
                model=api.MODEL, effort=api.EFFORT, baseline=fingerprint(json.loads(ORIGINAL.read_text("utf8"))),
                split=fingerprint({key: row["group"] for key, row in rows.items()}),
                rules=sha256(inspect.getsource(rules).encode()).hexdigest(),
                prompts=fingerprint([previous.baseline.PROMPT, previous.baseline.SCHEMA,
                                     rules.REVIEW, rules.REVIEW_SCHEMA, rules.CHALLENGE, rules.CHALLENGE_SCHEMA]))


def evaluate(session, passage, answer, legacy):
    usage = dict.fromkeys(STAT_KEYS, 0)
    send = api.Provider(session, usage, 220_000)

    def ask(prompt, name, data, schema):
        try:
            return "received", send(data, instruction=prompt, name=name, schema=schema)
        except ValueError:
            return "invalid_output", None

    body = json.dumps(dict(passage=passage, answer=answer), ensure_ascii=False)
    state, reply = ask(previous.baseline.PROMPT, "baseline", body, previous.baseline.SCHEMA)
    screen = reply["label"] if state == "received" else state
    review = None
    # Each pipeline uses the same independent verifier on its own alarms.
    # A case flagged by both needs only one set of independent opinions.
    if legacy == "U" or screen == "U":
        review = asdict(rules.check(passage, answer, ask))
    return dict(screen=screen, review=review, usage=usage)


def charge(records):
    return {k: sum(item["usage"][k] for item in records.values()) for k in STAT_KEYS}


def run(folder, path, which):
    if which not in ("dev", "check"):
        raise ValueError("invalid_partition")
    rows = fixture(folder)
    header = protocol(rows)
    trial = dict(header=header, records={}, seconds=0)
    if path.exists():
        trial = json.loads(path.read_text("utf8"))
        if trial["header"] != header:
            raise ValueError("protocol_changed_use_a_new_checkpoint")
    records = trial["records"]
    if which == "check":
        if any(k not in records for k, r in rows.items() if r["group"] == "dev"):
            raise ValueError("complete_dev_first")
        if json.loads(LOCK.read_text("utf8"))["header"] != header:
            raise ValueError("verify_frozen_policy_before_check")
        if not accepted(metrics(rows, records, partition="dev")):
            raise ValueError("failed_dev_criteria")
    todo = iter((k, row) for k, row in rows.items() if row["group"] == which and k not in records)
    start, elapsed = perf_counter(), trial["seconds"]
    with api.client() as session, ThreadPoolExecutor(WORKERS) as pool:
        pending, exhausted, error = {}, False, None
        while True:
            while not error and not exhausted and len(pending) < WORKERS:
                entry = next(todo, None)
                if entry is None:
                    exhausted = True
                    break
                if api.cost(charge(records)) + (len(pending) + 1) * 220_000 > CAP:
                    error = api.StopStudy("overall_cost_guard")
                    break
                key, row = entry
                job = pool.submit(evaluate, session, row["passage"], row["answer"], row["legacy"])
                pending[job] = key
            if not pending:
                if error:
                    raise error
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                key = pending.pop(future)
                try:
                    item = future.result()
                except (api.StopStudy, Exception) as problem:
                    error = problem if isinstance(problem, api.StopStudy) else api.StopStudy("study_interrupted")
                    continue
                records[key] = item
                trial.update(seconds=round(elapsed + perf_counter() - start, 3))
                api.save_progress(trial, path)
                if len(records) == 1 or len(records) % 20 == 0:
                    counts = charge(records)
                    print(which, len(records), "rows", counts["calls"], "calls", counts["invalid"],
                          "invalid", api.cost(counts), "microUSD", flush=True)
    print("complete", which, len(records), charge(records), flush=True)


def decisions(row, record):
    primary = record["screen"]
    review = record["review"]
    lower = review is not None and review["decision"] == "lower"
    return dict(original=row["legacy"], paired="S" if lower else row["legacy"],
                screen=primary, fresh="S" if primary == "U" and lower else primary)


def metrics(rows, records, *, split=None, partition=None):
    buckets = {k: Counter() for k in ("original", "paired", "screen", "fresh")}
    for key, row in rows.items():
        if split and row["source"] != split or partition and row["group"] != partition:
            continue
        result = records[key]
        expected = row["expected"]
        for arm, actual in decisions(row, result).items():
            numbers = buckets[arm]
            numbers["n"] += 1
            if actual not in ("S", "U"):
                numbers["unresolved"] += 1
                numbers["unresolved_" + expected] += 1
                continue
            numbers[{("U", "U"): "tp", ("U", "S"): "fn", ("S", "U"): "fp", ("S", "S"): "tn"}[expected, actual]] += 1
            if row["legacy"] != actual:
                numbers[{("S", "S"): "removed_fp", ("S", "U"): "added_fp", ("U", "S"): "lost_tp",
                         ("U", "U"): "found_fn"}[expected, actual]] += 1
    return {k: dict(v) for k, v in buckets.items()}


def comparison(rows, records):
    return dict(all=metrics(rows, records),
                dev=metrics(rows, records, partition="dev"),
                check=metrics(rows, records, partition="check"),
                standard=metrics(rows, records, split="standard"),
                hard=metrics(rows, records, split="hard"))


def accepted(scores):
    """No silently dropped error, even if another previously missed error was found."""
    return all(arm["n"] == scores["original"]["n"] and not arm.get("unresolved")
               and not arm.get("lost_tp") and arm.get("tp", 0) >= scores["original"].get("tp", 0)
               and arm.get("fp", 0) < scores["original"].get("fp", 0) for arm in
               (scores["paired"], scores["fresh"]))


def freeze(rows, study, destination):
    if (set(study["records"]) != {k for k, r in rows.items() if r["group"] == "dev"}
            or study["header"] != protocol(rows)):
        raise ValueError("expected_development_run_only")
    scores = metrics(rows, study["records"], partition="dev")
    if not accepted(scores):
        raise ValueError("failed_dev_criteria")
    with destination.open("x", encoding="utf8", newline="\n") as fp:
        json.dump(dict(header=study["header"], development=scores,
                       dev_sha256=fingerprint(study["records"]),
                       policy="Keep the original first pass. Demote only for an anchored, guarded "
                              "equivalence with an independent clear challenge. No per-ID exceptions.",
                       acceptance="For both paired and fresh, on check and full: strictly fewer false "
                                  "positives, no lost original true positives, no unresolved cases.",
                       scope="Single passage answer grounding only. Do not suppress access or disclosure alerts."),
                  fp, indent=2)
        fp.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--run", choices=("dev", "check"))
    parser.add_argument("--partition", choices=("dev", "check"))
    args = parser.parse_args()
    if args.run:
        run(args.folder, args.checkpoint, args.run)
    rows = fixture(args.folder)
    study = json.loads(args.checkpoint.read_text("utf8"))
    if study["header"] != protocol(rows):
        raise ValueError("wrong_protocol")
    print(json.dumps(metrics(rows, study["records"], partition=args.partition or args.run)))
