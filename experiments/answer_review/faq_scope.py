"""Why no more lexical matches does not mean all applicable clauses were checked.

All records and order conditions are synthetic. A trusted owner-side lookup
includes common terms and a narrow exception, regardless of wording.
"""

from datetime import date
import json
import sqlite3

from redrag.sdk.answer_review import Answer, Excerpt, FAQIndex, Run


def source_rows():
    # 2,500 products, two delivery regions and two customer tiers.
    for product in range(2500):
        for region in ("main", "island"):
            for tier in ("retail", "member"):
                scope = f"p{product}-{region}-{tier}"
                for year in (2025, 2026):
                    days = (14 if year == 2026 else 7) + (7 if tier == "member" else 0)
                    section = ("맞춤 제작품은 돌려보낼 수 없습니다." if region == "island"
                               else "각인된 제품은 돌려보낼 수 없습니다.")
                    yield scope, "d-"+scope, "v"+str(year), "basic", year, year+1, f"반품 기한은 {days}일입니다."
                    yield scope, "d-"+scope, "v"+str(year), "exception", year, year+1, section
    yield "all", "general", "v1", "start", 2025, 2027, "날짜는 수령일을 첫날로 계산합니다."


def scoped(db, run):
    # The opaque entity comes from the approved order record, not from the answer.
    if not run.entity or run.effective is None:
        raise ValueError("scope_missing")
    year = run.effective.year
    hits = db.execute("""
        SELECT doc,version,part,body FROM terms
        WHERE scope IN ('all',?) AND first_year<=? AND ?<end_year ORDER BY doc,part
    """, (run.entity, year, year))
    return tuple(Excerpt((doc, v, part), run.entity, body) for doc, v, part, body in hits)


def run():
    source = sqlite3.connect(":memory:")
    try:
        source.executescript("""
            CREATE TABLE terms(scope,doc,version,part,first_year,end_year,body, PRIMARY KEY(doc,version,part));
            CREATE INDEX scope_date ON terms(scope,first_year,end_year);
        """)
        source.executemany("INSERT INTO terms VALUES (?,?,?,?,?,?,?)", source_rows())
        count = source.execute("SELECT COUNT(DISTINCT doc),COUNT(*) FROM terms").fetchone()
        checks = keyword_exceptions = scoped_exceptions = 0
        for i in range(0, 2500, 50):
            for region in ("main", "island"):
                for tier in ("retail", "member"):
                    for year in (2025, 2026):
                        entity = f"p{i}-{region}-{tier}"
                        req = Run("demo", "faq", 1, "r"+str(checks), "a", "v1", entity, date(year, 6, 1))
                        turn = Answer(req, "반품 기한은?", "모든 상품은 14일 안에 반품할 수 있습니다.")
                        rows = scoped(source, req)
                        with FAQIndex(run=req, expected_count=3, passages=rows) as index:
                            lex = index.search(turn)
                            full = index.entire_snapshot(turn)
                        expected = {("general", "v1", "start"), ("d-"+entity, "v"+str(year), "basic"),
                                    ("d-"+entity, "v"+str(year), "exception")}
                        if {x.ref for x in full.passages} != expected or full.selection != "all_supplied":
                            raise ValueError("wrong_applicable_set")
                        if lex.more or lex.selection != "search_subset":
                            raise ValueError("wrong_search_scope")
                        keyword_exceptions += int(any(p.ref[2] == "exception" for p in lex.passages))
                        scoped_exceptions += int(any(p.ref[2] == "exception" for p in full.passages))
                        checks += 1
        return dict(documents=count[0], passages=count[1], order_scopes=checks,
                    lexical_exception_present=keyword_exceptions, scoped_exception_present=scoped_exceptions)
    finally:
        source.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
