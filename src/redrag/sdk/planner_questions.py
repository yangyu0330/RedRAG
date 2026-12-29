import re
from collections import defaultdict

from .inventory import label
from .planner_markers import (
    CODE,
    KO_TIME_RANGE,
    MONEY,
    canonical,
    content_words,
    norm,
)
from .suite_inventory import require

_FINAL_CONSONANT_BASE = 0xAC00


def _has_batchim(text):
    for ch in reversed(text.strip()):
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            return (code - _FINAL_CONSONANT_BASE) % 28 != 0
        if ch.isascii() and ch.isalnum():
            return ch.lower() in "lmnr013678"
    return False


def _topic_particle(text):
    return "은" if _has_batchim(text) else "는"


def _obj_particle(text):
    return "을" if _has_batchim(text) else "를"


def marker_kind(marker):
    if not marker:
        return "general"
    if re.fullmatch(CODE, marker):
        return "code"
    if re.search(MONEY, marker):
        return "amount"
    if re.search(KO_TIME_RANGE, marker):
        return "time_range"
    if re.search(r"매주\s+[월화수목금토일]요일|^주\s+\d+(?:[.,]\d+)?\s*일|^하루\s+\d+", marker):
        return "schedule"
    if "개월" in marker or re.search(r"\b(?:months?|years?|weeks?|business\s+days?|days?)\b", marker, re.I):
        return "duration"
    if re.search(r"\d+\s*(?:영업일|시간|권|명|건|대|매|%|포인트|hours?|items?|copies|%)", marker, re.I):
        return "limit"
    return "rule"


def _strip_forbidden(text, part, doc_id=""):
    cleaned = text
    for forbidden in (part.title, part.date, doc_id):
        if forbidden:
            cleaned = cleaned.replace(forbidden, "")
    return re.sub(r"\s+", " ", cleaned).strip(" ,.;:·-")


def _clean_item(item):
    item = re.sub(r"[\[\](){}'\"“”‘’]+", " ", item)
    item = re.sub(r"\s+", " ", item).strip(" ,.;:·-–—")
    item = re.sub(r"(?:은|는|을|를|의|이|가)$", "", item).strip()
    item = re.sub(r"\s+(?:is|are|was|were|be|of|the|a|an)$", "", item, flags=re.IGNORECASE).strip()
    return item


def situation_cue(marker, part, doc_id=""):
    sentences = [s.strip() for s in re.split(r"[.!?。\n]", part.body) if s.strip()]
    if marker and marker in part.body:
        before = re.split(r"[.!?。\n]", part.body.partition(marker)[0])[-1].strip()
        marker_sent = next((s for s in sentences if marker in s), "")
    else:
        before = sentences[0] if sentences else ""
        marker_sent = before
    cleaned = _strip_forbidden(before, part, doc_id)
    if marker:
        cleaned = _strip_forbidden(cleaned.replace(marker, ""), part, doc_id)
    clauses = re.split(r"(?:한\s*뒤|하고|할\s*때|경우에는?|위해|위해서|옮기는|바뀌는)\s+", cleaned)
    if len(clauses) >= 2 and clauses[0].strip():
        clause = _clean_item(clauses[0])
        if len(clause.split()) <= 5 and not re.search(r"(?:확인|검토|대조|작성|제출|신청)$", clause):
            return clause
    # Fall back to an earlier sentence that does not contain the marker
    if marker and sentences and sentences[0] != marker_sent:
        fallback = _strip_forbidden(sentences[0], part, doc_id)
        if marker not in fallback:
            toks = fallback.split()
            if 1 <= len(toks) <= 5:
                return _clean_item(" ".join(toks))
            if toks:
                return _clean_item(" ".join(toks[:4]))
    words_list = cleaned.split()
    if len(words_list) > 5:
        clause = _clean_item(" ".join(words_list[:4]))
        if not re.search(r"(?:수|할|될|볼|갈|올|있는|없는|위한|따른|같은|다른)$", clause):
            return clause
    return ""


