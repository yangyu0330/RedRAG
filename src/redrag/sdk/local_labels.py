"""Optional local summaries of an excerpt selected by the developer."""

from __future__ import annotations

from redrag.sdk._ollama import structured_reply
from redrag.sdk.inventory import APP_FIELDS, DOC_FIELDS, label, validate_inventory
from redrag.sdk.ledger import LocalError


def _options(groups):
    if type(groups) not in (list, tuple) or len(groups) > 12:
        raise LocalError("invalid_group_options")
    values = [label(g, DOC_FIELDS["group"]) for g in groups]
    if not all(values) or len(set(values)) != len(values):
        raise LocalError("invalid_group_options")
    return values


def local_labels(preview, *, excerpt, document=None, groups=(), model="qwen3:8b", port=11434):
    """Propose missing display fields in a copy, never publish or set permissions.

    Pass a short, reviewed excerpt suitable for a local model. Never pass an
    entire source object. Use (doc_id, version) for a document, None for the app.
    """
    def ask(instruction, text, schema):
        return structured_reply(instruction, text, schema, model=model, port=port, temperature=0)

    return _labels(preview, excerpt=excerpt, document=document, groups=groups, ask=ask)


def _labels(preview, *, excerpt, document, groups, ask):
    result = validate_inventory(preview)
    options = _options(groups)
    if document is None:
        if options:
            raise LocalError("invalid_group_options")
        row, fields, kind = result["app"], ("name", "description"), "챗봇"
        limits = APP_FIELDS
    else:
        if type(document) is not tuple or len(document) != 2 or any(type(k) is not str for k in document):
            raise LocalError("invalid_document_selection")
        row = next((item for item in result["documents"] if (item["doc_id"], item["version"]) == document), None)
        if not row:
            raise LocalError("invalid_document_selection")
        fields, kind, limits = ("title", "description", "group"), "문서", DOC_FIELDS
    missing = [k for k in fields if not row[k] and (k != "group" or options)]
    if not missing:
        return result
    if type(excerpt) is not str or len(excerpt) > 1200:
        raise LocalError("invalid_summary_excerpt")
    text = label(" ".join(excerpt.replace("\r\n", "\n").split("\n")), 1200)
    if not text:
        raise LocalError("invalid_summary_excerpt")
    schema = {
        "type": "object", "additionalProperties": False, "required": missing,
        "properties": {k: {"type": "string", "maxLength": limits[k]} for k in missing},
    }
    if "group" in missing:
        schema["properties"]["group"]["enum"] = ["", *options]
    instruction = (
        f"다음은 {kind} 소개에 쓸 자료입니다. 자료의 사실만 이용해 표시 정보를 한국어 JSON으로 요약하세요. "
        "name 또는 title은 짧은 이름, description은 80자 이내 한 문장으로 씁니다. "
        "group이 있으면 제시한 주제 중 하나를 선택합니다. 알 수 없는 값은 빈 문자열로 두세요. "
        "개인 정보, 계정, 접근 조건과 권한은 포함하지 마세요."
    )
    reply = ask(instruction, text, schema)
    if type(reply) is not dict or set(reply) != set(missing):
        raise LocalError("invalid_local_response")
    for key in missing:
        value = label(reply[key], limits[key])
        if key == "group" and value and value not in options:
            raise LocalError("invalid_local_response")
        row[key] = value
    return validate_inventory(result)
