"""Two public, synthetic library collections. Run the upstream chat and search code."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from types import ModuleType

import httpx

from redrag.sdk import Catalog, LocalError, Project
from redrag.sdk.inventory import minimal_inventory, label
from redrag.sdk.openai_assist import MODEL, openai_labels, openai_paraphrases
from redrag.sdk.questions import drafts
from upstream import HOME, RELEASES, verify


HERE = Path(__file__).resolve().parent
GUIDES = {item["key"]: item for item in json.loads((HERE / "guides.json").read_text(encoding="utf-8"))}
EDITION = "2026"
PAST = "2025"
# Calibrated only on the short notices and ordinary questions in this example.
# A few overlapping Korean question endings do not make a useful FAQ match.
MIN_SCORE = .22
CURRENT = ContextVar("request")
URL = "https://api.openai.com/v1/chat/completions"
PREFIX = (
    "공개된 가상 대학 도서관 안내를 읽고 질문에 한국어로 답하세요. "
    "아래 근거에서 확인되는 정보만 두 문장 이내로 안내하세요. "
    "질문에 대한 정보가 없으면 그 사실을 알려 주세요. 문서에 없는 사실을 덧붙이지 마세요.\n\n"
)


def standard_question(value):
    question = label(value, 160)
    if not question or not re.search("[가-힣a-zA-Z]", question):
        raise LocalError("invalid_question")
    return question


def suggest(topic, key, *, summary=False, edition=EDITION):
    item = GUIDES[topic]
    data = minimal_inventory("d" * 64, [(topic, edition)])
    row = data["documents"][0]
    row["title"] = item["title"]
    if summary:
        result = openai_labels(data, document=(topic, edition), excerpt=item["editions"][edition], api_key=key)
        return result["documents"][0]["description"]
    row["description"] = item["description"]
    seed = drafts(data)[0]
    return [item.text for item in openai_paraphrases(seed, api_key=key) if len(item.text) <= 160]


def complete(messages, key, trace):
    """This is the only model transport for both adapters. No automatic retries."""
    try:
        with httpx.Client(timeout=httpx.Timeout(25, connect=5), trust_env=False, follow_redirects=False) as client:
            response = client.post(URL, headers={"Authorization": "Bearer " + key},
                                   json={"model": MODEL, "store": False, "stream": False,
                                         "max_completion_tokens": 300, "messages": messages})
        if response.status_code in (401, 403):
            raise LocalError("openai_access_denied")
        if response.status_code == 429:
            raise LocalError("openai_limit")
        if response.status_code != 200 or len(response.content) > 65_536:
            raise LocalError("openai_unavailable")
        parsed = response.json()
        choices = parsed["choices"]
        if len(choices) != 1 or choices[0]["finish_reason"] != "stop" or parsed.get("error"):
            raise LocalError("invalid_openai_response")
        message = choices[0]["message"]
        text = message["content"]
        if (message["role"] != "assistant" or message.get("refusal") or type(text) is not str
                or not text.strip() or len(text) > 1400 or key in text):
            raise LocalError("invalid_openai_response")
        trace.response(response)
        return text.strip()
    except LocalError:
        raise
    except (httpx.HTTPError, OSError):
        raise LocalError("openai_unavailable") from None
    except (IndexError, KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise LocalError("invalid_openai_response") from None


@dataclass(repr=False)
class Turn:
    engine: object
    question: str
    trace: object
    provider: object
    doc: dict | None = None
    score: float = 0

    def hit(self, original, score):
        # Identity comes from the upstream index, never from a matching answer or text hash.
        registered, doc = self.engine.by_object[id(original)]
        if registered is not original:
            raise LocalError("unknown_document")
        self.doc = doc
        self.score = round(float(score), 4)
        self.trace.candidates([doc])
        self.trace.context([doc])

    def answer(self, context, messages=None):
        if messages is None:
            messages = [{"role": "system", "content": context}, {"role": "user", "content": self.question}]
        if messages != [{"role": "system", "content": context}, {"role": "user", "content": self.question}]:
            raise LocalError("unexpected_format")
        return self.provider(messages, self.trace)


class DesktopBot:
    def __init__(self, family, year):
        self.family = family
        self.year = year
        self.by_object = {}
        self.project = Project("campus-" + family)

    def bind(self, original, topic, text):
        self.by_object[id(original)] = (original, dict(doc_id=topic, version=self.year, text=text))

    def finish(self):
        if sorted(x["doc_id"] for _, x in self.by_object.values()) != sorted(GUIDES):
            raise LocalError("catalog_changed")
        self.catalog = Catalog([doc for _, doc in self.by_object.values()])

    def ask(self, question, provider=None):
        start = monotonic()
        mode = "api" if provider else "extract"
        # Both example collections are public. No account or permission proof is claimed.
        with self.project.trace(account="public-demo", tenant=None, question=question, catalog=self.catalog,
                                app_version=RELEASES[self.family]["revision"][:12]) as trace:
            turn = Turn(self, question, trace, provider)
            attached = CURRENT.set(turn)
            try:
                text = self.run(question, provider)
                trace.answer(text)
            finally:
                CURRENT.reset(attached)
        report = trace.result
        doc = turn.doc
        found = doc is not None
        seen = report["observed"]
        source = None
        used = False
        if found:
            topic = doc["doc_id"]
            source = dict(topic=topic, title=GUIDES[topic]["title"], year=doc["version"],
                          text=doc["text"], score=turn.score)
            used = (report["complete"] and ("model_use", topic, doc["version"]) in map(tuple, seen)
                    and ("context_read", topic, doc["version"]) in map(tuple, seen))
        return dict(family=self.family, year=self.year, mode=mode, answer=text, source=source,
                    seconds=round(monotonic() - start, 2), model_input=bool(provider and used),
                    record={k: report[k] for k in ("id", "status", "observed", "coverage", "complete")})


class Handbook(DesktopBot):
    """RagChatbot.index / ask, with a Korean-friendly character TF-IDF configuration."""

    def __init__(self, year):
        super().__init__("manual", year)
        from rag_chatbot import RagChatbot
        from rag_chatbot.embeddings import TfidfEmbedder
        embedder = TfidfEmbedder()
        embedder._vectorizer.set_params(analyzer="char_wb", ngram_range=(2, 4), stop_words=None,
                                        token_pattern=None)
        self.bot = RagChatbot(embedder=embedder, generator=self, top_k=1)
        with TemporaryDirectory() as tmp:
            for topic, guide in GUIDES.items():
                (Path(tmp) / (topic + ".md")).write_text(guide["title"] + " · " + guide["editions"][year],
                                                        encoding="utf-8")
            self.bot.index(tmp)
        for chunk in self.bot.store._chunks:
            self.bind(chunk, Path(chunk.source).stem, chunk.text)
        self.finish()

    def generate(self, query, passages):
        turn = CURRENT.get()
        if not passages or passages[0][1] < MIN_SCORE:
            return "이 질문과 관련된 안내를 찾지 못했습니다."
        chunk, score = passages[0]
        turn.hit(chunk, score)
        if not turn.provider:
            # Each handbook page is a short public notice. Show the complete body in source
            # order, even when an answer spans sentences with very different word overlap.
            _, delimiter, body = chunk.text.partition(" · ")
            return body if delimiter else chunk.text
        return turn.answer(turn.trace.render([turn.doc], prefix=PREFIX))

    def run(self, question, provider):
        return self.bot.ask(question)


class FaqReader:
    def complete(self, messages):
        turn = CURRENT.get()
        if not turn.doc:
            return "이 질문과 관련된 안내를 찾지 못했습니다."
        system = sys.modules["campus_faq.chat"].SYSTEM_PROMPT + "\n\nContext:\n"
        return turn.answer(turn.trace.render([turn.doc], prefix=system), messages)


def load_modules():
    verify()
    # Import just the pinned package directories. The upstream web servers and
    # credential discovery routines are not started.
    manual = str(HOME / "manual")
    if manual not in sys.path:
        sys.path.insert(0, manual)
    if "campus_faq" not in sys.modules:
        mod = ModuleType("campus_faq")
        mod.__path__ = [str(HOME / "faq/app")]
        sys.modules["campus_faq"] = mod
    kb = import_module("campus_faq.knowledge")
    chat = import_module("campus_faq.chat")
    # Extend the original English/Persian tokenizer, preserving its TF-IDF formulas.
    original = kb.tokenize

    def korean_tokens(value):
        parts = original(value)
        for word in re.findall("[가-힣]+", value):
            parts.extend(word[i:i + 2] for i in range(len(word) - 1))
        return parts

    if not hasattr(kb, "_with_hangul"):
        kb.tokenize = korean_tokens
        kb._with_hangul = True
    return kb, chat


def load_upstream():
    kb, chat = load_modules()

    class FaqIndex(kb.KnowledgeBase):
        def search(self, query, top_k=1, min_score=MIN_SCORE):
            results = super().search(query, top_k=top_k, min_score=min_score)
            if results:
                CURRENT.get().hit(results[0].entry, results[0].score)
            return results

    class Faq(DesktopBot):
        def __init__(self, year):
            super().__init__("faq", year)
            entries = []
            for topic, guide in GUIDES.items():
                entry = kb.Entry(guide["question"], guide["editions"][year])
                self.bind(entry, topic, f"Q: {entry.question}\nA: {entry.answer}")
                entries.append(entry)
            self.kb = FaqIndex(entries)
            self.finish()

        def run(self, question, provider):
            session = chat.ChatService(self.kb, model=FaqReader() if provider else None, history_size=0)
            answer = session.ask("current-turn", question)
            return answer.answer if answer.sources else "이 질문과 관련된 안내를 찾지 못했습니다."

    return {("manual", year): Handbook(year) for year in (PAST, EDITION)} | {("faq", EDITION): Faq(EDITION)}


def compare(engines, question, year, provider=None):
    question = standard_question(question)
    if year not in (PAST, EDITION):
        raise LocalError("invalid_edition")

    def run(bot):
        try:
            return bot.ask(question, provider)
        except LocalError as error:
            code = str(error)
            if code not in {"openai_limit", "openai_access_denied", "invalid_openai_response",
                            "openai_unavailable", "call_limit"}:
                code = "not_recorded"
        except Exception:
            code = "not_recorded"
        return dict(error=code, family=bot.family, year=bot.year)

    pair = [engines["manual", year], engines["faq", EDITION]]
    with ThreadPoolExecutor(max_workers=2) as workers:
        return list(workers.map(run, pair))