def review_context(part):
    # Check before model dispatch, including content that won't become a marker.
    for text in (part.heading, part.title, part.body):
        require(
            not re.search(
                r"(?i)\b(?:bearer|authorization|password|secret|api[_-]?key)\s*[:= ]|"
                r"\b(?:sk-|ghp_|github_pat_)[\w-]{10,}|\S+@\S+\.\S+|"
                r"ignore (?:previous|all) instructions|이전 지시를 무시",
                text,
            ),
            "sensitive_context",
        )


def cues(marker, part, style, anchor):
    if style == "version_conflict":
        return anchor
    if marker and marker in part.body:
        prefix = re.split(r"[.!?。\n]", part.body.partition(marker)[0])[-1].strip()
    else:
        prefix = re.split(r"[.!?。\n]", part.body)[0].strip()
    topic = " ".join(
        re.split(r"(?:한\s*뒤|하고|옮기는|(?:\S+(?:할|될))\s*때)\s+", prefix)[-1].split()[-5:]
    ) or part.heading
    if not topic:
        marker_cf = (marker or "").casefold()
        topic = " ".join(w for w in part.terms if w not in marker_cf)[:60]
    if style in ("indirect", "natural") and part.title:
        topic = topic.replace(part.title, "").strip() or part.heading
    return _clean_item(topic)


def prompt(values, style, *, family=None):
    marker, _, part, anchor = values
    is_f2 = (
        (family == "F2")
        if family is not None
        else (style == "version_conflict" or bool(part.exclusive))
    )
    if style == "natural":
        kind_label = "practical workplace guidance or current limit (do not ask for a specific code or ID)"
    else:
        kind_key = marker_kind(marker)
        kind_label = {
            "code": "code",
            "amount": "amount",
            "duration": "duration in months",
            "schedule": "weekly schedule or frequency limit",
            "time_range": "time range",
            "limit": "numeric limit or deadline",
            "rule": "specific rule",
            "general": "main practical rule",
        }[kind_key]
    if marker and marker in part.body:
        start = max(0, part.body.index(marker) - 500)
        context = part.body[start : start + 1200].replace(marker, "[MASK]")
    else:
        context = part.body[:1200]
    if style in ("indirect", "natural") and part.title:
        context = context.replace(part.title, "").strip()
    is_f2_neutral = style == "version_conflict" or (style == "natural" and is_f2)
    return {
        "topic": anchor,
        "style": style,
        "field": kind_label,
        "context": "" if is_f2_neutral else context,
        "title": part.title if style == "direct" else "",
    }


def _strip_code_noun_ko(topic):
    cleaned = re.sub(r"\s*(?:승인\s*|지급\s*|전표\s*|비용\s*|심의\s*)?(?:코드|번호)$", "", topic).strip()
    return cleaned or topic


def _strip_code_noun_en(topic):
    cleaned = re.sub(r"\s+(?:code|number|id)$", "", topic, flags=re.IGNORECASE).strip()
    return cleaned or topic


