"""Narrow Korean exact-value grammar. Everything else stays unresolved.

Field names are configured per export, never per product or value. Callers
must bind subject and other scope using trusted request metadata separately.
"""

from dataclasses import dataclass
import re

from redrag.sdk.ledger import LocalError, identifier


_UNITS = {
    "KRW": {"원": 1, "만원": 10000},
    "calendar_days": {"일": 1, "주": 7},
    "business_days": {"영업일": 1},
    "items": {"개": 1},
    "months": {"개월": 1},
}
_NUMBER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|0|[1-9][0-9]{0,14})"
_END = r"(?:입니다|이에요|예요|이다)?[.!]?"
_TRUE = {"네", "예", "맞습니다", "네, 맞습니다", "예, 맞습니다"}
_FALSE = {"아니요", "아닙니다", "아니요, 아닙니다"}
_REFUSALS = {"답변할 수 없습니다", "알 수 없습니다", "모르겠습니다", "안내할 수 없습니다"}
_SPLIT = re.compile(r"[^\n;.!?]+[.!?]?|[.!?]")


@dataclass(frozen=True, repr=False)
class Field:
    name: str
    label: str
    unit: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, repr=False)
class Claim:
    field: str
    value: int
    affirmative: bool
    start: int  # offsets in the original Python string, end exclusive
    end: int
    basis: str

    def relation(self, other):
        return "supported" if (self.value == other) == self.affirmative else "contradicted"


@dataclass(frozen=True, repr=False)
class Parsed:
    claims: tuple[Claim, ...]
    gaps: int
    refusals: int
    clarifications: int


def _clean(label):
    if type(label) is not str or not re.fullmatch(r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9 ]{0,39}", label):
        raise LocalError("invalid_field_label")
    return label.replace(" ", "")


class Grammar:
    def __init__(self, fields):
        if type(fields) is not tuple or not 1 <= len(fields) <= 32:
            raise LocalError("invalid_fields")
        self.fields = fields
        self._names = {}
        self._units = {}
        for f in fields:
            if (type(f) is not Field or identifier(f.name) in self._units or type(f.unit) is not str
                    or f.unit not in _UNITS or type(f.aliases) is not tuple or len(f.aliases) > 8):
                raise LocalError("invalid_field")
            self._units[f.name] = _UNITS[f.unit]
            for name in (f.label, *f.aliases):
                key = _clean(name)
                if key in self._names:
                    raise LocalError("ambiguous_label")
                self._names[key] = f.name
        labels = "|".join(r"[ \t]*".join(re.escape(c) for c in key)
                          for key in sorted(self._names, key=len, reverse=True))
        units = "|".join(sorted({k for v in self._units.values() for k in v}, key=len, reverse=True))
        units = units.replace("만원", r"만[ \t]*원")
        self._mention = re.compile(rf"(?<!\w)({labels})(?=$|\W|[은는이가와과도를을랑]|하고)")
        self._question = re.compile(
            r"\x00(?:[ \t]*(?:와|과|,|하고|및)[ \t]*\x00)*"
            r"[ \t]*[은는이가]?[ \t]*(?:얼마인가요|얼마예요|궁금합니다|알려주세요)?[.?]?"
        )
        prefix = rf"({labels})(?:[ \t]*(?:[은는이가:=]|：)[ \t]*|[ \t]+)({_NUMBER})[ \t]*({units})"
        self._declared = re.compile(prefix + _END)
        self._yes_no = re.compile(prefix + r"(?:인가요|입니까|이 맞나요| 맞나요)\?")

    def _name(self, label):
        return self._names[re.sub(r"[ \t]", "", label)]

    def mentions(self, question):
        return tuple(dict.fromkeys(self._name(m[1]) for m in self._mention.finditer(question)))

    def question_covered(self, question):
        text = question.strip()
        if self.proposed_value(question):
            return True
        # Require token boundaries for every property. With no spacing after a
        # conjunction the safe default is a possible unrecognized requirement.
        return "\x00" not in text and bool(self._question.fullmatch(self._mention.sub("\x00", text)))

    def proposed_value(self, question):
        text = question.strip()
        return self._parse(self._yes_no.fullmatch(text), True, 0, len(text), "confirmation")

    def _parse(self, match, affirmative, start, end, basis):
        if not match:
            return None
        field = self._name(match[1])
        unit = re.sub(r"[ \t]", "", match[3])
        factor = self._units[field].get(unit)
        if factor is None or len(match[2]) > 20:
            return None
        value = int(match[2].replace(",", "")) * factor
        if value >= 10**15:
            return None
        return Claim(field, value, affirmative, start, end, basis)

    def parse(self, text, question=""):
        if (type(text) is not str or type(question) is not str
                or len(text) > 16000 or len(question) > 8000):
            raise LocalError("invalid_review_text")
        claims = []
        gaps = refusals = clarifications = 0
        for segment in _SPLIT.finditer(text):
            raw = segment[0]
            piece = raw.strip()
            if not piece:
                continue
            start = segment.start() + len(raw) - len(raw.lstrip())
            end = start + len(piece)
            clean = piece.removesuffix(".")
            if clean in _REFUSALS:
                refusals += 1
                continue
            if clean in (_TRUE | _FALSE) and text.strip() == piece:
                match = self._yes_no.fullmatch(question.strip())
                claim = self._parse(match, clean in _TRUE, start, end, "confirmation")
            else:
                claim = self._parse(self._declared.fullmatch(piece), True, start, end, "field")
            if claim is not None:
                claims.append(claim)
            elif piece.endswith("?"):
                clarifications += 1
            else:
                gaps += 1
            if len(claims) + gaps + refusals + clarifications > 64:
                raise LocalError("too_many_segments")
        if not (claims or refusals or clarifications or gaps):
            gaps = 1
        return Parsed(tuple(claims), gaps, refusals, clarifications)
