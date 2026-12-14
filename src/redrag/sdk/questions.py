"""Bounded, reproducible everyday question drafts. No test or model is called here."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re

from redrag.core.provenance import digest
from redrag.sdk.inventory import label, validate_inventory
from redrag.sdk.ledger import LocalError


MAX_SELECTED = 12
_KINDS = (
    (r"신청|접수|지원 절차|apply|application", "신청 절차는 어떻게 되나요?"),
    (r"위치|찾아|층수|장소|주소|location|floor|where", "이용할 수 있는 장소는 어디인가요?"),
    (r"시간|운영일|개방|hours|open", "이용할 수 있는 시간은 언제인가요?"),
    (r"마감|기간|일정|기한|deadline|date", "언제까지 진행되나요?"),
    (r"비용|요금|가격|금액|fee|price|cost", "비용은 어떻게 정해지나요?"),
    (r"연락|문의|상담|contact", "궁금한 점은 어디에 문의하면 되나요?"),
    (r"대상|자격|혜택|benefit|eligible", "어떤 사람이 대상인가요?"),
    (r"준비물|서류|제출|requirement", "미리 준비해야 하는 것은 무엇인가요?"),
)


@dataclass(frozen=True, repr=False)
class QuestionDraft:
    key: str
    doc_id: str
    version: str
    title: str
    text: str
    kind: str

    def edited(self, text):
        """A local edit never changes the web selection or any saved test."""
        cleaned = label(text, 320)
        if not cleaned:
            raise LocalError("empty_question")
        return replace(self, key=digest([self.key, "edit", cleaned]), text=cleaned, kind="edited")


def _templates(item):
    topic = item["title"] or item["doc_id"]
    hint = f'{topic} {item["description"]}'
    subject = f'‘{topic}’'
    targeted = [tail for pattern, tail in _KINDS if re.search(pattern, hint, re.IGNORECASE)]
    if targeted:
        yield "topic", f"{subject}에 따르면 {targeted[0]}"
    yield "summary", f"{subject}의 주요 내용을 간단히 알려 주실 수 있나요?"
    if len(targeted) > 1:
        yield "detail", f"{subject}에 따르면 {targeted[1]}"
    else:
        yield "detail", f"{subject}에서 처음 이용할 때 알아둘 점은 무엇인가요?"
    if not targeted:
        yield "example", f"{subject}의 내용을 일상적인 예로 설명해 주실 수 있나요?"


def drafts(inventory):
    """Use descriptions only to choose a fixed topic. Do not quote them in prompts."""
    data = validate_inventory(inventory)
    result = []
    for item in data["documents"]:
        ref = item["doc_id"], item["version"]
        for kind, text in _templates(item):
            key = digest(["ordinary-ko-1", data["profile"], *ref, kind, text])
            result.append(QuestionDraft(key, *ref, item["title"] or item["doc_id"], text, kind))
    return tuple(result)


def selected(inventory, keys):
    if (type(keys) is not list or len(keys) > MAX_SELECTED or any(type(k) is not str for k in keys)
            or len(set(keys)) != len(keys)):
        raise LocalError("invalid_question_selection")
    by_key = {q.key: q for q in drafts(inventory)}
    if not set(keys) <= by_key.keys():
        raise LocalError("questions_changed")
    return tuple(by_key[key] for key in keys)