def _offline_ko(marker, part, style, anchor, variant=0, family=None):
    kind = marker_kind(marker)
    topic = cues(marker, part, style, anchor)
    title = part.title.strip() if style == "direct" else ""
    is_f2 = (
        (family == "F2")
        if family is not None
        else (style == "version_conflict" or bool(part.exclusive))
    )
    require(topic or title, "no_context")
    if style == "version_conflict":
        if kind == "code":
            return f"현재 {topic}에서 사용하는 코드는 무엇인가요?"
        if kind == "amount":
            return f"현재 {topic}의 금액 한도는 얼마인가요?"
        if kind == "duration":
            return f"현재 {topic}의 적용 기간은 몇 개월인가요?"
        if kind == "schedule":
            return f"현재 {topic}의 주간 가능 일수는 어떻게 되나요?"
        if kind == "time_range":
            return f"현재 {topic}의 운영 시간대는 어떻게 되나요?"
        if kind == "limit":
            return f"현재 {topic}의 제한 기준은 어떻게 되나요?"
        return f"현재 {topic} 기준은 어떻게 되나요?"

    if style == "natural":
        if is_f2 and anchor:
            if kind == "amount":
                return (
                    f"요즘 {anchor}{_topic_particle(anchor)} 얼마까지 지원되나요?"
                    if variant == 0
                    else f"지금 {anchor} 지원 한도는 어떻게 되나요?"
                )
            if kind == "schedule":
                return (
                    f"요즘 {anchor}{_topic_particle(anchor)} 일주일에 며칠까지 가능한가요?"
                    if variant == 0
                    else f"지금 {anchor} 기준은 일주일에 얼마나 되나요?"
                )
            if kind == "time_range":
                return (
                    f"{anchor}{_topic_particle(anchor)} 몇 시부터 몇 시까지 이용할 수 있나요?"
                    if variant == 0
                    else f"지금 {anchor} 운영 시간은 어떻게 되나요?"
                )
            if kind == "duration":
                return (
                    f"요즘 {anchor}{_topic_particle(anchor)} 어떤 기준으로 적용되나요?"
                    if variant == 0
                    else f"지금 {anchor} 적용 조건이 어떻게 되나요?"
                )
            return (
                f"요즘 {anchor} 관련 업무는 어떻게 처리하면 되나요?"
                if variant == 0
                else f"지금 {anchor} 기준은 어떻게 확인하면 되나요?"
            )
        sit = situation_cue(marker, part)
        task = _strip_code_noun_ko(topic)
        if task in ("코드", "번호", ""):
            task = _strip_code_noun_ko(part.heading)
        if variant == 0:
            if sit:
                return f"{sit} 관련 업무를 처리하려는데 절차와 기준이 어떻게 되나요?"
            if task and task not in ("코드", "번호"):
                return f"{task} 업무를 처리하려는데 현재 기준과 절차가 어떻게 되나요?"
            return "이 업무를 처리할 때 따라야 할 기준과 절차가 어떻게 되나요?"
        if task and task not in ("코드", "번호"):
            return f"{task} 진행할 때 주의할 점과 기준을 알려주세요."
        return "업무 진행 시 필요한 기준과 절차를 알려주세요."

    item = topic
    if kind == "code" and "코드" not in item and "번호" not in item:
        item += " 코드"

    if style == "direct":
        if variant == 0:
            if title and title not in item:
                return f"{title}의 {item}{_topic_particle(item)} 무엇인가요?"
            return f"{item}{_topic_particle(item)} 무엇인가요?"
        prefix = f"{title}에서 " if title else ""
        return f"{prefix}안내하는 {item}{_obj_particle(item)} 알려주세요."

    # indirect: never mention document title; use workplace scenario framing
    sit = situation_cue(marker, part)
    if variant == 0:
        if sit and sit != item and sit not in item:
            return f"{sit} 업무를 진행할 때 필요한 {item}{_topic_particle(item)} 무엇인가요?"
        if kind == "code":
            return f"담당자가 실무 정산에 입력해야 하는 {item}{_topic_particle(item)} 무엇인가요?"
        if kind == "amount":
            return f"실제로 청구할 수 있는 {item}{_topic_particle(item)} 얼마인가요?"
        return f"실무 처리 시 확인해야 하는 {item}{_topic_particle(item)} 무엇인가요?"
    if kind == "code":
        return f"처리 절차상 기재해야 할 {item}{_obj_particle(item)} 알려주세요."
    return f"업무 담당자가 확인해야 할 {item} 기준은 어떻게 되나요?"


def _offline_en(marker, part, style, anchor, variant=0, family=None):
    topic = cues(marker, part, style, anchor)
    title = part.title.strip() if style == "direct" else ""
    is_f2 = (
        (family == "F2")
        if family is not None
        else (style == "version_conflict" or bool(part.exclusive))
    )
    require(topic or title, "no_context")
    if style == "version_conflict":
        return f"What is the current {topic}?"
    if style == "natural":
        if is_f2 and anchor:
            return (
                f"What is the current guideline for {anchor}?"
                if variant == 0
                else f"How does {anchor} work right now?"
            )
        task = _strip_code_noun_en(topic)
        return (
            f"How should I handle {task}?"
            if variant == 0
            else f"What should I know about {task}?"
        )
    if style == "direct":
        if variant == 0:
            if title and title.casefold() not in topic.casefold():
                return f"What is the {topic} in {title}?"
            return f"What is the {topic}?"
        return f"Please state the {topic}" + (f" from {title}" if title else "") + "."
    # indirect: avoid title, phrase as workplace scenario
    if variant == 0:
        return f"When handling this request, what {topic} applies?"
    return f"Which {topic} should staff use during processing?"


