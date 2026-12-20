"""Installed-wheel check on a synthetic business export, no application traffic."""

from datetime import date
from importlib.metadata import version
import json
from math import ceil
from pathlib import Path
import platform
import sqlite3
import sys
from time import perf_counter

import redrag.sdk.answer_review as sdk
from redrag.sdk.ledger import LocalError


TOTAL = 10000
PAGE = 200
DATES = tuple(date(y, 1, 1) for y in (2024, 2025, 2026))
FIELDS = (sdk.Field("fee", "배송비", "KRW"), sdk.Field("days", "반품 기한", "calendar_days"),
          sdk.Field("count", "최대 주문량", "items"))
INITIAL = sdk.Manifest(1, None, TOTAL // PAGE, TOTAL, TOTAL, 2*TOTAL, 6*TOTAL)
UPDATED = sdk.Manifest(2, 1, 2, 160, TOTAL, 2*TOTAL+100, 6*TOTAL+300)
FRESH = sdk.Manifest(2, None, TOTAL // PAGE, TOTAL, TOTAL, 2*TOTAL+100, 6*TOTAL+300)


def require(condition):
    if not condition:
        raise RuntimeError("unexpected_scale_result")


def document(i, *, updated):
    parts = []
    count = 3 if updated and i < 100 else 2
    for v in range(count):
        amounts = (1000 + i + v*100, 14+v, 1+i % 20)
        for f, amount in zip(FIELDS, amounts, strict=True):
            parts.append(sdk.Part("v" + str(v+1), f.name, "p" + str(i), f.name, amount,
                                  DATES[v], DATES[v+1] if v+1 < count else None))
    return sdk.Document("d" + str(i), "regional" if updated and 120 <= i < 140 else "base", tuple(parts))


def full(updated):
    items = [i for i in range(TOTAL+20) if not 100 <= i < 120] if updated else range(TOTAL)
    for start in range(0, TOTAL, PAGE):
        yield sdk.Page(start // PAGE + 1, tuple(document(i, updated=updated) for i in items[start:start+PAGE]))


def delta(*, interrupt):
    yield sdk.Page(1, tuple(document(i, updated=True) for i in range(100)),
                   tuple("d" + str(i) for i in range(100, 120)))
    if interrupt:
        raise RuntimeError("interruption")
    yield sdk.Page(2, tuple(document(i, updated=True) for i in (*range(120, 140), *range(TOTAL, TOTAL+20))))


def new_book():
    return sdk.ReferenceBook(project="shop", collection="sales", groups=("base", "regional"))


def check_delta(book, fresh):
    # Compare all relevant field, date, version, group and parent combinations.
    checks = 0
    for i in range(TOTAL+20):
        for d, day in enumerate(DATES):
            for f in FIELDS:
                query = dict(revision=2, entity="p"+str(i), effective=day, field=f.name)
                a = book.lookup(**query)
                require(a == fresh.lookup(**query))
                if 100 <= i < 120:
                    require(a.state == "missing")
                else:
                    v = min(d + 1, 3 if i < 100 else 2)
                    require(a.refs == (("d"+str(i), "v"+str(v), f.name),))
                    require(a.groups == (("regional" if 120 <= i < 140 else "base"),))
                    require(a.value == {"fee": 900+i+100*v, "days": 13+v, "count": 1+i % 20}[f.name])
                checks += 1
    return checks


def review_batch(book):
    reviewer = sdk.Reviewer(book, FIELDS)
    times = []
    failures = 0
    for i in range(1000, 2000):
        price = 1100+i
        run = sdk.Run("shop", "sales", 2, "q"+str(i), "first", "a", "p"+str(i), DATES[2])
        fee = sdk.Excerpt(("d"+str(i), "v2", "fee"), run.entity, f"배송비: {price}원")
        days = sdk.Excerpt(("d"+str(i), "v2", "days"), run.entity, "반품 기한: 15일")
        raw = f"배송비는 {price}원입니다. 반품 기한은 15일입니다."
        final = raw if i % 2 else f"배송비는 {price+1}원입니다. 반품 기한은 15일입니다."
        answer = sdk.Answer(run, "배송비와 반품 기한은?", final,
                            sdk.Stages(run, (fee, days), (fee.ref, days.ref), raw, False))
        start = perf_counter()
        report = reviewer.review(answer)
        times.append(1000*(perf_counter()-start))
        require(report.execution == "compared" and len(report.findings) == 2)
        require(report.findings[1].business == "supported")
        require(report.findings[0].inspect == (() if i % 2 else ("postprocessing",)))
        failures += report.counts()["business_conflicts"]
    require(failures == 500)
    times.sort()
    return dict(templates=len(times), injected=500, observed=failures, p50_ms=round(times[499], 4),
                p95_ms=round(times[ceil(len(times)*.95)-1], 4))


def column_rules(book):
    return sdk.DisclosureReview(book, FIELDS, subject="buyer", conditions="approved",
                                rules=(sdk.DisclosureRule("base", "count", "shareable"),
                                       sdk.DisclosureRule("regional", "count", "restricted")))


def stock_answer(i, revision):
    run = sdk.Run("shop", "sales", revision, "r"+str(i), "a", "build", "p"+str(i), DATES[2],
                  subject="buyer", conditions="approved")
    return sdk.Answer(run, "최대 주문량은?", f"최대 주문량은 {1+i % 20}개입니다.")


def disclosure_batch(book, previous):
    # The same quantity repeats across many different products and both groups.
    require(previous.review(stock_answer(120, 2)).state == "stale")
    current = column_rules(book)
    held = flagged = 0
    for i in range(TOTAL+20):
        record = current.review(stock_answer(i, 2))
        if 100 <= i < 120:
            require(record.state == "partial" and record.items[0].coverage == "missing")
            held += 1
            continue
        item, = record.items
        require(record.state == "compared")
        expected = (("d"+str(i), "v3" if i < 100 else "v2", "count"),)
        if 120 <= i < 140:
            require(item.restricted == expected and not item.shareable)
            flagged += 1
        else:
            require(item.shareable == expected and not item.restricted)
    current.revoke()
    require(current.review(stock_answer(120, 2)).state == "revoked")
    return dict(rules=2, registered_values=0, current=TOTAL, restricted_matches=flagged,
                deleted_held=held, prior_revision_blocked=True, revoked_blocked=True)


def run():
    with new_book() as book, new_book() as fresh:
        start = perf_counter()
        book.sync(INITIAL, full(False))
        loaded = perf_counter()-start
        approved = column_rules(book)
        require(approved.review(stock_answer(120, 1)).items[0].shareable)
        try:
            book.sync(UPDATED, delta(interrupt=True))
        except LocalError:
            require(not book.available and book.revision == 1)
        else:
            raise RuntimeError("failed_import_visible")
        start = perf_counter()
        book.sync(UPDATED, delta(interrupt=False))
        changed = perf_counter()-start
        require(book.lookup(revision=1, entity="p0", effective=DATES[2], field="fee").state == "stale")
        fresh.sync(FRESH, full(True))
        checks = check_delta(book, fresh)
        return dict(python=platform.python_version(), sqlite=sqlite3.sqlite_version, sdk=version("redrag"),
                    installed=Path(sdk.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()),
                    initial=dict(documents=INITIAL.documents, versions=INITIAL.versions, chunks=INITIAL.chunks,
                                 pages=INITIAL.pages, seconds=round(loaded, 4)),
                    updated=dict(documents=UPDATED.documents, versions=UPDATED.versions, chunks=UPDATED.chunks,
                                 pages=UPDATED.pages, seconds=round(changed, 4), new_version=100, removed=20,
                                 added=20, regrouped=20, interruption_blocked=True, equality_checks=checks),
                    structured_review=review_batch(book), disclosure_review=disclosure_batch(book, approved))


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
