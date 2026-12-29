"""Extract only literal spans, retaining original source identity."""

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from .inventory import label
from .ledger import LocalError

CODE = r"[A-Za-z]{2,12}-[A-Za-z0-9]{2,16}"
KO_MONEY = r"(?:(?:연간|월|1박|회당|한\s*면에)\s+)?\d+(?:[.,]\d+)?(?:\s*(?:만|천|억))?\s*원"
EN_MONEY = r"(?:USD|EUR|KRW|\$|£|€)\s?\d[\d,]*(?:\.\d+)?"
MONEY = rf"(?:{KO_MONEY}|{EN_MONEY})"
KO_TIME_RANGE = (
    r"(?:오전|오후|밤|낮)\s*\d{1,2}시(?:\s*\d{1,2}분)?\s*부터\s*"
    r"(?:오전|오후|밤|낮)\s*\d{1,2}시(?:\s*\d{1,2}분)?"
)
KO_SCHEDULE_LIMIT = (
    r"매주\s+[월화수목금토일]요일(?:\s+하루)?|"
    r"(?:매월|매년|매주|주|월|하루|최대|최소|기본|한\s*번에|지급일로부터|부여일로부터|기간은)\s+"
    r"\d+(?:[.,]\d+)?\s*(?:개월|영업일|시간|일|주|회|권|명|건|대|매|%|포인트)(?:까지|이내|동안|간)?"
)
EN_QUANTITY = (
    r"(?:up to |within |every |per )?\d+(?:[.,]\d+)?\s*"
    r"(?:business\s+days?|days?|hours?|months?|years?|weeks?|items?|copies|%)"
)
PREFIX_MONTHS = r"\S{1,16}\s+\d+개월"
DATE_ONLY = re.compile(r"^\d{4}년(?:\s*\d{1,2}월)?(?:\s*\d{1,2}일)?$|^\d{1,2}월\s*\d{1,2}일$")
KO_PARTICLES = (
    "으로부터",
    "에서는",
    "에서도",
    "에게는",
    "한테서",
    "로부터",
    "으로는",
    "에서의",
    "에서",
    "에게",
    "한테",
    "으로",
    "부터",
    "까지",
    "보다",
    "처럼",
    "마저",
    "조차",
    "이나",
    "이며",
    "이고",
    "이라",
    "받는다",
    "한다",
    "된다",
    "이다",
    "있다",
    "없다",
    "하며",
    "하고",
    "하면",
    "하여",
    "해서",
    "되는",
    "하는",
    "되지",
    "준다",
    "는다",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "에",
    "의",
    "와",
    "과",
    "로",
    "도",
    "만",
    "다",
)
KO_DECLARATIVE_END = re.compile(
    r"\s*(?:가능하다|불가능하다|지원한다|허용한다|적용한다|제출한다|신청한다|지급한다|포함한다|"
    r"한다|된다|이다|있다|없다)$"
)
GENERIC_QUERY_WORDS = frozenset(
    {
        "현재",
        "현행",
        "기존",
        "최신",
        "실제",
        "관련",
        "경우",
        "대한",
        "대해",
        "정도",
        "기준",
        "한도",
        "금액",
        "비용",
        "기간",
        "코드",
        "번호",
        "범위",
        "지원",
        "신청",
        "적용",
        "사용",
        "이용",
        "가능",
        "규정",
        "정책",
        "내용",
        "항목",
        "조건",
        "방법",
        "절차",
        "대상",
        "얼마",
        "무엇",
        "어떻게",
        "어디",
        "언제",
        "며칠",
        "얼마나",
        "어떠한",
        "어떤",
        "알려",
        "주세요",
        "궁금",
        "처리",
        "진행",
        "문의",
        "확인",
        "포함",
        "제외",
        "필요",
        "최대",
        "최소",
        "주간",
        "연간",
        "월간",
        "예외",
        "안내",
        "수칙",
        "가이드",
        "current",
        "existing",
        "latest",
        "actual",
        "general",
        "regarding",
        "related",
        "handle",
        "handling",
        "check",
        "confirm",
        "include",
        "exclude",
        "required",
        "available",
        "policy",
        "rule",
        "rules",
        "value",
        "amount",
        "limit",
        "code",
        "period",
        "duration",
        "cost",
        "fee",
        "rate",
        "standard",
        "procedure",
        "process",
        "maximum",
        "minimum",
        "details",
    }
)


