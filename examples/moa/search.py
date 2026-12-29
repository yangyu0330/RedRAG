"""Korean BM25 and BGE-M3 search on the original RagChatbot / VectorStore path."""

from __future__ import annotations

import re
import sqlite3
import threading
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from library import can_use
from vendor.rag_chatbot import RagChatbot
from vendor.rag_chatbot.vectorstore import VectorStore

CANDIDATES = 14
LIMIT = 3
SEARCH_REV = "bge-m3-cls-fts5-1"
STOP = {
    "알려",
    "려줘",
    "알수",
    "지요",
    "까요",
    "에요",
    "어요",
    "돼요",
    "어도",
    "세요",
    "으면",
    "하면",
    "어디",
    "언제",
    "얼마",
    "되나",
    "인가",
    "이나",
    "은요",
    "는요",
    "는지",
    "까지",
    "하나",
    "와요",
    "저도",
    "그럼",
    "건데",
    "한가",
    "있나",
    "있어",
    "해요",
    "있지",
    "주세",
    "해줘",
    "해야",
    "인지",
    "인데",
    "되지",
    "회사",
    "지원",
    "가능",
    "하는",
    "싶은",
    "거야",
    "은데",
    "되나요",
}
FOLLOW = re.compile(
    r"^(?:그럼|그러면|그렇다면|그건|그거|그때|그중|이때|그리고|혹시|만약|여기서|그걸|또 |그 외|위의|방금)"
    r"|(?:[은는도가]요|[은는]데요|[은는]데|[은는]요\?)$"
)
GENERIC = re.compile(
    r"증빙|영수증|예외|필요한 서류|신청은|사용은|취소|기한|서류|언제까지|방법은|절차는|비용은|한도는|"
    r"어떻게 신청|정산은|얼마까지|문의는|며칠|다시|자세히|요약|조건은|신청 방법|누구한테|제출|어디서 받아"
)


@dataclass
class Turn:
    actor: str
    question: str
    audit: object
    emit: object
    scope: str | None = None
    prior: tuple[str, ...] = ()
    last: str = ""
    used: tuple = ()
    hits: tuple = ()
    pending_history: bool = False


TURN = ContextVar("turn")


def grams(value):
    words = re.findall(r"[가-힣]+|[a-z0-9]+", unicodedata.normalize("NFKC", value).lower())
    for word in words:
        if word.isascii():
            if len(word) > 1:
                yield word
        else:
            for size in (2, 3):
                for start in range(len(word) - size + 1):
                    part = word[start : start + size]
                    if part not in STOP:
                        yield part


def query_text(turn):
    if turn.pending_history:
        return f"이전 질문: {turn.last[:160]}\n후속 질문: {turn.question}"
    return turn.question


