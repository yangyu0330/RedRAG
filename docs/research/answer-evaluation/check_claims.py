"""Design experiment only. Use the bundled synthetic examples and a trusted local model."""

import argparse
import http.client
import json
from pathlib import Path
from time import perf_counter


CASES = Path(__file__).with_name("claim_cases.json")
EXTRACT = """Extract verifiable claims from the final Korean answer in order.
Use the question only to resolve omitted subjects and confirmations. For 'yes' or 'no',
write the confirmed or denied proposition. Do not add facts. Preserve conditions, dates,
currency, negation and quantifiers. One claim per fact. For each claim return the shortest
exact answer substring containing its value as span, and the standalone Korean claim as text.
A pure refusal gives an empty list. Output JSON only."""
COMPARE = """Decide if the single given passage supports, contradicts or gives insufficient
information about the claim. Preserve subject, timing, unit, predicate and qualifiers.
Narrower coverage without a counterexample is unknown. Use no other knowledge, except for
simple unit conversions. For support or contradict return a short exact substring of the
passage as evidence. For unknown return the empty string. Output JSON only."""
STRING = {"type": "string", "maxLength": 180}
LABELS = ["support", "contradict", "unknown"]


def record(**fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


CLAIMS = record(claims=dict(type="array", items=record(span=STRING, text=STRING), maxItems=4))
CHECK = record(label=dict(type="string", enum=LABELS), evidence=STRING)


def infer(options, instruction, data, schema, stats):
    client = http.client.HTTPConnection("127.0.0.1", options.port, timeout=120)
    prompt = [dict(role="system", content=instruction),
              dict(role="user", content=json.dumps(data, ensure_ascii=False))]
    request = dict(model=options.alias, temperature=0, seed=17, max_tokens=384, stream=False,
                   messages=prompt, response_format=dict(type="json_schema",
                   json_schema=dict(name="study", schema=schema)))
    start = perf_counter()
    try:
        client.request("POST", "/v1/chat/completions", json.dumps(request),
                       {"Content-Type": "application/json"})
        reply = client.getresponse()
        if reply.status != 200:
            raise RuntimeError
        result = json.loads(reply.read(65536))
        choice = result["choices"][0]
        if result["model"] != options.alias or choice["finish_reason"] != "stop":
            raise ValueError
        return json.loads(choice["message"]["content"])
    finally:
        client.close()
        stats.append(round(perf_counter() - start, 3))


def compare(options, text, passage, stats, instruction=COMPARE):
    try:
        check = infer(options, instruction, dict(claim=text, passage=passage), CHECK, stats)
        quote, label = check["evidence"], check["label"]
        if (label not in LABELS or type(quote) is not str or quote not in passage
                or (quote != "" if label == "unknown" else not quote.strip())):
            raise ValueError
        return dict(label=label, evidence=quote)
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError, http.client.HTTPException):
        return dict(label="error", evidence="")


def run(options, case):
    times, claims = [], []
    try:
        raw = infer(options, EXTRACT, dict(question=case["question"], answer=case["answer"]), CLAIMS, times)
        items = raw["claims"]
        if type(items) is not list or len(items) > 4:
            raise ValueError
        for item in items:
            span, text = item["span"], item["text"]
            if (type(span) is not str or not span.strip() or span not in case["answer"]
                    or type(text) is not str or not text.strip()):
                raise ValueError
            claims.append(dict(span=span, text=text))
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError, http.client.HTTPException):
        return dict(id=case["id"], state="error", claims=[], seconds=times)
    for claim in claims:
        for side in ("context", "reference"):
            claim[side] = compare(options, claim["text"], case[side], times)
    return dict(id=case["id"], state="ok", claims=claims, seconds=times)


def summarize(cases, results):
    if len(results) != len(cases) or len({row["id"] for row in cases}) != len(cases):
        raise ValueError("Incomplete set of examples")
    aligned = pairs = correct = 0
    for case, result in zip(cases, results, strict=True):
        if case["id"] != result["id"]:
            raise ValueError("Order changed")
        gold, actual = case["expected"], result["claims"]
        ready = (result["state"] == "ok" and len(gold) == len(actual)
                 and all(key in c["span"] for (key, _, _), c in zip(gold, actual)))
        if not ready:
            continue
        aligned += 1
        pairs += len(actual)
        correct += sum((a, b) == (c["context"]["label"], c["reference"]["label"])
                       for (_, a, b), c in zip(gold, actual))
    return dict(cases=len(cases), span_aligned_cases=aligned, expected_claims=sum(len(c["expected"]) for c in cases),
                aligned_claims=pairs, both_labels_correct=correct, calls=sum(len(r["seconds"]) for r in results),
                seconds=round(sum(sum(r["seconds"]) for r in results), 3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alias", default="redrag-qwen3")
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--read", type=Path, help="Recount a previous synthetic run without contacting a model.")
    args = parser.parse_args()
    dataset = json.loads(CASES.read_text(encoding="utf8"))
    rows = []
    if args.read:
        rows = json.loads(args.read.read_text(encoding="utf-8-sig"))["results"]
    else:
        for test in dataset:
            rows.append(run(args, test))
    print(json.dumps(dict(summary=summarize(dataset, rows), results=rows), ensure_ascii=False, indent=2))
