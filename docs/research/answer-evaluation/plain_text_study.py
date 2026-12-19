"""Find a reference passage from an unannotated Korean question using synthetic text only."""

import json
from pathlib import Path
from random import Random
import re
import sqlite3
from unicodedata import normalize


ROOT = Path(__file__).parent
# Similar topics with the same names are included to make document identity insufficient.
NEAR = [
    "라온 일반 상품의 교환은 수령 후 7일까지 가능하다.",
    "새봄 새벽 배송은 7만 원부터 무료다.",
    "도담관 토요일에는 오전 11시에 문을 연다.",
    "미루 수선 접수는 매일 오후 2시까지다.",
    "한울 과정의 등록금 납부 마감은 5월 10일이다.",
    "솔숲 센터는 매주 화요일에 설명회를 연다.",
    "가람관 일일권은 1만 원이다.",
    "새길 강당에 외부 음향 장치를 가져올 수 있습니다.",
    "푸름 정기권의 교환 기한은 구입 후 7일이다.",
    "바람몰은 모든 상품을 무료로 포장해 준다.",
    "산들 강의의 신청 기간은 4주다.",
    "은하관 식당의 개장 시각은 오전 11시입니다.",
]


def words(s):
    return re.findall(r"[a-z0-9가-힣]+", normalize("NFKC", s).casefold())


def pairs(s):
    body = "".join(words(s))
    return [body[i:i+2] for i in range(len(body)-1)]


def corpus(cases):
    rows = [(x["id"], x["reference"]) for x in cases]
    rows.extend(("similar", text) for text in NEAR)
    endings = [
        "일반 상품 반품은 수령 후 14일까지 가능하다.", "일반 배송의 무료 기준은 5만 원이다.",
        "평일은 오전 10시에 개장하고 오후 6시에 마감한다.", "매주 월요일에 쉰다.",
        "신청 마감일은 3월 2일이고 참가비는 1만 원이다.", "정기권의 환불 기한은 7일이다.",
        "외부 음식을 가져갈 수 있다.", "정기권은 8만 원이다.", "무료 반품은 안 된다.",
        "강의의 이용 기간은 1주일이다.", "제품 수선은 보통 2시간 걸린다.",
    ]
    rows.extend(("noise", f"기관 {i:05d} 안내. {endings[i % len(endings)]}") for i in range(10000 - len(rows)))
    Random(20261220).shuffle(rows)
    return rows


def retrieve(db, rows, questions, split):
    db.execute("CREATE VIRTUAL TABLE passages USING fts5(body)")
    db.executemany("INSERT INTO passages(rowid,body) VALUES(?,?)",
                   ((i, " ".join(split(body))) for i, (_, body) in enumerate(rows, 1)))
    results = []
    for question in questions:
        query = " OR ".join(f'"{word}"' for word in dict.fromkeys(split(question)))
        hits = db.execute("SELECT rowid FROM passages WHERE passages MATCH ? ORDER BY rank,rowid LIMIT 5",
                          (query,)).fetchall()
        results.append([rows[row - 1] for row, in hits])
    db.execute("DROP TABLE passages")
    return results


def measure(db, rows, cases, split):
    ranks = {}
    unanswerable = 0
    retrieved = retrieve(db, rows, [case["question"] for case in cases], split)
    for case, hits in zip(cases, retrieved, strict=True):
        if case["id"] == "unknown":
            # No passage gives this business's duration. Hits still require abstention.
            unanswerable = len(hits)
            continue
        ids = [source_id for source_id, _ in hits]
        ranks[case["id"]] = ids.index(case["id"]) + 1 if case["id"] in ids else None
    return dict(reference_ranks=ranks, present_at_1=sum(r == 1 for r in ranks.values()),
                present_at_5=sum(r is not None for r in ranks.values()), answerable=len(ranks),
                candidates_when_unanswerable=unanswerable)


if __name__ == "__main__":
    dataset = json.loads((ROOT / "claim_cases.json").read_text(encoding="utf8"))
    inventory = corpus(dataset)
    connection = sqlite3.connect(":memory:")
    try:
        print(json.dumps(dict(documents=len(inventory), sqlite=sqlite3.sqlite_version,
                              tokens=measure(connection, inventory, dataset, words),
                              bigrams=measure(connection, inventory, dataset, pairs)), indent=2))
    finally:
        connection.close()