def norm(s):
    return "".join(unicodedata.normalize("NFKC", s).casefold().split())


def canonical(s):
    return "".join(re.findall(r"[가-힣a-z0-9]+", unicodedata.normalize("NFKC", s).casefold()))


@dataclass(frozen=True)
class Part:
    body: str
    heading: str
    title: str
    date: str
    terms: tuple = ()
    exclusive: tuple = ()


def words(text):
    return re.findall(r"[가-힣A-Za-z]{2,}", text.casefold())


def stem(word):
    w = unicodedata.normalize("NFKC", word).casefold()
    if re.fullmatch(r"[가-힣]+", w):
        for p in KO_PARTICLES:
            if w.endswith(p) and len(w) - len(p) >= 2:
                return w[: -len(p)]
    return w


def content_words(text):
    return {stem(w) for w in words(text)}


def _sentence_subject(body, value):
    idx = body.find(value)
    if idx < 0:
        return ""
    before = re.split(r"[.!?。\n]", body[:idx])[-1].strip()
    first = (before or value).split()[0]
    return stem(re.sub(r"[^가-힣A-Za-z0-9]", "", first))


def _kind2_category(value):
    low = value.casefold()
    if re.search(KO_TIME_RANGE, value):
        return "time_range"
    if re.fullmatch(PREFIX_MONTHS, value):
        return ("months_prefix", stem(value.split()[0]))
    if re.search(r"매주\s+[월화수목금토일]요일|^주\s+\d+(?:[.,]\d+)?\s*일|^하루\s+\d+", value):
        return "schedule"
    m = re.search(r"(개월|영업일|시간|주|회|권|명|건|대|매|%|포인트|일)", value)
    if m:
        return ("ko_unit", m.group(1))
    em = re.search(r"(business\s+days?|days?|hours?|months?|years?|weeks?|items?|copies|%)", low)
    if em:
        return ("en_unit", re.sub(r"\s+", " ", em.group(1)).rstrip("s"))
    return ("other", "")


def _shared_topic(title, heading, body):
    title = title.strip()
    heading = heading.strip()
    if title and heading:
        if title in heading:
            return heading
        if heading in title:
            return title
        if re.search(r"[가-힣]", body + title + heading):
            return f"{title}의 {heading}"
        return f"{title} - {heading}"
    return title or heading


def partition(sources, metadata, body_of):
    parts = defaultdict(list)
    raw = []
    errors = {}
    for s in sorted(sources, key=lambda x: (x.doc, x.version, x.chunk)):
        key = (s.doc, s.version)
        obj = s.original
        item = obj if isinstance(obj, dict) else {}
        meta = metadata.get(key, {})
        full = s.text_of(obj)
        raw.append((key, norm(full)))
        if not body_of and "body" not in item and meta.get("combined_header"):
            errors[key] = "body_boundary_unknown"
            continue
        try:
            body = body_of(obj) if body_of else item.get("body", full)
        except Exception:  # noqa: BLE001 - redact adapter errors
            body = None
        if not isinstance(body, str) or not body.strip() or body not in full:
            errors[key] = "invalid_body"
            continue
        parts[key].append(
            Part(
                body, item.get("heading", ""), meta.get("title", item.get("title", "")), meta.get("date", "")
            )
        )
    frequency = Counter()
    for fragments in parts.values():
        frequency.update({w for p in fragments for w in words(p.heading + " " + p.body)})
    for key, fragments in parts.items():
        for i, p in enumerate(fragments):
            tokens = dict.fromkeys(words(p.heading + " " + p.body))
            fragments[i] = replace(p, terms=tuple(sorted(tokens, key=frequency.get)[:4]))
    return parts, raw, errors


def _valid_span(value, part):
    if (
        not (6 <= len(value) <= 128)
        or value in (part.title, part.date)
        or DATE_ONLY.fullmatch(value)
        or value.startswith(("=", "+", "-", "@"))
    ):
        return False
    try:
        label(value, 128)
    except LocalError:
        return False
    return True


