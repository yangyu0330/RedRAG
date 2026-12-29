"""A minimal in-memory vector store with cosine-similarity search.

Uses plain numpy so the project has no mandatory dependency on FAISS.
FAISS (or another ANN index) is a drop-in swap for larger corpora.
"""

from __future__ import annotations

import numpy as np

from .ingest import Chunk


class VectorStore:
    def __init__(self) -> None:
        self._chunks: list[Chunk] = []
        self._vectors: np.ndarray | None = None

    def add(self, chunks: list[Chunk], vectors: np.ndarray) -> None:
        if len(chunks) != vectors.shape[0]:
            raise ValueError("chunks and vectors must have the same length")
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        normalized = vectors / norms

        self._chunks.extend(chunks)
        self._vectors = (
            normalized
            if self._vectors is None
            else np.vstack([self._vectors, normalized])
        )

    def __len__(self) -> int:
        return len(self._chunks)

    def search(self, query_vector: np.ndarray, top_k: int = 3) -> list[tuple[Chunk, float]]:
        if self._vectors is None or len(self._chunks) == 0:
            return []

        q = query_vector.reshape(1, -1)
        q_norm = np.linalg.norm(q)
        if q_norm == 0:
            return []
        q = q / q_norm

        scores = (self._vectors @ q.T).flatten()
        top_k = min(top_k, len(scores))
        top_indices = np.argsort(-scores)[:top_k]

        return [(self._chunks[i], float(scores[i])) for i in top_indices]
