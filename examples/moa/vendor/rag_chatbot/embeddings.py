"""Embedding backends.

Default backend (`TfidfEmbedder`) needs only scikit-learn and runs fully
offline. If `sentence-transformers` is installed, `SentenceTransformerEmbedder`
can be used instead for denser semantic embeddings.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

import numpy as np


class BaseEmbedder(ABC):
    """Common interface every embedding backend implements."""

    @abstractmethod
    def fit(self, texts: list[str]) -> None:
        """Fit the embedder on a corpus (no-op for pretrained models)."""

    @abstractmethod
    def transform(self, texts: list[str]) -> np.ndarray:
        """Return an (n_texts, dim) array of embeddings."""

    def fit_transform(self, texts: list[str]) -> np.ndarray:
        self.fit(texts)
        return self.transform(texts)


class TfidfEmbedder(BaseEmbedder):
    """TF-IDF based sparse-to-dense embedder. Zero external downloads."""

    def __init__(self, max_features: int = 20_000):
        from sklearn.feature_extraction.text import TfidfVectorizer

        self._vectorizer = TfidfVectorizer(
            max_features=max_features,
            stop_words="english",
            ngram_range=(1, 2),
        )
        self._fitted = False

    def fit(self, texts: list[str]) -> None:
        if not texts:
            raise ValueError("Cannot fit embedder on an empty corpus")
        self._vectorizer.fit(texts)
        self._fitted = True

    def transform(self, texts: list[str]) -> np.ndarray:
        if not self._fitted:
            raise RuntimeError("Embedder must be fit() before transform()")
        matrix = self._vectorizer.transform(texts)
        return matrix.toarray().astype(np.float32)


class SentenceTransformerEmbedder(BaseEmbedder):
    """Optional dense-embedding backend using sentence-transformers.

    Only imported lazily so the base project has zero heavy dependencies.
    """

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # pragma: no cover - exercised only when installed
            raise ImportError(
                "sentence-transformers is not installed. "
                "Run `pip install sentence-transformers` to use this backend."
            ) from exc
        self._model = SentenceTransformer(model_name)

    def fit(self, texts: list[str]) -> None:
        # Pretrained model: nothing to fit.
        return None

    def transform(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self._model.encode(texts), dtype=np.float32)


def get_default_embedder() -> BaseEmbedder:
    """Return the best available embedder: sentence-transformers if
    installed, otherwise the dependency-free TF-IDF backend.
    """
    try:
        return SentenceTransformerEmbedder()
    except ImportError:
        return TfidfEmbedder()
