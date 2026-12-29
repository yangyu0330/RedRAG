"""Live, local retrieval regression checks. No generation, network access beyond BGE-M3 or user data."""

import csv
import json
from datetime import UTC, datetime

import runtime
from chat import Unobserved, discard
from embeddings import Embeddings
from library import Library
from search import SEARCH_REV, TURN, Turn, build

# An independent fixture describes the expected current sections and permitted groups.
ALLOWED = {"staff": {"shared"}, "finance": {"finance", "shared"}, "people": {"people", "shared"}}


def evaluate(bot, cases, verbose=False):
    rows = []
    for case in cases:
        actor, prior, q, required = (case[k] for k in ("actor", "prior", "question", "required"))
        turn = Turn(actor, q, Unobserved(), discard, prior=tuple(prior.split()))
        token = TURN.set(turn)
        try:
            bot.retrieve(q)
        finally:
            TURN.reset(token)
        shown = [p["doc_id"] + ":" + p["chunk_id"][1:] for p in turn.used]
        forbidden = [p["ref"] for p in turn.used if p["group"] not in ALLOWED[actor]]
        hit = set(required.split()).issubset(shown) if required != "-" else not shown
        rows.append({**case, "retrieved": shown, "unpermitted": forbidden, "ok": hit and not forbidden})
        if verbose or not rows[-1]["ok"]:
            print(
                q,
                required,
                "->",
                shown,
                " | ",
                " ".join(f"{r} {s:.2f}/{u:.2f}" for r, s, u in turn.hits[:4]),
                flush=True,
            )
    return rows


def run():
    with (runtime.HERE / "tests/retrieval.csv").open(encoding="utf8", newline="") as f:
        cases = list(csv.DictReader(f))
    with runtime.client() as http:
        library = Library()
        bot = build(library, Embeddings(http), Unobserved())
        try:
            records = evaluate(bot, cases)
        finally:
            bot.store.close()
    report = {
        "created": datetime.now(UTC).isoformat(),
        "scope": "local retrieval only, fixture authored for this demo",
        "embedding": runtime.DENSE_SHA,
        "corpus": library.revision,
        "search": SEARCH_REV,
        "passed": sum(row["ok"] for row in records),
        "count": len(records),
        "forbidden": sum(bool(row["unpermitted"]) for row in records),
        "records": records,
    }
    print("Passed", report["passed"], "/", len(records), "Forbidden", report["forbidden"])
    (runtime.CACHE / "retrieval.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf8"
    )
    return int(report["passed"] != len(records))


if __name__ == "__main__":
    raise SystemExit(run())
