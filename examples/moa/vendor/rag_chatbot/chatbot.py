"""The end-to-end RAG pipeline tying ingestion, retrieval and generation together."""

from __future__ import annotations

from pathlib import Path

from .embeddings import BaseEmbedder, get_default_embedder
from .generator import BaseGenerator, get_default_generator
from .ingest import ingest_path
from .vectorstore import VectorStore


class RagChatbot:
    def __init__(
        self,
        embedder: BaseEmbedder | None = None,
        generator: BaseGenerator | None = None,
        chunk_size: int = 500,
        overlap: int = 50,
        top_k: int = 3,
    ):
        self.embedder = embedder or get_default_embedder()
        self.generator = generator or get_default_generator()
        self.chunk_size = chunk_size
        self.overlap = overlap
        self.top_k = top_k
        self.store = VectorStore()
        self._is_indexed = False

    def index(self, path: str | Path) -> int:
        """Ingest and index all documents under `path`. Returns chunk count."""
        chunks = ingest_path(path, self.chunk_size, self.overlap)
        if not chunks:
            raise ValueError(f"No .txt/.md documents found under {path}")

        vectors = self.embedder.fit_transform([c.text for c in chunks])
        self.store.add(chunks, vectors)
        self._is_indexed = True
        return len(chunks)

    def ask(self, query: str) -> str:
        if not self._is_indexed:
            raise RuntimeError("Call index() before ask()")

        query_vector = self.embedder.transform([query])[0]
        passages = self.store.search(query_vector, top_k=self.top_k)
        return self.generator.generate(query, passages)

    def retrieve(self, query: str, top_k: int | None = None):
        """Return the raw (chunk, score) matches without generating an answer."""
        if not self._is_indexed:
            raise RuntimeError("Call index() before retrieve()")
        query_vector = self.embedder.transform([query])[0]
        return self.store.search(query_vector, top_k=top_k or self.top_k)
