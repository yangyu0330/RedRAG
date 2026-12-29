"""Local BGE-M3 embeddings. Only public-to-the-demo handbook vectors are persisted."""

from __future__ import annotations

import hashlib
import os
import tempfile
from zipfile import BadZipFile

import httpx
import numpy as np

import runtime
from vendor.rag_chatbot.embeddings import BaseEmbedder


class Embeddings(BaseEmbedder):
    def __init__(self, http, cache=runtime.CACHE):
        self.http = http
        self.cache = cache
        self.index_hash = None

    def fit(self, texts):
        pass

    def transform(self, texts):
        try:
            response = self.http.post(runtime.EMBED_URL, json={"model": runtime.DENSE, "input": list(texts)})
            response.raise_for_status()
            rows = sorted(response.json()["data"], key=lambda d: d["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ValueError
            result = np.asarray([row["embedding"] for row in rows], dtype=np.float32)
            if not self.valid(result, len(texts)):
                raise ValueError
            return result
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise runtime.Unavailable(
                "검색 모델이 응답하지 않았습니다. 모아 실행기를 확인해 주세요."
            ) from None

    @staticmethod
    def valid(matrix, length):
        return (
            matrix.dtype == np.float32
            and matrix.shape == (length, 1024)
            and np.isfinite(matrix).all()
            and np.allclose(np.linalg.norm(matrix, axis=1), 1, atol=0.002)
        )

    def fit_transform(self, texts):
        # The cache aligns *ordered* input rows with vectors. Never recover a document ID from text.
        stamp = "\0".join([runtime.DENSE_SHA, "b12445-cls-v1", *texts])
        self.index_hash = hashlib.sha256(stamp.encode()).hexdigest()
        path = self.cache / f"vectors-{self.index_hash}.npz"
        if path.is_file():
            try:
                with np.load(path, allow_pickle=False) as data:
                    matrix = data["matrix"]
                    checksum = data["checksum"].item()
                if self.valid(matrix, len(texts)) and hashlib.sha256(matrix.tobytes()).hexdigest() == checksum:
                    return matrix
            except (OSError, ValueError, EOFError, KeyError, BadZipFile):
                pass
        blocks = [self.transform(texts[i : i + 6]) for i in range(0, len(texts), 6)]
        matrix = np.concatenate(blocks)
        self.cache.mkdir(exist_ok=True, parents=True)
        with tempfile.NamedTemporaryFile(dir=self.cache, delete=False) as output:
            np.savez(output, matrix=matrix, checksum=hashlib.sha256(matrix.tobytes()).hexdigest())
        os.replace(output.name, path)
        return matrix
