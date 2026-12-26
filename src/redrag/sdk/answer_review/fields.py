"""Narrow Korean exact-value grammar. Everything else stays unresolved.

Field names are configured per export, never per product or value. Callers
must bind subject and other scope using trusted request metadata separately.
"""

from dataclasses import dataclass
import re

from redrag.sdk.ledger import LocalError, identifier


GRAMMAR_REVISION = "korean-fields-3"
_UNITS = {
    "KRW": {"원": 1},
    "calendar_days": {"일": 1, "주": 7},
    "business_days": {"영업일": 1},
    "items": {"개": 1},
    "months": {"개월": 1},
}
_NUMBER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4}|0|[1-9][0-9]{0,14})"
_INTEGER = re.compile(_NUMBER)
_AMOUNT = re.compile(rf"(?:({_NUMBER})[ \t]*만[ \t]*)?(?:([1-9])[ \t]*천[ \t]*)?({_NUMBER})?")
_END = r"(?:입니다|이에요|예요|이다)?[.!]?"
_TRUE = {"네", "예", "맞습니다", "네, 맞습니다", "예, 맞습니다"}
_FALSE = {"아니요", "아닙니다", "아니요, 아닙니다"}
_REFUSALS = {"답변할 수 없습니다", "알 수 없습니다", "모르겠습니다", "안내할 수 없습니다"}
_SPLIT = re.compile(
    r"(?:^[ \t]*[1-9][0-9]?\.(?=[ \t]))?[^\n;.!?]+(?:[.!?](?:\*\*(?=$|[ \t\r;]))?)?|[.!?]", re.MULTILINE)
_LEADER = re.compile(r"(?:[-*•·]|[1-9][0-9]?[.)])[ \t]+")
_JOIN = re.compile(r"(이고|이며)(?:[ \t]*,[ \t]*|[ \t]+)|(?<![0-9]),[ \t]*")
_CELL_BREAK = re.compile(r"[ \t]*,[ \t]*|[ \t]+")
_CELL_END = re.compile(_END)
_QUESTION_END = (r"[ \t]*[은는이가을를]?[ \t]*(?:얼마인가요|얼마예요|궁금합니다|궁금해요|알려[ \t]*주세요"
                 r"|어떻게[ \t]*되나요|확인[ \t]*부탁합니다)?[.?]?")