class Hybrid:
    def __init__(self, library):
        self.library = library
        self.vectors = VectorStore()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.lock = threading.Lock()
        self.conn.execute("CREATE VIRTUAL TABLE lex USING fts5(ref UNINDEXED, heading, topic, body, tags)")
        self.names = {}

    def add(self, chunks, vectors):
        self.vectors.add(chunks, vectors)
        for chunk in chunks:
            ref = Path(chunk.source).stem
            part = self.library.fragments[ref]
            if chunk.id != chunk.source + "::0" or chunk.text != part["text"] or ref in self.names:
                raise ValueError("문서 출처나 분할 위치가 일치하지 않습니다.")
            self.names[ref] = chunk
            doc = self.library.articles[part["doc_id"], part["version"]]
            fields = (part["heading"], doc["title"], part["body"], doc["tags"])
            self.conn.execute(
                "INSERT INTO lex VALUES (?,?,?,?,?)",
                (ref, *(" ".join(grams(value)) for value in fields)),
            )
        self.conn.commit()

    def keywords(self, q):
        terms = list(dict.fromkeys(grams(q)))[:96]
        if not terms:
            return {}
        match = " OR ".join(f'"{term}"' for term in terms)
        with self.lock:
            rows = self.conn.execute(
                "SELECT ref, -bm25(lex,0,4,2,1,1.2) FROM lex WHERE lex MATCH ? ORDER BY 2 DESC,ref",
                (match,),
            ).fetchall()
        return dict(rows)

    def search(self, query_vector, top_k):
        turn = TURN.get()
        hits = self.vectors.search(query_vector, top_k=len(self.names))
        semantic = {Path(chunk.source).stem: sim for chunk, sim in hits}
        lexical = self.keywords(turn.question)
        max_bm = max(lexical.values(), default=1.0)
        terms = set(grams(turn.question))
        parts = self.library.fragments
        scope = turn.scope
        # A conversational reference is a ranking signal, never a capability or an answer.
        leaders = list(semantic)[:3] + list(lexical)[:2]
        new_topic = any(
            parts[r]["doc_id"] not in turn.prior
            and semantic[r] > 0.60
            and len(terms & set(grams(self.library.current[parts[r]["doc_id"]]["title"]))) >= 2
            for r in leaders
        )
        if turn.prior and not scope and not new_topic:
            q = turn.question.strip(" .!?\n")
            turn.pending_history = bool(FOLLOW.search(q) or GENERIC.search(q) or len(q) <= 7)
        ranked = {}
        for ref, sim in semantic.items():
            part = parts[ref]
            name = part["doc_id"]
            if scope and scope != name:
                continue
            contextual = name in turn.prior and turn.pending_history
            hint = 0.18 if contextual else 0
            # BM25 is normalized within this query. Do not treat this score as confidence.
            ranked[ref] = sim + 0.125 * lexical.get(ref, 0) / max_bm + hint

        refs = sorted(ranked, key=lambda r: (-ranked[r], r))[:CANDIDATES]
        candidates = [parts[r] for r in refs]
        turn.audit.candidates(candidates)
        visible = []
        for ref in refs:
            part = parts[ref]
            name = part["doc_id"]
            doc = self.library.articles[name, part["version"]]
            if not can_use(turn.actor, doc):
                continue
            contextual = turn.pending_history and name in turn.prior
            if (
                scope
                or contextual
                or semantic[ref] >= 0.58
                or (semantic[ref] >= 0.50 and terms & set(grams(doc["title"] + " " + doc["tags"])))
            ):
                visible.append(ref)

        compare = bool(re.search(r"비교|차이|두 곳", turn.question))
        chosen = []
        if visible:
            best = visible[0]
            if compare:
                # Reserve space for a different document when comparing e.g. two destinations.
                other = next(
                    (
                        r
                        for r in visible
                        if parts[r]["doc_id"] != parts[best]["doc_id"]
                        and ranked[r] >= ranked[best] - 0.22
                        and r in lexical
                    ),
                    None,
                )
                if other:
                    visible.remove(other)
                    visible.insert(1, other)
            for ref in visible:
                same = parts[ref]["doc_id"] == parts[best]["doc_id"]
                margin = 0.16 if same else (0.22 if compare and ref in lexical else 0.08)
                if len(chosen) < top_k and (ranked[ref] >= ranked[best] - margin or scope):
                    chosen.append(ref)
        turn.hits = tuple((r, semantic[r], ranked[r]) for r in refs)
        turn.used = tuple(parts[r] for r in chosen)
        turn.audit.context(turn.used)
        return [(self.names[r], ranked[r]) for r in chosen]

    def close(self):
        self.conn.close()


def build(library, embedder, generator):
    bot = RagChatbot(embedder=embedder, generator=generator, chunk_size=512, overlap=0, top_k=LIMIT)
    bot.store = Hybrid(library)
    # Each editorial section is a source. The original index() reads and embeds the actual text.
    with TemporaryDirectory() as folder:
        for ref, part in library.fragments.items():
            (Path(folder) / (ref + ".md")).write_text(part["text"], encoding="utf-8")
        if bot.index(folder) != len(library.fragments):
            raise ValueError("분할한 문서 개수가 일치하지 않습니다.")
    return bot
