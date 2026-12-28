"""Whole-answer presentation rules. Never remove a sentence from source evidence.

Accept at most one introduction and one closing around a single labelled body.
The caller must still verify the request, field, value, unit and entity.
"""

import re

CODE = re.compile(r"(?=.*[a-zA-Z])(?=.*[0-9])[a-zA-Z0-9._-]{2,64}")
_GREETING = re.compile(r"(?:물론입니다[.!]|안녕하세요[.!,]|네,|예,)[ \t]+")
_THANKS = re.compile(r"(?<=[.!])[ \t]+(?:(?:확인|문의)해 주셔서 )?감사합니다[.!]$")
_HELP = (
    r"(?:(?:추가 )?문의[ ]?사항|(?:(?:더|추가로) )?궁금한 점)이 (?:있으시면|있으면) "
    r"(?:언제든지 )?(?:알려|말씀해|문의해)[ ]?주세요[.!](?: 😊)?"
)
_HELP_LINE = re.compile(_HELP)
_HELP_SUFFIX = re.compile(r"(?<=[.!])[ \t]+" + _HELP + r"$")
_INTRO = re.compile(
    r"안녕하세요[!,] ([A-Za-z0-9._-]{2,64})(?: 관련 문의 감사합니다|에 대한 문의 감사합니다"
    r"| 문의에 대해 답변 드립니다)[.!]"
)
_TITLE = re.compile(
    r"(?:아래는|다음은) (?:(?:해당|이) (?:상품|제품|물품)의 )?"
    r"(?P<label>[가-힣a-zA-Z0-9 ][가-힣a-zA-Z0-9 ]{0,79}?)(?:에 대한 (?:안내|정보))?입니다[.!]"
)
_HEADER = re.compile(
    r"(?:[-*•] )?(?:\*\*(?:상품명|상품 코드|제품 코드)\*\*|상품명|상품 코드|제품 코드)[ \t]*[:：][ \t]*(\S+)"
)
_GENERIC = re.compile(r"(?:(?:해당|이) (?:제품|물품|상품)의|(?:제품|물품|상품)의)[ \t]+")
_NEUTRAL = {
    "아래는 관련 정보입니다.",
    "다음은 관련 정보입니다.",
    "안내드립니다.",
    "문의해 주셔서 감사합니다.",
    "안녕하세요!",
    "안녕하세요.",
    "물론입니다.",
}
_ENDING = re.compile(
    r"(?:(?:(?:확인|문의)해 주셔서 )?감사합니다"
    r"|(?:필요하시면|필요하신다면|자세한 내용이 필요하시면) "
    r"(?:(?:추가|추가로) (?:도움|안내|정보)(?:을|를|도) (?:제공해 )?드릴 수 있습니다"
    r"|추가 문의사항도 알려[ ]?주세요"
    r"|(?:언제든지 )?문의해 주세요)"
    r"|(?:추가로 )?궁금한 점이 있으면 (?:언제든지 )?문의해 주세요)[.!]"
)


def frame(text, entity):
    """Return contiguous original lines, their offsets and any named heading."""
    if "\n" not in text:
        greeting = _GREETING.match(text)
        thanks = _THANKS.search(text) or (_HELP_SUFFIX.search(text) if "주세요" in text else None)
        start = greeting.end() if greeting else 0
        end = thanks.start() if thanks else len(text)
        return [(text[start:end], start)], None
    if len(text) > 2048 or text.count("\n") > 21:
        return [(text, 0)], None

    lines = []
    for match in re.finditer(r"[^\n]+", text):
        raw = match[0]
        if value := raw.strip(" \t\r"):
            lines.append((value, match.start() + len(raw) - len(raw.lstrip(" \t\r"))))
    if not 2 <= len(lines) <= 11:
        return [(text, 0)], None
    label = None
    if (
        lines[0][0] in _NEUTRAL
        or (intro := _INTRO.fullmatch(lines[0][0]))
        and intro[1] == entity
        and CODE.fullmatch(entity)
    ):
        lines.pop(0)
    elif title := _TITLE.fullmatch(lines[0][0]):
        label = title["label"]
        lines.pop(0)
    if (
        len(lines) > 2
        and lines[-1][0] in ("감사합니다.", "감사합니다!")
        and _HELP_LINE.fullmatch(lines[-2][0])
    ):
        lines.pop()
    if len(lines) > 1 and (_ENDING.fullmatch(lines[-1][0]) or _HELP_LINE.fullmatch(lines[-1][0])):
        lines.pop()
    if len(lines) >= 2 and CODE.fullmatch(entity) and (header := _HEADER.fullmatch(lines[0][0])):
        if header[1] != entity:
            return [(text, 0)], None
        lines.pop(0)
    return lines, label


def subject(text, entity, scoped, mention):
    """Allow a repeated exact ID inside a whole bold span. Never translate an ID."""
    plain = scoped(text, entity, answer=True)
    if plain == text and text.startswith("**"):
        inner = scoped(text[2:], entity, answer=True)
        if inner != text[2:]:
            plain = "**" + inner
    if (
        (plain != text or plain.startswith(("해당 ", "이 ")))
        and not mention.match(plain)
        and (match := _GENERIC.match(plain))
    ):
        return plain[match.end() :]
    return plain
