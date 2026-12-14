"""Fetch two small MIT-licensed chatbot cores by immutable Git blob ID; no installation hooks."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1
from pathlib import Path
import sys

import httpx


# Feature modules only. Preserve the upstream MIT license beside each project.
RELEASES = {
    "manual": {
        "name": "ibrahim1214/rag-chatbot",
        "revision": "a7137e758f77f3d47950cd827abdb5529ac4e502",
        "files": {
            "LICENSE": "93963dee6f60f052f8798ed11e84c091820cdb17",
            "rag_chatbot/__init__.py": "8cd187c5a9d9f062d1c592feeedfdc1565a99c1b",
            "rag_chatbot/chatbot.py": "c0f06066fdac87e8bd4b608bfa2186804c8cbbde",
            "rag_chatbot/embeddings.py": "8199923489aa8b66b70d9c059235c85339860ec2",
            "rag_chatbot/generator.py": "a8d54caff4c8bf28c295d7c0a79e2aff209867cb",
            "rag_chatbot/ingest.py": "58cd68d02d05acdf95e2b0467311697147a947f2",
            "rag_chatbot/vectorstore.py": "f3b2a1b257d682058e3f52b0d9804997aab4ec96"
        }
    },
    "faq": {
        "name": "Vahab-Nokhbeh-Zaeim/ai-support-chatbot",
        "revision": "0b87b80cc9d60212a651285f3b703be19ea41190",
        "files": {
            "LICENSE": "3bdbcff9310e00fba243d13d90e82304e5acdf69",
            "app/chat.py": "3c088c28c98503116b91e0116150cf3b94fc0f40",
            "app/knowledge.py": "b81a3ce93908ea5c9a4ff55e13ff02fc1657850f",
            "app/llm.py": "39ffb597c053af880d890dc8e745098608fa153a",
            "app/unanswered.py": "2b3891ea6bbb5d0b2ec4506ee051ce860e50c1d0"
        }
    }
}

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / ".cache" / "campus-sources"


def _verify(content, expected):
    # GitHub's Git blob identifier, including the terminating NUL in the header.
    return sha1(f"blob {len(content)}\0".encode() + content).hexdigest() == expected


def _ensure(job):
    name, path, digest, fetch = job
    info = RELEASES[name]
    dest = HOME / name / path
    if dest.is_file():
        if _verify(dest.read_bytes(), digest):
            return
        raise RuntimeError(f"Unexpected local content in {name}/{path}.")
    if not fetch:
        raise RuntimeError("Run the preparation step before starting the demo.")
    url = f"https://raw.githubusercontent.com/{info['name']}/{info['revision']}/{path}"
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=20) as client:
        result = client.get(url)
        result.raise_for_status()
        if not _verify(result.content, digest):
            raise RuntimeError(f"Unexpected source for {name}/{path}.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as stream:
        stream.write(result.content)


def verify(*, fetch=False):
    jobs = [(name, path, digest, fetch) for name, release in RELEASES.items()
            for path, digest in release["files"].items()]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_ensure, jobs))
    for name, release in RELEASES.items():
        directory = HOME / name
        extra = {p.relative_to(directory).as_posix() for p in directory.rglob("*.py")} - release["files"].keys()
        if extra:
            raise RuntimeError(f"Unexpected modules in {name}.")
    return len(jobs)


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--download"]):
        raise SystemExit("Run with --download to fetch the pinned files, or without arguments to check them.")
    print(f"{verify(fetch='--download' in sys.argv)} GitHub source and license files verified.")
