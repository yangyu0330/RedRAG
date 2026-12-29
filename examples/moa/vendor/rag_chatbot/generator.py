"""Answer-generation backends.

`ExtractiveGenerator` composes an answer directly from the retrieved
passages and needs no API key or network access. If `OPENAI_API_KEY` or
`ANTHROPIC_API_KEY` is set in the environment, `get_default_generator()`
will prefer an LLM-backed generator instead for more fluent answers.
"""

from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod

from .ingest import Chunk


class BaseGenerator(ABC):
    @abstractmethod
    def generate(self, query: str, passages: list[tuple[Chunk, float]]) -> str:
        """Produce a final answer string from the query + retrieved passages."""


def _split_sentences(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return [s.strip() for s in sentences if s.strip()]


class ExtractiveGenerator(BaseGenerator):
    """Builds an answer out of the sentences most relevant to the query.

    This is a simple, fully-offline stand-in for an LLM "reader" stage:
    it scores each sentence in the retrieved passages by word overlap
    with the query and stitches the top-scoring sentences together.
    """

    def __init__(self, max_sentences: int = 3):
        self.max_sentences = max_sentences

    def generate(self, query: str, passages: list[tuple[Chunk, float]]) -> str:
        if not passages:
            return "I couldn't find anything relevant to answer that."

        query_words = {w.lower() for w in re.findall(r"\w+", query)}
        scored: list[tuple[float, str]] = []
        for chunk, sim in passages:
            for sentence in _split_sentences(chunk.text):
                words = {w.lower() for w in re.findall(r"\w+", sentence)}
                if not words:
                    continue
                overlap = len(query_words & words) / len(words) ** 0.5
                # Weight by the passage's retrieval similarity so sentences
                # from a weakly-matched passage don't outrank ones from the
                # best-matched passage.
                scored.append((overlap * (0.5 + sim), sentence))

        scored = [pair for pair in scored if pair[0] > 0]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        top_sentences = [s for _score, s in scored[: self.max_sentences]]

        if not top_sentences:
            # Fall back to the single best-matching passage verbatim.
            top_sentences = [passages[0][0].text[:400]]

        sources = ", ".join(sorted({c.source for c, _ in passages}))
        answer = " ".join(top_sentences)
        return f"{answer}\n\n(Sources: {sources})"


class OpenAIGenerator(BaseGenerator):  # pragma: no cover - requires network + API key
    def __init__(self, model: str = "gpt-4o-mini"):
        from openai import OpenAI

        self._client = OpenAI()
        self._model = model

    def generate(self, query: str, passages: list[tuple[Chunk, float]]) -> str:
        context = "\n\n".join(f"[{c.source}] {c.text}" for c, _ in passages)
        prompt = (
            "Answer the question using only the provided context. "
            "If the answer isn't in the context, say so.\n\n"
            f"Context:\n{context}\n\nQuestion: {query}"
        )
        response = self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.choices[0].message.content or ""


class AnthropicGenerator(BaseGenerator):  # pragma: no cover - requires network + API key
    def __init__(self, model: str = "claude-3-5-haiku-latest"):
        import anthropic

        self._client = anthropic.Anthropic()
        self._model = model

    def generate(self, query: str, passages: list[tuple[Chunk, float]]) -> str:
        context = "\n\n".join(f"[{c.source}] {c.text}" for c, _ in passages)
        prompt = (
            "Answer the question using only the provided context. "
            "If the answer isn't in the context, say so.\n\n"
            f"Context:\n{context}\n\nQuestion: {query}"
        )
        message = self._client.messages.create(
            model=self._model,
            max_tokens=512,
            messages=[{"role": "user", "content": prompt}],
        )
        return "".join(block.text for block in message.content if hasattr(block, "text"))


def get_default_generator() -> BaseGenerator:
    """Prefer an LLM generator if an API key is configured, else extractive."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return AnthropicGenerator()
        except ImportError:
            pass
    if os.environ.get("OPENAI_API_KEY"):
        try:
            return OpenAIGenerator()
        except ImportError:
            pass
    return ExtractiveGenerator()
