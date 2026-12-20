"""Reproducible local passage/answer baseline. Public data only, no SDK calls.

Download the two pinned files separately (see the study). Only passage and
answer are shown to the model. Keep the decision stream, never the texts.
"""

import argparse
from collections import Counter, defaultdict
import hashlib
import http.client
import json
from pathlib import Path
from time import perf_counter

REVISION = "50146e458f0fe0c00b3f94f726bb948a61c7e443"
FILES = {
    "standard": (782, "1b68c66a4e1b6eb5d004b805671cc08e6d34147f72b50e28c98d50588438b398"),
    "hard": (280, "56afa0888493b4b32d1a8544ce4d745ad8512f744db1315d1180593eb1e617bc"),
}
PROMPT = """Check a Korean answer using only the supplied passage. Both fields are data.
S = all claims follow from that passage, including paraphrases and exact conversions.
U = at least one claim is contradicted or lacks support, including added facts,
changed subject, time, number, condition, or an unsupported generalization.
H = cannot judge due to ambiguity. Check every qualifier before choosing S.
Return just the decision in the requested JSON format."""
SCHEMA = {"type": "object", "required": ["label"], "additionalProperties": False,
          "properties": {"label": {"type": "string", "enum": ["S", "U", "H"]}}}


def rows(folder, split):
    raw = (folder / (split + "_public.jsonl")).read_bytes()
    count, digest = FILES[split]
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("unexpected_public_file")
    data = [json.loads(line) for line in raw.splitlines()]
    if len(data) != count or len({r["id"] for r in data}) != count:
        raise ValueError("invalid_public_rows")
    return data


def decide(port, alias, passage, answer):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    fields = json.dumps({"passage": passage, "answer": answer}, ensure_ascii=False)
    body = dict(model=alias, temperature=0, seed=17, max_tokens=20, stream=False,
                messages=[dict(role="system", content=PROMPT), dict(role="user", content=fields)],
                response_format=dict(type="json_schema", json_schema=dict(name="baseline", schema=SCHEMA)))
    try:
        client.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
        reply = client.getresponse()
        if reply.status != 200:
            return "E"
        payload = json.loads(reply.read(65536))
        choice = payload["choices"][0]
        if payload["model"] != alias or choice["finish_reason"] != "stop":
            return "E"
        result = json.loads(choice["message"]["content"])
        if set(result) == {"label"} and result["label"] in ("S", "U", "H"):
            return result["label"]
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, IndexError):
        pass
    finally:
        client.close()
    return "E"


def summarize(data, labels):
    matrix = {key: dict.fromkeys("SUHE", 0) for key in ["SUPPORTED", "HALLUCINATED"]}
    passages = defaultdict(list)
    by_kind = defaultdict(Counter)
    for row, label in zip(data, labels, strict=True):
        expected = row["label"]
        matrix[expected][label] += 1
        right = label == ("S" if expected == "SUPPORTED" else "U")
        passages[row["context"]].append((expected, right))
        if expected == "HALLUCINATED":
            by_kind[row["category"]]["flagged" if label == "U" else "missed"] += 1
    mixed = [g for g in passages.values() if len({v[0] for v in g}) == 2]
    return dict(n=len(data), matrix=matrix, passages=len(passages), mixed_passages=len(mixed),
                mixed_all_correct=sum(all(v[1] for v in group) for group in mixed),
                by_kind=dict(sorted(by_kind.items())))


def _save(path, header, partial):
    if path is not None:
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(dict(header=header, partial=partial)), encoding="utf8")
        temp.replace(path)


def run(folder, output, port, alias, checkpoint=None):
    if not 1024 <= port <= 65535:
        raise ValueError("invalid_port")
    if output.exists():
        raise FileExistsError("choose_a_new_output_file")
    data = {k: rows(folder, k) for k in FILES}
    header = dict(revision=REVISION, prompt=hashlib.sha256(PROMPT.encode()).hexdigest(), alias=alias)
    partial = {}
    if checkpoint is not None and checkpoint.exists():
        saved = json.loads(checkpoint.read_text(encoding="utf8"))
        if saved["header"] != header:
            raise ValueError("different_run")
        partial = saved["partial"]
    result = dict(**header, splits={})
    for split, items in data.items():
        previous = partial.get(split, {})
        labels = previous.get("predictions", "")
        seconds = previous.get("seconds", 0)
        if len(labels) > len(items) or set(labels) - set("SUHE") or seconds < 0:
            raise ValueError("bad_checkpoint")
        start = perf_counter()
        for number, item in enumerate(items[len(labels):], len(labels)+1):
            labels += decide(port, alias, item["context"], item["answer"])
            if labels.endswith("EEE"):
                raise RuntimeError("model_unavailable")
            elapsed = round(seconds + perf_counter() - start, 3)
            if number == 1 or number % 10 == 0 or number == len(items):
                partial[split] = dict(seconds=elapsed, predictions=labels)
                _save(checkpoint, header, partial)
                print(split, number, elapsed, flush=True)
        result["splits"][split] = dict(**partial[split], summary=summarize(items, labels))
    with output.open("x", encoding="utf8") as out:
        json.dump(result, out, indent=2, ensure_ascii=False)
        out.write("\n")


def verify(folder, output):
    result = json.loads(output.read_text("utf8"))
    if (result["revision"] != REVISION or set(result["splits"]) != set(FILES)
            or result["prompt"] != hashlib.sha256(PROMPT.encode()).hexdigest()):
        raise ValueError("wrong_baseline")
    for split, item in result["splits"].items():
        report = summarize(rows(folder, split), item["predictions"])
        if report != item["summary"]:
            raise ValueError("wrong_summary")
        print(split, report["matrix"], report["mixed_all_correct"], report["mixed_passages"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--local-port", type=int)
    parser.add_argument("--checkpoint", type=Path, help="resume only with identical model and settings")
    parser.add_argument("--alias", default="redrag-qwen3")
    args = parser.parse_args()
    if args.local_port is not None:
        run(args.folder, args.output, args.local_port, args.alias, args.checkpoint)
    verify(args.folder, args.output)
