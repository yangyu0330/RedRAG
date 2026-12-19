"""Offline audit of the checked-in synthetic results. No model or network required."""

from argparse import Namespace
import json
from pathlib import Path
import sqlite3

from check_claims import summarize
from check_retrieved import trial
import lookup_study as products
from plain_text_study import corpus, measure, pairs, retrieve, words
from scope_study import count


BASE = Path(__file__).parent


def read(file):
    return json.loads((BASE / file).read_text(encoding="utf-8-sig"))


def verify():
    cases = read("claim_cases.json")
    lookup = read("lookup_run.json")
    plain = read("plain_text_run.json")
    extracted = read("claim_run.json")
    auto = read("retrieved_run.json")
    scope = read("scope_run.json")
    db = sqlite3.connect(":memory:")
    try:
        products.index(db)
        assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == lookup["chunks"]
        assert db.execute("SELECT count(DISTINCT product) FROM chunks").fetchone()[0] == lookup["documents"]
        for method in ("with_answer", "question", "metadata"):
            assert products.compare(db, method)["counts"] == lookup[method]["counts"]
        products.update(db)
        rows = corpus(cases)
        assert len(rows) == plain["documents"]
        for name, split in [("bigrams", pairs), ("tokens", words)]:
            assert measure(db, rows, cases, split) == plain[name]
        top = retrieve(db, rows, [case["question"] for case in cases], pairs)
    finally:
        db.close()
    assert summarize(cases, extracted["results"]) == extracted["summary"]
    assert trial(Namespace(read=BASE / "retrieved_run.json")) == auto
    for method in ("base", "scope"):
        assert count(scope["results"], method) == scope[method]

    together = 0
    seconds = 0
    for case, trace, selected, hits in zip(cases, extracted["results"], auto["results"], top, strict=True):
        assert case["id"] == trace["id"] == selected["id"]
        times = trace["seconds"]
        assert len(times) == 1 + 2 * len(trace["claims"])
        seconds += times[0] + sum(times[1::2]) + sum(selected["seconds"])
        for gold, claim, chosen in zip(case["expected"], trace["claims"], selected["labels"], strict=True):
            assert claim["span"] in case["answer"]
            for key in ("context", "reference"):
                verify_quote(claim[key], case[key])
            if chosen["index"]:
                source, passage = hits[chosen["index"] - 1]
                source_ok = source == case["id"]
            else:
                passage, source_ok = "", gold[2] == "unknown"
            verify_quote(chosen, passage)
            together += int(gold[0] in claim["span"] and claim["context"]["label"] == gold[1]
                            and chosen["label"] == gold[2] and source_ok)
    print(json.dumps(dict(first=extracted["summary"], retrieved=auto["summary"], joint=together,
                          combined_model_seconds=round(seconds, 3), base=scope["base"], scope=scope["scope"])))


def verify_quote(result, passage):
    quote, label = result["evidence"], result["label"]
    if label in ("support", "contradict"):
        assert quote.strip() and quote in passage
    else:
        assert label in ("unknown", "error") and not quote


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Enable Python assertions.")
    verify()
