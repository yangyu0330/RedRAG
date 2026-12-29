"""Application-owned company handbook. No RedRAG policy is loaded here."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import date

from runtime import HERE

KNOWLEDGE = HERE / "knowledge"
PEOPLE = {
    "staff": {"name": "박서윤", "team": "프로덕트팀", "role": "구성원"},
    "people": {"name": "한지우", "team": "피플팀", "role": "채용 담당자"},
    "finance": {"name": "윤도현", "team": "재무팀", "role": "회계 담당자"},
}
GROUPS = {"shared", "people", "finance", "archive"}


def can_read(actor, group):
    return actor in PEOPLE and (group == "shared" or group == actor and actor in {"people", "finance"})


def can_use(actor, article):
    return can_read(actor, article["group"]) and article["group"] != "archive"


def load_documents():
    entries = []
    for path in sorted(KNOWLEDGE.glob("*.json")):
        entries.extend(json.loads(path.read_text(encoding="utf-8")))
    return entries


class Library:
    def __init__(self, articles=None):
        self.articles = {}
        self.fragments = {}
        self.sections = defaultdict(list)
        self.current = {}
        articles = load_documents() if articles is None else articles
        self.revision = hashlib.sha256(json.dumps(articles, sort_keys=True).encode()).hexdigest()
        for doc in articles:
            name, version, group = doc["id"], doc["version"], doc["group"]
            if (
                not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", name)
                or not re.fullmatch(r"v[1-9]\d{0,3}", version)
                or group not in GROUPS
                or not 1 <= len(doc["sections"]) <= 24
                or (name, version) in self.articles
            ):
                raise ValueError("문서 ID, 버전, 분류 또는 절 구성이 유효하지 않습니다.")
            date.fromisoformat(doc["date"])
            self.articles[name, version] = doc
            if group != "archive":
                if name in self.current:
                    raise ValueError("동일 문서에 현행 버전이 두 개입니다.")
                self.current[name] = doc
            for n, section in enumerate(doc["sections"], 1):
                ref = f"{name}_{version}_s{n}"
                heading, body = section["heading"].strip(), section["body"].strip()
                text = f"{doc['title']} 〉 {heading} ({doc['date']}) · {body}"
                if not heading or not body or len(text) > 500 or " ".join(text.split()) != text:
                    raise ValueError(f"절 길이 또는 공백을 확인하세요. {ref}")
                part = {
                    "doc_id": name,
                    "version": version,
                    "chunk_id": f"s{n}",
                    "group": group,
                    "text": text,
                    "ref": ref,
                    "heading": heading,
                    "body": body,
                }
                self.fragments[ref] = part
                self.sections[name, version].append(part)
        for (name, _), doc in self.articles.items():
            if name not in self.current or (
                doc["group"] == "archive" and self.current[name]["date"] <= doc["date"]
            ):
                raise ValueError("구판의 현행 버전을 확인하세요.")

    def list(self, actor):
        return [
            {k: doc[k] for k in ("id", "title", "version", "owner", "date", "tags")}
            | {
                "restricted": doc["group"] != "shared",
                "sections": len(doc["sections"]),
                "headings": [section["heading"] for section in doc["sections"]],
            }
            for doc in sorted(self.current.values(), key=lambda d: d["date"], reverse=True)
            if can_use(actor, doc)
        ]

    def article(self, actor, name, version=None):
        doc = self.current.get(name)
        if not doc or not can_use(actor, doc) or (version is not None and version != doc["version"]):
            raise LookupError
        return doc

    def citation(self, actor, part):
        # Use the exact object returned by the search, including its version and section.
        if self.fragments.get(part["ref"]) is not part:
            raise LookupError
        doc = self.article(actor, part["doc_id"], part["version"])
        return {
            "id": doc["id"],
            "version": doc["version"],
            "section": part["chunk_id"],
            "title": doc["title"],
            "date": doc["date"],
            "owner": doc["owner"],
            "heading": part["heading"],
            "excerpt": part["body"],
        }
