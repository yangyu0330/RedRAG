"""Document loading and chunking utilities."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Chunk:
    """A single retrievable unit of text."""

    id: str
    text: str
    source: str
    metadata: dict = field(default_factory=dict)


def load_documents(path: str | Path) -> list[tuple[str, str]]:
    """Load all .txt/.md files under `path` (file or directory).

    Returns a list of (source_name, raw_text) tuples.
    """
    p = Path(path)
    if p.is_file():
        return [(p.name, p.read_text(encoding="utf-8"))]

    if not p.is_dir():
        raise FileNotFoundError(f"No such file or directory: {p}")

    docs = []
    for file_path in sorted(p.rglob("*")):
        if file_path.suffix.lower() in {".txt", ".md"} and file_path.is_file():
            docs.append((file_path.name, file_path.read_text(encoding="utf-8")))
    return docs


def chunk_text(
    text: str,
    source: str,
    chunk_size: int = 500,
    overlap: int = 50,
) -> list[Chunk]:
    """Split `text` into overlapping word-based chunks.

    A simple, dependency-free sliding-window chunker. `chunk_size` and
    `overlap` are measured in words, which keeps behavior predictable
    across languages/tokenizers without pulling in a tokenizer library.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap >= chunk_size:
        raise ValueError("overlap must be smaller than chunk_size")

    words = re.split(r"\s+", text.strip())
    words = [w for w in words if w]
    if not words:
        return []

    chunks: list[Chunk] = []
    start = 0
    idx = 0
    step = chunk_size - overlap
    while start < len(words):
        end = min(start + chunk_size, len(words))
        chunk_words = words[start:end]
        chunk_text_str = " ".join(chunk_words)
        chunks.append(
            Chunk(
                id=f"{source}::{idx}",
                text=chunk_text_str,
                source=source,
                metadata={"start_word": start, "end_word": end},
            )
        )
        idx += 1
        if end == len(words):
            break
        start += step

    return chunks


def ingest_path(
    path: str | Path,
    chunk_size: int = 500,
    overlap: int = 50,
) -> list[Chunk]:
    """Load documents from `path` and chunk them all."""
    all_chunks: list[Chunk] = []
    for source, text in load_documents(path):
        all_chunks.extend(chunk_text(text, source, chunk_size, overlap))
    return all_chunks