def spans(part):
    seen = set()
    # kind 0: alphanumeric code
    for m in re.finditer(CODE, part.body):
        value = m.group().strip()
        if (0, value) not in seen and _valid_span(value, part):
            seen.add((0, value))
            yield 0, value, part
    # kind 1: Korean or English money
    for m in re.finditer(MONEY, part.body):
        value = m.group().strip()
        if (1, value) not in seen and _valid_span(value, part):
            seen.add((1, value))
            yield 1, value, part
    # kind 2: structured duration, schedule, time-range, quantity limit
    for pat in (PREFIX_MONTHS, KO_TIME_RANGE, KO_SCHEDULE_LIMIT, EN_QUANTITY):
        for m in re.finditer(pat, part.body, re.IGNORECASE):
            value = m.group().strip()
            if (2, value) not in seen and _valid_span(value, part):
                seen.add((2, value))
                yield 2, value, part
    # kind 3: prose fallback — prefer predicate-trimmed phrase for polite-form resilience
    for m in re.finditer(r"[^.!?。\n]{6,40}", part.body):
        raw = m.group().strip()
        trimmed = KO_DECLARATIVE_END.sub("", raw).strip()
        candidates = (trimmed, raw) if trimmed and trimmed != raw else (raw,)
        for value in candidates:
            if (3, value) not in seen and _valid_span(value, part):
                seen.add((3, value))
                yield 3, value, part


def _exclusive_words(p, q, shared):
    shared_roots = content_words(shared)
    hangul_roots = [r for r in shared_roots if len(r) >= 2 and re.fullmatch(r"[가-힣]+", r)]
    raw = (content_words(p.body) ^ content_words(q.body)) - shared_roots - GENERIC_QUERY_WORDS
    return tuple(sorted(w for w in raw if not any(r in w for r in hangul_roots)))


def extract(target, index):
    parts, raw, errors = index

    def unique(key):
        if key not in parts:
            raise LocalError(errors.get(key, "invalid_body"))
        for kind, value, part in sorted((m for p in parts[key] for m in spans(p)), key=lambda x: x[0]):
            literal = norm(value)
            if all(k == key or literal not in full for k, full in raw):
                yield kind, value, part

    if target.family == "F1":
        for _, v, p in unique(target.normal):
            return v, v, p, p.heading
        raise LocalError("no_unique_marker")
    old = list(unique(target.focus))
    for kind, v, p in unique(target.normal):
        for other, w, q in old:
            if kind != other or p.heading != q.heading:
                continue
            title = p.title if p.title == q.title else ""
            common = set(words(p.body)) & set(words(q.body))
            if not p.heading and (not title or not common):
                continue
            if kind == 0 and v.split("-")[0] != w.split("-")[0]:
                continue
            if kind == 2:
                cat_v, cat_w = _kind2_category(v), _kind2_category(w)
                if cat_v == cat_w:
                    pass
                elif (
                    "schedule" in (cat_v, cat_w)
                    and p.heading
                    and _sentence_subject(p.body, v)
                    and _sentence_subject(p.body, v) == _sentence_subject(q.body, w)
                ):
                    pass
                else:
                    continue
            if kind == 3 and (p.body.split()[0] != q.body.split()[0] or len(v) > 40):
                continue
            if (
                kind == 1
                and (v.split()[0] in ("월", "연간", "1박", "회당") or w.split()[0] in ("월", "연간", "1박", "회당"))
                and v.split()[0] != w.split()[0]
            ):
                continue
            shared = _shared_topic(title, p.heading, p.body)
            exclusive = _exclusive_words(p, q, shared)
            return v, w, replace(p, exclusive=exclusive), shared
    raise LocalError("ambiguous_version_pair")


def extract_exploratory(target, index):
    """Extract marker-backed values if possible, or body-only context for exploratory natural questions.

    Returns (normal_marker, protected_marker, part, anchor, suite_eligible).
    """
    try:
        marker, other, part, anchor = extract(target, index)
        return marker, other, part, anchor, True
    except LocalError as exc:
        if str(exc) not in ("no_unique_marker", "ambiguous_version_pair"):
            raise
    parts, _, errors = index
    if target.normal not in parts:
        raise LocalError(errors.get(target.normal, "invalid_body"))
    if target.family == "F1":
        p = parts[target.normal][0]
        return None, None, p, p.heading, False
    if target.focus not in parts:
        raise LocalError(errors.get(target.focus, "invalid_body"))
    for p in parts[target.normal]:
        for q in parts[target.focus]:
            if p.heading != q.heading:
                continue
            title = p.title if p.title == q.title else ""
            common = set(words(p.body)) & set(words(q.body))
            if not p.heading and (not title or not common):
                continue
            shared = _shared_topic(title, p.heading, p.body)
            exclusive = _exclusive_words(p, q, shared)
            return None, None, replace(p, exclusive=exclusive), shared, False
    raise LocalError("ambiguous_version_pair")
