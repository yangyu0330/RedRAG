"""One-passage benchmark only. This is not an evaluation of access or disclosure."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

from . import ko_baseline as baseline
from .strong_model import MODEL, EFFORT, Provider, client, cost, save_progress


def selection(rows, split, full):
    if full:
        return list(range(len(rows)))
    # Before running the API, fix 25 per label per split independently of earlier predictions.
    def rank(i):
        return sha256(f"redrag-ko-paired-1/{split}/{rows[i]['id']}".encode()).digest()
    return sorted(i for label in ("SUPPORTED", "HALLUCINATED")
                  for i in sorted((j for j, row in enumerate(rows) if row["label"] == label), key=rank)[:25])


def fixture(folder, full):
    earlier = json.loads(Path(__file__).with_name("ko_baseline_result.json").read_text("utf8"))
    prompt = sha256(baseline.PROMPT.encode()).hexdigest()
    if earlier["revision"] != baseline.REVISION or earlier["prompt"] != prompt:
        raise ValueError("unexpected_local_model_baseline")
    data, ids, local = {}, {}, {}
    for split in baseline.FILES:
        rows = baseline.rows(folder, split)
        indices = selection(rows, split, full)
        data[split] = [rows[i] for i in indices]
        ids[split] = sha256(json.dumps(indices).encode()).hexdigest()
        local[split] = "".join(earlier["splits"][split]["predictions"][i] for i in indices)
    header = dict(revision=baseline.REVISION, prompt=prompt, model=MODEL, effort=EFFORT, full=full,
                  baseline=earlier["alias"], ordered_indices=ids)
    return header, data, local


def summarize(data, previous, predictions):
    if set(predictions) != set(data):
        raise ValueError("wrong_splits")
    totals = {}
    for split, rows in data.items():
        labels, local = predictions[split], previous[split]
        pairs = Counter()
        for row, a, b in zip(rows, local, labels, strict=True):
            expect = "S" if row["label"] == "SUPPORTED" else "U"
            pairs[("both" if a == expect else "api_only") if b == expect
                  else ("local_only" if a == expect else "neither")] += 1
        totals[split] = dict(api=baseline.summarize(rows, labels), local=baseline.summarize(rows, local),
                             correct=pairs)
    return totals


def reuse(folder, sample):
    verify(folder, sample)
    previous = json.loads(sample.read_text("utf8"))
    if previous["header"]["full"]:
        raise ValueError("expected_sample")
    saved = {split: dict(zip(selection(baseline.rows(folder, split), split, False),
                             previous["predictions"][split], strict=True)) for split in baseline.FILES}
    return previous, saved


def run(folder, output, checkpoint, full, sample=None):
    header, data, local = fixture(folder, full)
    if output.exists() or checkpoint == output:
        raise ValueError("choose_new_output")
    study = dict(header=header, predictions={k: "" for k in data}, seconds=0,
                 usage=dict.fromkeys(("calls", "input_tokens", "output_tokens", "cached", "reasoning", "invalid"), 0))
    saved = {}
    if sample is not None:
        if not full:
            raise ValueError("full_only")
        previous, saved = reuse(folder, sample)
        study.update(usage=previous["usage"], seconds=previous["seconds"],
                     reused=sum(map(len, saved.values())))
    if checkpoint.exists():
        study = json.loads(checkpoint.read_text("utf8"))
        if study["header"] != header or study.get("reused", 0) != sum(map(len, saved.values())):
            raise ValueError("wrong_run")
    usage, predictions, elapsed = study["usage"], study["predictions"], study["seconds"]
    start = perf_counter()
    with client() as session:
        ask = Provider(session, usage, 10_000_000 if full else 1_000_000)
        for split, rows in data.items():
            for i, item in enumerate(rows[len(predictions[split]):], len(predictions[split])):
                if i in saved.get(split, {}):
                    predictions[split] += saved[split][i]
                    continue
                body = json.dumps(dict(passage=item["context"], answer=item["answer"]), ensure_ascii=False)
                try:
                    label = ask(body, instruction=baseline.PROMPT, name="baseline", schema=baseline.SCHEMA)["label"]
                except ValueError:
                    label = "E"
                predictions[split] += label
                study.update(seconds=round(elapsed + perf_counter() - start, 3), list_micro_usd=cost(usage))
                save_progress(study, checkpoint)
                n = len(predictions[split])
                if n == 1 or n % 10 == 0 or n == len(rows):
                    print(split, n, usage["invalid"], cost(usage), flush=True)
                if predictions[split].endswith("EEE"):
                    raise ValueError("repeated_invalid_results")
    study["summary"] = summarize(data, local, predictions)
    with output.open("x", encoding="utf8") as f:
        json.dump(study, f, ensure_ascii=False, indent=2)
        f.write("\n")


def verify(folder, output, sample=None):
    study = json.loads(output.read_text("utf8"))
    header, data, local = fixture(folder, study["header"]["full"])
    if (header != study["header"] or cost(study["usage"]) != study["list_micro_usd"]
            or study["usage"]["calls"] != sum(map(len, data.values()))
            or any(set(labels) - set("SUHE") for labels in study["predictions"].values())
            or summarize(data, local, study["predictions"]) != study["summary"]):
        raise ValueError("inconsistent_public_study")
    if sample is not None:
        if not header["full"]:
            raise ValueError("full_only")
        previous, saved = reuse(folder, sample)
        if (study.get("reused") != previous["usage"]["calls"]
                or previous["usage"]["model"] != study["usage"]["model"]
                or any(study["predictions"][split][i] != label
                       for split, values in saved.items() for i, label in values.items())):
            raise ValueError("sample_mismatch")
    return study["summary"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--run-public", type=Path, metavar="CHECKPOINT")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--reuse-sample", type=Path)
    args = parser.parse_args()
    if args.run_public:
        run(args.folder, args.output, args.run_public, args.full, args.reuse_sample)
    for name, result in verify(args.folder, args.output, args.reuse_sample).items():
        print(name, result["api"]["matrix"], result["correct"])
