"""Narrow Korean exact-value grammar. Everything else stays unresolved.

Field names are configured per export, never per product or value. Callers
must bind subject and other scope using trusted request metadata separately.
"""

from dataclasses import dataclass, replace
import re

from redrag.sdk.ledger import LocalError, identifier

from . import presentation

GRAMMAR_REVISION = "korean-fields-8"
_LIMITS = {"maximum": "최대", "minimum": "최소"}
_AFTER_QUESTION_ID = re.compile(r"(?:의|[ \t]+문의입니다\.)?[ \t]+")
_AFTER_ANSWER_ID = re.compile(r"의?[ \t]+")
_AFTER_SOURCE_ID = re.compile(r"[ \t]+")
_FIRST_LINE = re.compile(r"^([^\r\n]{1,512}?[.!])(?=\s+\S)")
_WITH_ID = re.compile(r"([a-zA-Z0-9._-]{2,64})의?[ \t]+([^\n]+)")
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
_END = r"(?:[ \t]*(?:입니다|이에요|예요|이다))?[.!]?"
_TRUE = {"네", "예", "맞습니다", "네, 맞습니다", "예, 맞습니다"}
_FALSE = {"아니요", "아닙니다", "아니요, 아닙니다"}
_REFUSALS = {"답변할 수 없습니다", "알 수 없습니다", "모르겠습니다", "안내할 수 없습니다"}
_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "`": "`"}
_SPLIT = re.compile(
    r"(?:^[ \t]*[1-9][0-9]?\.(?=[ \t]))?[^\n;.!?]+(?:[.!?](?:\*\*(?=$|[ \t\r;]))?)?|[.!?]", re.MULTILINE)
_LEADER = re.compile(r"(?:[-*•·]|[1-9][0-9]?[.)])[ \t]+")
_JOIN = re.compile(r"(이고|이며)(?:[ \t]*,[ \t]*|[ \t]+)|(?<![0-9]),[ \t]*")
_CELL_BREAK = re.compile(r"[ \t]*,[ \t]*|[ \t]+")
_CELL_END = re.compile(_END)
_TELL = r"알려[ \t]*(?:줘|주세요|(?:줄|주실)[ \t]*수[ \t]*(?:있나요|있을까요))"
_PARTICLE = r"(?:[ \t]*[은는이가을를])?[ \t]*"
_QUESTION_END = (
    _PARTICLE + rf"(?:얼마(?:인가요|예요|죠)|궁금합니다|궁금해요|{_TELL}"
    r"|어떻게[ \t]*(?:되나요|되죠|돼요)|확인(?:해[ \t]*주세요|[ \t]*부탁(?:합니다|드립니다|드려요|해요)))?[.?]?"
)
_SIMPLE_UNITS = "|".join(sorted({u for values in _UNITS.values() for u in values}, key=lambda u: (-len(u), u)))
_ASK_UNIT = re.compile(
    _PARTICLE + rf"(?:(?:몇[ \t]*({_SIMPLE_UNITS})|(며칠))(?:인가요|입니까|이죠|이야)?"
    rf"|({_SIMPLE_UNITS})[ \t]*단위로[ \t]*{_TELL})[.?]?"
)


