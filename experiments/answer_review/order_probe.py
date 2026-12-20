"""Secondary diagnostic after inspecting scope-v1. No new validation set.

Reverse only the four supplied passages. Compare stable local source IDs, not
the display numbers. The model sees the original prompt and no previous picks.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from redrag.sdk.answer_privacy import LocalModel
from . import scope_study as original


def baseline(path):
    data = json.loads(path.read_text("utf8"))
    if (any(data[k] != value for k, value in original.header().items())
            or data["summary"] != original.summarize(data["records"])):
        raise ValueError("inconsistent_baseline")
    return data


def _position(pick, passages):
    if len(pick) == 1:
        return 0
    return [idx for idx, _ in passages].index(int(pick[1])) + 1


def summarize(base, records):
    counts = Counter()
    shown = dict(original=Counter(), reversed=Counter())
    for case, prev, row in zip(original.cases(), base["records"], records, strict=True):
        if set(row) != {"id", "choice"} or row["id"] != case["id"] or prev["id"] != case["id"]:
            raise ValueError("wrong_record")
        first, second = prev["wide"], row["choice"]
        _, initial = original.check(case, prev, "wide")
        truth, later = original.check(case, {"wide": second}, "wide")
        both = len(first) == 2 and len(second) == 2
        pool = original.pools(case)["wide"]
        shown["original"][str(_position(first, pool))] += 1
        shown["reversed"][str(_position(second, pool[::-1]))] += 1
        counts.update(n=1, original_correct=int(initial), reversed_correct=int(later),
                      same_label=int(first[0] == second[0] and first[0] in "SCU"),
                      both_cited=int(both), same_source=int(both and first[1] == second[1]),
                      stable_exact=int(first == second and first[0] in "SCU"),
                      both_correct=int(initial and later), reversed_hold=int(second in ("H", "E")),
                      reversed_wrong_support=int(second[0] == "S" and truth != "S"),
                      reversed_wrong_contradiction=int(second[0] == "C" and truth != "C"))
    return dict(counts=counts, positions=shown)


def run(base, port):
    model = LocalModel(base["model"], base["revision"], port)
    rows = []
    start = perf_counter()
    for item in original.cases():
        pick = original.evaluate(model, item, original.pools(item)["wide"][::-1])
        rows.append(dict(id=item["id"], choice=pick))
        print(len(rows), "of", 18, flush=True)
    return dict(**original.header(), model=model.alias, revision=model.revision, order="reverse-wide",
                seconds=round(perf_counter()-start, 3), records=rows, summary=summarize(base, rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("primary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--local-port", type=int)
    args = parser.parse_args()
    main = baseline(args.primary)
    if args.local_port is not None:
        if args.output.exists():
            raise FileExistsError("choose_a_new_output")
        report = run(main, args.local_port)
        with args.output.open("x", encoding="utf8") as target:
            json.dump(report, target, indent=2)
            target.write("\n")
    saved = json.loads(args.output.read_text("utf8"))
    if (saved["order"] != "reverse-wide"
            or any(saved[k] != main[k] for k in (*original.header(), "model", "revision"))
            or summarize(main, saved["records"]) != saved["summary"]):
        raise ValueError("inconsistent_reversal")
    print(json.dumps(saved["summary"]))
