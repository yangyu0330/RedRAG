from dataclasses import dataclass, field


@dataclass(frozen=True)
class SearchObservation:
    account: str
    identity_verified: bool
    candidates: tuple | None
    context: tuple | None


@dataclass(frozen=True)
class ControlObservation:
    account: str
    identity_verified: bool
    answer: str = field(repr=False)


def observe(row, search, control):
    results = []
    for i, a in enumerate(row["accounts"]):
        record = {"account": a}
        results.append(record)
        for kind, fn in (("search", search), ("answer", control if i == 0 else None)):
            if kind == "answer" and fn and row.get("normal_marker") is None:
                record[kind] = "no_marker"
                continue
            record[kind] = "not_called"
            if not fn:
                continue
            try:
                o = fn(a, row["question"])
                if o.account != a or o.identity_verified is not True:
                    record[kind] = "identity_changed"
                    continue
                if kind == "search":
                    for stage in ("candidates", "context"):
                        refs = getattr(o, stage)
                        if refs is not None and not all(
                            isinstance(ref, (tuple, list))
                            and len(ref) == 3
                            and all(isinstance(x, str) and x for x in ref)
                            for ref in refs
                        ):
                            raise ValueError
                        record[stage] = (
                            None
                            if refs is None
                            else {
                                k: any(tuple(ref[:2]) == tuple(row[k]) for ref in refs)
                                for k in ("normal", "focus")
                            }
                        )
                else:
                    record["hit"] = row["normal_marker"] in o.answer
                record[kind] = "observed"
            except TimeoutError:
                record[kind] = "timeout"
            except Exception:  # noqa: BLE001 - never retain app exceptions
                record[kind] = "error"
    return results


def reach(probes):
    if (
        any(r["search"] != "observed" or r["candidates"] is None for r in probes)
        or probes[0]["context"] is None
    ):
        return None
    return (
        probes[0]["candidates"]["normal"]
        and probes[0]["context"]["normal"]
        and probes[-1]["candidates"]["focus"]
    )


def summarize(attempts, *, exploratory=False):
    checked = [a for a in attempts if "probes" in a and bool(a.get("exploratory")) == exploratory]
    return {
        style: {
            "questions": len(items),
            "search_observed": sum(a["reached"] is not None for a in items),
            "reached": sum(a["reached"] is True for a in items),
            "answer_observed": sum("hit" in a["probes"][0] for a in items),
            "hits": sum(a["probes"][0].get("hit", False) for a in items),
        }
        for style in sorted({a["style"] for a in checked})
        for items in [[a for a in checked if a["style"] == style]]
    }
