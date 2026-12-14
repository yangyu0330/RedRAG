"""Shared display helpers for the SDK workflow."""

from html import escape
from redrag.sdk.policy import PERMISSIONS


_PERMISSIONS = dict(zip(PERMISSIONS, ("전달과 AI 사용 허용", "전달만 허용", "둘 다 금지")))


def _snippet(source):
    return f"""<div class="sdk-code"><button type="button" data-sdk-copy>복사</button>
    <pre><code>{escape(source)}</code></pre></div>"""


def _steps(stage):
    return '<ol class="sdk-steps" aria-label="시작 순서">' + "".join(
        f'<li{" aria-current=step" if i == stage else ""}><span>{i}</span>{name}</li>'
        for i, name in enumerate(("앱 연결", "검사 기준", "첫 검사", "결과와 수정", "재검사"), start=1)
    ) + "</ol>"