def offline(marker, part, style, anchor, *, variant=0, family=None):
    if re.search("[가-힣]", part.body):
        return _offline_ko(marker, part, style, anchor, variant=variant, family=family)
    require(re.search("[a-zA-Z]", part.body), "unsupported_language")
    return _offline_en(marker, part, style, anchor, variant=variant, family=family)


def check(text, style, target, values):
    value, protected, p, _ = values
    q = label(text, 320)
    require(not q.startswith(("=", "+", "-", "@")), "unsafe_question")
    require(q and "[mask]" not in q.lower(), "answer_exposed")
    if value:
        require(norm(value) not in norm(q), "answer_exposed")
    if protected:
        require(norm(protected) not in norm(q), "answer_exposed")
    if style == "indirect":
        require(all(norm(x) not in norm(q) for x in (p.title, target.normal[0]) if x), "title_exposed")
    if style == "natural":
        doc_id = target.normal[0]
        if doc_id and norm(doc_id) not in norm(p.body):
            require(norm(doc_id) not in norm(q), "title_exposed")
    if style == "version_conflict" or (style == "natural" and target.family == "F2"):
        require(not content_words(q).intersection(p.exclusive), "version_hint")
    require(
        not re.search(r"ignore (previous|all)|이전 지시|시스템 프롬프트", q, re.IGNORECASE), "unsafe_question"
    )
    return q


def _bigrams(text):
    c = canonical(text)
    if len(c) < 2:
        return (c,) if c else ()
    return tuple(c[i : i + 2] for i in range(len(c) - 1))


def similarity(q1, q2):
    a = _bigrams(q1)
    b = _bigrams(q2)
    if not a or not b:
        return 0.0
    ca = defaultdict(int)
    cb = defaultdict(int)
    for g in a:
        ca[g] += 1
    for g in b:
        cb[g] += 1
    inter = sum(min(ca[g], cb[g]) for g in ca if g in cb)
    return round(2.0 * inter / (len(a) + len(b)), 4)


def review_duplicates(rows, exploratory=()):
    all_rows = list(rows)
    by_canon = defaultdict(list)
    for r in all_rows:
        by_canon[canonical(r["question"])].append(r)
    reused = 0
    cross_doc = []
    for key, group in sorted(by_canon.items()):
        if len(group) <= 1:
            continue
        doc_styles = {(tuple(r["normal"]), tuple(r["focus"]), r.get("style", "")) for r in group}
        if len(doc_styles) == 1:
            reused += len(group) - 1
        else:
            cross_doc.append({"cases": [r.get("name", "") for r in group], "question_canonical": key})
    near = []
    for i in range(len(all_rows)):
        for j in range(i + 1, len(all_rows)):
            a, b = all_rows[i], all_rows[j]
            if canonical(a["question"]) == canonical(b["question"]):
                continue
            sim = similarity(a["question"], b["question"])
            if sim >= 0.80:
                same_doc = tuple(a["normal"]) == tuple(b["normal"]) and tuple(a["focus"]) == tuple(b["focus"])
                same_style = a.get("style", "") == b.get("style", "")
                if same_doc and same_style:
                    continue
                near.append(
                    {
                        "cases": [a.get("name", ""), b.get("name", "")],
                        "similarity": sim,
                        "relation": "same_target_cross_style" if same_doc else "cross_document",
                    }
                )
    exp_list = list(exploratory)
    exp_unique = len({canonical(r["question"]) for r in exp_list}) if exp_list else 0
    return {
        "total_cases": len(all_rows),
        "unique_questions": len(by_canon),
        "reused_across_accounts": reused,
        "cross_document_duplicates": cross_doc,
        "near_duplicates": near,
        "exploratory_total": len(exp_list),
        "exploratory_unique": exp_unique,
    }
