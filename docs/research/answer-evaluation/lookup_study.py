"""Synthetic candidate selection only. No model, network, customer files or product integration."""

from math import ceil
from random import Random
from time import perf_counter
import json
import sqlite3


N = 10_000
FIELDS = {"반품기한": "returns", "반송기간": "returns", "보증기간": "warranty", "배송비용": "delivery"}


def labels(i):
    return f"P{i:05d}", f"별하{i:05d}", chr(0xAC00 + i // 100) + chr(0xAC00 + i % 100), f"공통{i // 2:05d}"


def days(i, version):
    return 10 + (i * 7 + version) % 20


def entries(i, version):
    code, name, short, shared = labels(i)
    for kind, value in [("반품기한", f"{days(i, version)}일"), ("보증기간", "24개월"), ("배송비용", "3000원")]:
        yield (i, version, FIELDS[kind], int(version == 2),
               f"{code} {name} {short} {shared} 상품의 {kind} 기준은 {value}입니다.")


def index(db):
    db.executescript("""
        CREATE TABLE names(name TEXT, product INTEGER, PRIMARY KEY (name, product));
        CREATE TABLE chunks(product INTEGER, version INTEGER, field TEXT, current INTEGER, body TEXT,
                            UNIQUE(product, version, field));
        CREATE UNIQUE INDEX one_current ON chunks(product, field) WHERE current = 1;
        CREATE VIRTUAL TABLE terms USING fts5(body, content=chunks, tokenize='trigram');
    """)
    with db:
        db.executemany("INSERT INTO names VALUES(?,?)", ((name, i) for i in range(N) for name in labels(i)))
        db.executemany("INSERT INTO chunks VALUES(?,?,?,?,?)",
                       (row for i in range(N) for v in (1, 2) for row in entries(i, v)))
        db.execute("INSERT INTO terms(terms) VALUES('rebuild')")


def samples():
    for i in Random(20261220).sample(range(N), 100):
        code, name, short, shared = labels(i)
        current = f"{days(i, 2)}일"
        old = f"{days(i, 1)}일"
        # These are already extracted terms. Entity and attribute extraction are NOT measured.
        for group, key, field, value, expected in [
            ("code", code, "반품기한", current, i), ("title", name, "반품기한", current, i),
            ("old_value", code, "반품기한", old, i), ("short", short, "반품기한", current, i),
            ("synonym", name, "반송기간", current, i), ("ambiguous", shared, "반품기한", current, None),
            ("no_key", "", "반품기한", current, None),
        ]:
            yield group, key, field, value, expected


def lookup(db, method, key, field, value):
    if not key:
        return []
    if method == "metadata":
        identities = db.execute("SELECT product FROM names WHERE name=? LIMIT 2", (key,)).fetchall()
        if len(identities) != 1:
            return []
        return db.execute("SELECT product,version,field FROM chunks WHERE product=? AND field=? AND current=1",
                          (identities[0][0], FIELDS[field])).fetchall()
    words = [key, field, value] if method == "with_answer" else [key, field]
    expression = " AND ".join('"' + x + '"' for x in words)
    return db.execute("""SELECT product,version,field FROM terms JOIN chunks ON terms.rowid=chunks.rowid
                        WHERE terms MATCH ? AND current=1 ORDER BY chunks.rowid LIMIT 3""",
                      (expression,)).fetchall()


def compare(db, method):
    counters, times = {}, []
    for group, key, field, value, expected in samples():
        start = perf_counter()
        selected = lookup(db, method, key, field, value)
        times.append((perf_counter() - start) * 1000)
        status = ("withheld" if not selected else "returned") if expected is None else (
            "found" if (expected, 2, "returns") in selected else "missed")
        totals = counters.setdefault(group, {})
        totals[status] = totals.get(status, 0) + 1
    return dict(counts=counters, p95_ms=round(sorted(times)[ceil(.95 * len(times)) - 1], 4))


def update(db):
    # Change the current version of 100 products in one transaction, retaining the prior version.
    with db:
        for i in range(100):
            db.execute("UPDATE chunks SET current=0 WHERE product=? AND current=1", (i,))
            for product, version, field, _, body in entries(i, 3):
                row = db.execute("INSERT INTO chunks VALUES(?,?,?,1,?)",
                                 (product, version, field, body)).lastrowid
                db.execute("INSERT INTO terms(rowid,body) VALUES(?,?)", (row, body))
    for i in range(100):
        for method in ("metadata", "question", "with_answer"):
            selected = lookup(db, method, labels(i)[0], "반품기한", f"{days(i, 3)}일")
            if selected != [(i, 3, "returns")]:
                raise ValueError("Unexpected active version")
    if db.execute("SELECT count(*) FROM chunks WHERE current=1").fetchone()[0] != 3 * N:
        raise ValueError("Incomplete snapshot")


def main():
    db = sqlite3.connect(":memory:")
    try:
        start = perf_counter()
        index(db)
        output = dict(sqlite=sqlite3.sqlite_version, documents=N, chunks=6 * N,
                      build_seconds=round(perf_counter() - start, 3))
        for method in ("with_answer", "question", "metadata"):
            output[method] = compare(db, method)
        update(db)
        output["updated_products_verified"] = 100
        print(json.dumps(output, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