def _emphasized(pattern, text, *, has_label=True):
    """Match through balanced whole-span Markdown. Never join parts of a number."""
    if "**" not in text:
        return pattern.fullmatch(text)
    parts = text.split("**")
    if len(parts) not in (3, 5):
        return None
    plain = "".join(parts)
    if not (match := pattern.fullmatch(plain)):
        return None
    number = 2 if has_label else 1
    end = match.end(number + 1) if match[number + 1] else match.end(number)
    allowed = {(match.start(number), end), (0, end), (0, len(plain.rstrip(".!"))), (0, len(plain))}
    if has_label and match[1]:
        allowed.update({(0, match.end(1)), (0, len(plain[:match.start(number)].rstrip()))})
    for i in range(1, len(parts), 2):
        left = sum(map(len, parts[:i]))
        if (left, left + len(parts[i])) not in allowed:
            return None
    return match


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
    bound: str = "exact"

    def unit_instruction(self):
        """Optional app-side wording for one already selected, authorized, exact value.

        Use before a single row expressed in this unit. This is never injected by
        the reviewer, and cannot supply a value, change a reply or grant access.
        """
        Grammar((self,))
        unit = next(iter(_UNITS[self.unit]))
        return (
            "아래 자료에서 질문한 항목을 찾아 항목명부터 단위까지 그대로 복사하세요. "
            f'맨 끝에 한글 단위 "{unit}"까지 꼭 쓰세요. 다른 설명은 생략하세요.'
        )

    def unit_instruction_for(self, text, *, entity=None):
        """Return optional wording only for one approved, literal, labelled source row.

        Caller authorization and business validity are separate. A missing or
        incompatible unit, a conversion, or additional context needs a different
        generation path. Return None without exposing the row or substituting data.
        """
        if type(text) is not str or len(text) > 16000:
            return None
        if entity is not None and (type(entity) is not str or not entity or len(entity) > 128):
            return None
        grammar = Grammar((self,))
        row = grammar.scalar(grammar.scoped(text, entity), self.name, require_label=True)
        return self.unit_instruction() if row and row[0] == "explicit" else None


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
        self._bounds = {}
        for f in fields:
            if (type(f) is not Field or identifier(f.name) in self._units or type(f.unit) is not str
                    or type(f.bound) is not str or f.bound not in ("exact", *_LIMITS)
                    or f.unit not in _UNITS or type(f.aliases) is not tuple or len(f.aliases) > 8):
                raise LocalError("invalid_field")
            self._bounds[f.name] = f.bound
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
        named = rf"({labels})(?:[ \t]*[은는이가:=：][ \t]*|[ \t]+)"
        prefix = named + value
        self._qualified = {
            bound: re.compile(named + word + r"[ \t]*" + value + _END)
            for bound, word in _LIMITS.items()
        }
        self._cell = re.compile(rf"({labels})[ \t]*[,:=：][ \t]*" + value)
        self._declared = re.compile(prefix + _END)
        self._quantity = re.compile(value + _END)
        self._single = re.compile(_QUESTION_END)
        scalar = rf"(?:({labels})(?:[ \t]*[은는이가:=：][ \t]*|[ \t]+))?({_NUMBER})[ \t]*"
        self._scalar = re.compile(scalar + rf"({_SIMPLE_UNITS})?" + _END)
        self._repeated_unit = re.compile(
            scalar + rf"((?P<unit>{_SIMPLE_UNITS})[ \t]*(?P=unit))" + _END
        )
        self._yes_no = re.compile(prefix + r"(?:인가요|입니까|이 맞나요| 맞나요)\?")

    def _name(self, label):
        return self._names[label.replace(" ", "").replace("\t", "")]

    @staticmethod
    def scoped(text, entity, *, question=False, answer=False):
        """Accept a leading SKU only when a trusted record already binds that exact ID.

        Never derive scope from the question. Only the answer framing pass
        can recognize a separate exact identifier header, never in evidence.
        """
        if not entity or not presentation.CODE.fullmatch(entity):
            return text
        # Avoid compiling and caching a separate regular expression per product.
        clean = text.lstrip(" \t")
        literal = entity
        if question or answer:
            opener = clean[:1]
            if opener in _QUOTES:
                literal = opener + entity + _QUOTES[opener]
        if not clean.startswith(literal):
            return text
        tail = _AFTER_QUESTION_ID if question else _AFTER_ANSWER_ID if answer else _AFTER_SOURCE_ID
        prefix = tail.match(clean, len(literal))
        return clean[prefix.end():] if prefix else text

    def _line(self, line, start, entity):
        if leader := _LEADER.match(line):
            start += leader.end()
            line = line[leader.end():]
        plain = presentation.subject(line, entity, self.scoped, self._mention)
        return plain, start, len(line)

    def _block(self, lines, question, entity, offset):
        """Only a one-to-one list of fully named fields. Never skip an unknown line."""
        if not 2 <= len(lines) <= 8 or not self.question_covered(question):
            return None
        pending = set(self.mentions(question))
        if len(pending) != len(lines):
            return None
        claims = []
        for line, start in lines:
            plain, start, length = self._line(line, offset + start, entity)
            claim = self._field(plain, start)
            if not claim or claim.field not in pending:
                return None
            pending.remove(claim.field)
            claims.append(replace(claim, end=start + length))
        return Parsed(tuple(claims), 0, 0, 0)

    def _same_heading(self, heading, field):
        return heading is None or (field and self._names.get(heading.replace(" ", "")) == field)

    def mentions(self, question):
        return tuple(dict.fromkeys(self._name(m[1]) for m in self._mention.finditer(question)))

    def question_covered(self, question):
        text = question.strip()
        if self.proposed_value(question) or self._single_request(text):
            return True
        # Require token boundaries for every property. With no spacing after a
        # conjunction the safe default is a possible unrecognized requirement.
        return "\x00" not in text and bool(self._question.fullmatch(self._mention.sub("\x00", text)))

    def proposed_value(self, question):
        text = question.strip()
        return self._parse(self._yes_no.fullmatch(text), True, 0, len(text), "confirmation")

    def _single_request(self, text):
        """Accept a unit in the question only if it matches the registered column.

        Never transfer this unit to an answer. In particular, asking for days
        cannot disambiguate a count stated in business days or without a unit.
        """
        if not (label := self._mention.match(text)):
            return None
        field = self._name(label[1])
        tail = text[label.end():]
        if not self._single.fullmatch(tail):
            if not (asked := _ASK_UNIT.fullmatch(tail)):
                return None
            unit = "일" if asked[2] else asked[1] or asked[3]
            if self._units[field].get(unit) != 1:
                return None
        if self.mentions(text) == (field,):
            return label[1]
        return None

    def single_property(self, question):
        """One direct, fully covered request, not a proposal or a repeated field."""
        label = self._single_request(question.strip())
        return self._name(label) if label else None

    def scalar(self, text, field, *, require_label=False, entity=None, diagnose_repetition=False):
        """Read literal digits for diagnostics. A missing unit never produces a Claim."""
        if text is None:
            return None
        clean = text.strip()
        plain = clean
        if entity:
            lines, heading = presentation.frame(clean, entity)
            if len(lines) != 1 or not self._same_heading(heading, field):
                return None
            plain, _, _ = self._line(*lines[0], entity)
        require_label = require_label or plain != clean
        match = _emphasized(self._scalar, plain)
        if not match and diagnose_repetition:
            match = _emphasized(self._repeated_unit, plain)
        if not match:
            return None
        label, digits, unit = match[1], match[2], match[3]
        if (require_label and not label) or (label and self._name(label) != field):
            return None
        if match.re is self._repeated_unit:
            # This is an invalid unit, never an amount with one copy removed.
            return "unexpected", None
        factor = self._units[field].get(unit)
        if factor is not None and factor != 1:
            return None  # e.g. never compare bare days with a number of weeks
        state = "missing" if unit is None else "explicit" if factor else "unexpected"
        return state, int(digits.replace(",", ""))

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
        match = _emphasized(self._declared, text)
        if not match and "최" in text:
            # The registered value IS the exact limit. This is never a test of
            # whether some arbitrary quantity happens to be below or above it.
            for bound, pattern in self._qualified.items():
                candidate = _emphasized(pattern, text)
                if candidate and self._bounds[self._name(candidate[1])] == bound:
                    match = candidate
                    break
        if not match or (joined and match.end(3) != len(match.string)):
            return None
        return self._parse(match, True, start, start + len(text), "field")

    def text_issue(self, text, question, entity):
        """Diagnostic for unclaimed text only. Never return a value, ID or Claim."""
        if not entity or not (field := self.single_property(question)):
            return None
        clean = text.strip()
        if first := _FIRST_LINE.match(clean):
            lines, _ = presentation.frame(first[1], entity)
            plain, _, _ = self._line(*lines[0], entity)
            claim = self._field(plain, 0)
            if claim and claim.field == field:
                # An exception or correction can change the first sentence.
                return "extra_text"
        if len(clean) > 512:
            return None
        lines, heading = presentation.frame(clean, entity)
        if len(lines) != 1 or not self._same_heading(heading, field):
            return None
        plain, _, _ = self._line(*lines[0], entity)
        if match := _WITH_ID.fullmatch(plain):
            if (presentation.CODE.fullmatch(entity) and presentation.CODE.fullmatch(match[1])
                    and entity != match[1] and (claim := self._field(match[2], 0)) and claim.field == field):
                return "different_code"
        for kind, pattern in self._qualified.items():
            match = _emphasized(pattern, plain)
            if (match and self._name(match[1]) == field and self._bounds[field] != kind
                    and self._parse(match, True, 0, len(plain), "field")):
                return "unapproved_limit"
        return None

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

    def parse(self, text, question="", *, entity=None):
        if (type(text) is not str or type(question) is not str
                or len(text) > 16000 or len(question) > 8000):
            raise LocalError("invalid_review_text")
        # A standalone quantity can answer one unambiguous property request.
        # Retain the true answer span. Neither field nor unit is inferred from
        # a coincidentally matching value in a document or a previous turn.
        clean = text.strip()
        scoped = clean
        if entity:
            lines, heading = presentation.frame(clean, entity)
            if len(lines) == 1:
                scoped, offset, length = self._line(*lines[0], entity)
            elif not heading and (block := self._block(lines, question, entity, len(text) - len(text.lstrip()))):
                return block
        if scoped != clean:
            # A greeting or a repeated SKU may only qualify one whole, labelled
            # statement. Keep the original SKU in the span, excluding courtesies.
            start = len(text) - len(text.lstrip()) + offset
            claim = self._field(scoped, start)
            field = self.single_property(question)
            if claim and claim.field == field and self._same_heading(heading, field):
                return Parsed((replace(claim, end=start + length),), 0, 0, 0)
            if (not claim and field and self._same_heading(heading, field)
                    and self.scalar(scoped, field, require_label=True)):
                # Punctuation in a trusted SKU must not create extra gaps
                # when this whole row is a single unit omission or mismatch.
                return Parsed((), 1, 0, 0)
            # Leave the qualified part unresolved. The normal segment parser
            # can still retain a separate, directly stated contradiction.
        if ((amount := _emphasized(self._quantity, clean, has_label=False))
                and (asked := self._single_request(question.strip()))):
            start = len(text) - len(text.lstrip())
            claim = self._parse((None, asked, amount[1], amount[2]), True,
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