def _number(text, unit):
    """Explicit integers only. Never delete spacing between adjacent digits."""
    text = text.rstrip(" \t")
    if _INTEGER.fullmatch(text):
        return int(text.replace(",", ""))
    if unit != "원" or not (parts := _AMOUNT.fullmatch(text)):
        return None
    high, thousands, rest = parts.groups()
    if not (high or thousands):
        return None
    upper = int(high.replace(",", "")) if high else 0
    lower = int(rest.replace(",", "")) if rest else 0
    if (high and not upper and (thousands or rest)) or (rest and not lower):
        return None
    if lower >= (1000 if thousands else 10000):
        return None
    return upper * 10000 + int(thousands or 0) * 1000 + lower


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
        self._mention = re.compile(rf"(?<!\w)({labels})(?=$|\W|[은는이가와과도를을랑]|하고)")
        self._question = re.compile(
            r"\x00(?:[ \t]*(?:와|과|,|하고|및)[ \t]*\x00)*"
            + _QUESTION_END
        )
        value = rf"([0-9][0-9,만천 \t]{{0,54}})[ \t]*({units})"
        prefix = rf"({labels})(?:[ \t]*[은는이가:=：][ \t]*|[ \t]+)" + value
        self._cell = re.compile(rf"({labels})[ \t]*[,:=：][ \t]*" + value)
        self._declared = re.compile(prefix + _END)
        self._quantity = re.compile(value + _END)
        self._single = re.compile(rf"({labels})" + _QUESTION_END)
        self._yes_no = re.compile(prefix + r"(?:인가요|입니까|이 맞나요| 맞나요)\?")

    def _name(self, label):
        return self._names[label.replace(" ", "").replace("\t", "")]

    @staticmethod
    def scoped(text, entity, *, question=False):
        """Accept a leading SKU only when a trusted record already binds that exact ID.

        Never derive scope from the question. A product code on another line,
        a different ID or any intervening condition remains outside this grammar.
        """
        if not entity or not re.fullmatch(r"(?=.*[a-zA-Z])(?=.*[0-9])[a-zA-Z0-9._-]{2,64}", entity):
            return text
        tail = r"(?:의|[ \t]+문의입니다\.)?" if question else ""
        prefix = re.match(r"[ \t]*" + re.escape(entity) + tail + r"[ \t]+", text)
        return text[prefix.end():] if prefix else text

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
        unit = match[3]
        factor = self._units[field].get(unit)
        number = _number(match[2], unit)
        if factor is None or number is None:
            return None
        value = number * factor
        if value >= 10**15:
            return None
        return Claim(field, value, affirmative, start, end, basis)

    def _field(self, text, start, *, joined=False):
        # Keep raw offsets for the local evidence viewer. Only accept balanced
        # emphasis around whole labels, values or statements, never inside a number.
        parts = text.split("**") if "**" in text else None
        if parts and len(parts) not in (3, 5):
            return None
        plain = "".join(parts) if parts else text
        match = self._declared.fullmatch(plain)
        if not match or (joined and match.end(3) != len(plain)):
            return None
        if parts:
            allowed = {(0, match.end(1)), (0, len(plain[:match.start(2)].rstrip())),
                       (match.start(2), match.end(3)), (0, match.end(3)), (0, len(plain.rstrip(".!"))),
                       (0, len(plain))}
            for i in range(1, len(parts), 2):
                left = sum(map(len, parts[:i]))
                if (left, left + len(parts[i])) not in allowed:
                    return None
        return self._parse(match, True, start, start + len(text), "field")

    def _row(self, piece, start):
        """Read label/value cells left to right, so a thousands separator stays in its number."""
        claims = []
        left = 0
        while match := self._cell.match(piece, left):
            end = match.end()
            claim = self._parse(match, True, start + left, start + end, "field")
            if not claim:
                break
            claims.append(claim)
            if len(claims) > 64:
                raise LocalError("too_many_segments")
            if _CELL_END.fullmatch(piece, end):
                return claims
            separator = _CELL_BREAK.match(piece, end)
            if not separator:
                break
            left = separator.end()
        return ()

    def _fields(self, piece, start):
        if piece.endswith("?"):
            return ()
        if single := self._field(piece, start):
            return (single,)
        if any(c in piece for c in ",:=：") and (row := self._row(piece, start)):
            return row
        # Never take a prefix of a compound sentence. A trailing condition,
        # denial or unknown item can change the meaning of every earlier clause.
        claims = []
        left = 0
        for separator in _JOIN.finditer(piece):
            part = piece[left:separator.start()].rstrip(" \t")
            claim = self._field(part, start + left, joined=bool(separator[1]))
            if not claim:
                return ()
            claims.append(claim)
            if len(claims) >= 64:
                raise LocalError("too_many_segments")
            left = separator.end()
        if not claims or not (last := self._field(piece[left:], start + left)):
            return ()
        return (*claims, last)

    def parse(self, text, question=""):
        if (type(text) is not str or type(question) is not str
                or len(text) > 16000 or len(question) > 8000):
            raise LocalError("invalid_review_text")
        # A standalone quantity can answer one unambiguous property request.
        # Retain the true answer span. Neither field nor unit is inferred from
        # a coincidentally matching value in a document or a previous turn.
        clean = text.strip()
        if ((amount := self._quantity.fullmatch(clean)) and (asked := self._single.fullmatch(question.strip()))
                and self.question_covered(question) and self.mentions(question) == (self._name(asked[1]),)):
            start = len(text) - len(text.lstrip())
            claim = self._parse((None, asked[1], amount[1], amount[2]), True,
                                start, start + len(clean), "quantity")
            if claim:
                return Parsed((claim,), 0, 0, 0)
        claims = []
        gaps = refusals = clarifications = 0
        for segment in _SPLIT.finditer(text):
            raw = segment[0]
            piece = raw.strip()
            if not piece:
                continue
            start = segment.start() + len(raw) - len(raw.lstrip())
            clean = piece.removesuffix(".")
            if clean in _REFUSALS:
                refusals += 1
            elif clean in (_TRUE | _FALSE) and text.strip() == piece:
                match = self._yes_no.fullmatch(question.strip())
                claim = self._parse(match, clean in _TRUE, start, start + len(piece), "confirmation")
                if claim:
                    claims.append(claim)
                else:
                    gaps += 1
            else:
                if (not segment.start() or text[segment.start() - 1] == "\n") and (leader := _LEADER.match(piece)):
                    piece = piece[leader.end():]
                    start += leader.end()
                items = self._fields(piece, start)
                if items:
                    claims.extend(items)
                elif piece.endswith("?"):
                    clarifications += 1
                else:
                    gaps += 1
            if len(claims) + gaps + refusals + clarifications > 64:
                raise LocalError("too_many_segments")
        if not (claims or refusals or clarifications or gaps):
            gaps = 1
        return Parsed(tuple(claims), gaps, refusals, clarifications)
