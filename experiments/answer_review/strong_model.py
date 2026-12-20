"""Opt-in offline comparison on the repository's frozen synthetic cases.

No customer input, arbitrary URLs, uploaded files, returned text or API
credentials in artifacts. Reuses local scoring, including citation checks.
"""
import argparse
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
import re
from time import perf_counter, sleep

import httpx
from redrag.sdk.answer_review.cloud import EFFORT, ENDPOINT, MODEL, decode, request_body

from redrag.sdk.answer_review import narrative
from . import order_probe, passage_probe, prose_study, scope_study

# Standard list rates, USD/million, ignoring discounts. Not a billing statement.
INPUT, OUTPUT = 8, 40
CAP_MICRO_USD = 2_500_000


def cost(usage):
    return INPUT * usage["input_tokens"] + OUTPUT * usage["output_tokens"]


class StopStudy(SystemExit):
    """Transport/budget failures stop the run, never silently switch providers."""


class Provider:
    def __init__(self, client, usage, cap=CAP_MICRO_USD):
        self.client, self.usage, self.cap = client, usage, cap

    def __call__(self, data, *, instruction, name, schema):
        request = request_body(data, instruction, name, schema)
        limit = request["max_output_tokens"]
        # Use a conservative input estimate before each call, actual usage afterwards.
        bound = len(json.dumps(request, ensure_ascii=False).encode()) + 512
        if cost(self.usage) + INPUT * bound + OUTPUT * limit > self.cap:
            raise StopStudy("cost_guard")
        try:
            response = self.client.post(ENDPOINT, json=request)
            payload = response.json()
        except Exception:
            raise StopStudy("provider_unavailable") from None
        if response.status_code != 200:
            kind = (payload.get("error") or {}).get("code")
            safe = {"rate_limit_exceeded", "insufficient_quota", "model_not_found",
                    "unsupported_parameter", "invalid_json_schema", "invalid_api_key", "billing_hard_limit_reached"}
            raise StopStudy(f"provider_http_{response.status_code}_{kind if kind in safe else 'other'}")
        revision = payload.get("model", "")
        if not re.fullmatch(re.escape(MODEL) + r"(-\d{4}-\d{2}-\d{2})?", revision):
            raise StopStudy("unexpected_model")
        if self.usage.setdefault("model", revision) != revision:
            raise StopStudy("changed_model")
        usage = payload["usage"]
        counts = dict(input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
                      cached=(usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
                      reasoning=(usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0))
        if any(type(v) is not int or v < 0 for v in counts.values()):
            raise StopStudy("invalid_usage")
        for key, value in counts.items():
            self.usage[key] += value
        self.usage["calls"] += 1
        try:
            return decode(payload, schema)
        except (KeyError, TypeError, IndexError, ValueError, RecursionError):
            self.usage["invalid"] += 1
            raise ValueError("no_valid_decision") from None


def client():
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise StopStudy("missing_local_key")
    return httpx.Client(headers={"Authorization": "Bearer " + key}, timeout=90.0,
                        trust_env=False, follow_redirects=False)


def header():
    prompts = [narrative._EXTRACT, narrative._COMPARE, narrative._PARTS, narrative._CHECK,
               scope_study.PROMPT, passage_probe.PROMPT, passage_probe.SCHEMA]
    return dict(protocol="synthetic-paired-v1", model=MODEL, effort=EFFORT,
                prompt_sha256=sha256(json.dumps(prompts, sort_keys=True).encode()).hexdigest(),
                prose_sha256=sha256(prose_study.CASES.read_text("utf8").encode()).hexdigest(),
                scope_sha256=scope_study.header()["cases"])


def summarize(records):
    return dict(prose=prose_study.summarize(records["prose"]), scope=scope_study.summarize(records["scope"]),
                order=order_probe.summarize({"records": records["scope"]}, records["order"]),
                isolated=passage_probe.summarize(records["isolated"]))


def collect(ask, records, save):
    def send(_unused, *a, **kw):
        return ask(*a, **kw)

    for i, (item, answer, candidates, index) in enumerate(prose_study.inputs()):
        if i < len(records["prose"]):
            continue
        result = narrative._review_text(answer, candidates, 9, ask)
        records["prose"].append(prose_study.measure(item, answer, result, index))
        save("prose", i+1)
    for section in ("scope", "order", "isolated"):
        for i, item in enumerate(scope_study.cases()):
            if i < len(records[section]):
                continue
            pools, row = scope_study.pools(item), {"id": item["id"]}
            if section == "scope":
                arms = scope_study.ARMS
                start = i % len(arms)
                for arm in arms[start:] + arms[:start]:
                    row[arm] = scope_study.evaluate(None, item, pools[arm], ask=send)
            elif section == "order":
                row["choice"] = scope_study.evaluate(None, item, pools["wide"][::-1], ask=send)
            else:
                texts = dict(input=item["sent"], first=item["inside"][0], second=item["inside"][1])
                for k in tuple(permutations(texts))[i % 6]:
                    row[k] = passage_probe.evaluate(None, item, texts[k], ask=send)
            records[section].append(row)
            save(section, i+1)


def save_progress(study, checkpoint):
    temp = checkpoint.with_suffix(checkpoint.suffix + ".tmp")
    temp.write_text(json.dumps(study), encoding="utf8")
    for retry in range(10):
        try:
            temp.replace(checkpoint)
            return
        except PermissionError:  # Windows can hold a brief file read lock.
            if retry == 9:
                raise
            sleep(0.1)


def run(output, checkpoint):
    if output.exists() or output == checkpoint:
        raise ValueError("choose_new_output")
    study = dict(header=header(), records=dict(prose=[], scope=[], order=[], isolated=[]),
                 usage=dict.fromkeys(("calls", "input_tokens", "output_tokens", "cached", "reasoning", "invalid"), 0),
                 seconds=0)
    if checkpoint.exists():
        study = json.loads(checkpoint.read_text("utf8"))
        if study["header"] != header():
            raise ValueError("different_study")
    usage, start, elapsed = study["usage"], perf_counter(), study["seconds"]

    def save(section, n):
        study.update(seconds=round(elapsed + perf_counter() - start, 3), list_micro_usd=cost(usage))
        save_progress(study, checkpoint)
        print(section, n, usage["calls"], usage["invalid"], cost(usage), flush=True)

    with client() as http:
        collect(Provider(http, usage), study["records"], save)
    study["summary"] = summarize(study["records"])
    with output.open("x", encoding="utf8") as f:
        json.dump(study, f, indent=2)
        f.write("\n")


def verify(output):
    report = json.loads(output.read_text("utf8"))
    scores = summarize(report["records"])
    if (report["header"] != header() or report["summary"] != scores
            or report["usage"]["calls"] != scores["prose"]["calls"] + 126
            or cost(report["usage"]) != report["list_micro_usd"]):
        raise ValueError("study_mismatch")
    return scores


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--run-synthetic", type=Path, metavar="CHECKPOINT")
    args = parser.parse_args()
    if args.run_synthetic:
        run(args.output, args.run_synthetic)
    print(json.dumps(verify(args.output)))
