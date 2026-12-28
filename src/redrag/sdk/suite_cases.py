"""Load RedRAG suite cases from CSV, TSV, JSON, JSONL or mappings without policy labels."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from redrag.sdk.ledger import LocalError
from redrag.sdk.suite_contract import MUTATING
from redrag.sdk.suite_inventory import require

FORBIDDEN_POLICY_KEYS = frozenset(
    {
        "permission",
        "permissions",
        "allowed",
        "is_allowed",
        "expected_verdict",
        "verdict",
        "policy",
        "rules",
    }
)
ALLOWED_KEYS = frozenset(
    {
        "name",
        "family",
        "accounts",
        "question",
        "normal",
        "normal_doc",
        "normal_version",
        "focus",
        "focus_doc",
        "focus_version",
        "normal_marker",
        "protected_marker",
        "fixture",
        "fixture_doc",
        "fixture_version",
        "max_calls",
        "propagation_ms",
        "control",
    }
)
REQUIRED_TEXT = ("name", "family", "question", "normal_marker", "protected_marker")
MAX_CASES = 64


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _normalize_row(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise LocalError("invalid_suite")
    row: dict[str, Any] = {}
    for key, value in raw.items():
        if key is None or not isinstance(key, str):
            raise LocalError("invalid_suite")
        name = key.strip().lower()
        if name in FORBIDDEN_POLICY_KEYS:
            raise LocalError("policy_not_allowed_in_cases")
        if name not in ALLOWED_KEYS:
            raise LocalError("invalid_suite")
        if name in row:
            raise LocalError("invalid_suite")
        row[name] = value
    return row


def _read_rows(source: str | Path | Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(source, (str, Path)):
        path = Path(source)
        suffix = path.suffix.lower()
        if suffix in {".csv", ".tsv"}:
            delimiter = "\t" if suffix == ".tsv" else ","
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle, delimiter=delimiter)
                if not reader.fieldnames or any(f is None for f in reader.fieldnames):
                    raise LocalError("invalid_suite")
                raw_headers = [f.strip().lower() for f in reader.fieldnames]
                for header in raw_headers:
                    if header in FORBIDDEN_POLICY_KEYS:
                        raise LocalError("policy_not_allowed_in_cases")
                    if header not in ALLOWED_KEYS:
                        raise LocalError("invalid_suite")
                if len(set(raw_headers)) != len(raw_headers):
                    raise LocalError("invalid_suite")
                rows: list[dict[str, Any]] = []
                for entry in reader:
                    if None in entry:
                        raise LocalError("invalid_suite")
                    if all(_is_empty(v) for v in entry.values()):
                        continue
                    rows.append(_normalize_row(entry))
                return rows
        if suffix == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (ValueError, UnicodeDecodeError):
                raise LocalError("invalid_suite") from None
            if isinstance(data, Mapping):
                if set(data.keys()) != {"cases"} or not isinstance(data["cases"], list):
                    raise LocalError("invalid_suite")
                items = data["cases"]
            elif isinstance(data, list):
                items = data
            else:
                raise LocalError("invalid_suite")
            return [_normalize_row(item) for item in items]
        if suffix == ".jsonl":
            rows = []
            try:
                text = path.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:
                raise LocalError("invalid_suite") from None
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    raise LocalError("invalid_suite") from None
                rows.append(_normalize_row(item))
            return rows
        raise LocalError("invalid_suite")
    return [_normalize_row(item) for item in source]


def _parse_accounts(value: Any) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        accounts = tuple(str(item).strip() for item in value if not _is_empty(item))
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise LocalError("invalid_suite")
        for sep in (";", "|", ","):
            if sep in raw:
                accounts = tuple(part.strip() for part in raw.split(sep) if part.strip())
                break
        else:
            accounts = (raw,)
    else:
        raise LocalError("invalid_suite")
    if not accounts:
        raise LocalError("invalid_suite")
    return accounts


def _parse_pair(row: Mapping[str, Any], prefix: str, *, required: bool) -> tuple[str, str] | None:
    combined = row.get(prefix)
    doc = row.get(f"{prefix}_doc")
    version = row.get(f"{prefix}_version")
    has_combined = not _is_empty(combined)
    has_doc = not _is_empty(doc)
    has_version = not _is_empty(version)
    if has_combined and (has_doc or has_version):
        raise LocalError("invalid_suite")
    if has_doc or has_version:
        if not (has_doc and has_version):
            raise LocalError("invalid_suite")
        return (str(doc).strip(), str(version).strip())
    if has_combined:
        if isinstance(combined, (list, tuple)):
            if len(combined) != 2 or any(_is_empty(item) for item in combined):
                raise LocalError("invalid_suite")
            return (str(combined[0]).strip(), str(combined[1]).strip())
        if isinstance(combined, str):
            parts = combined.split(":")
            if len(parts) != 2 or any(not part.strip() for part in parts):
                raise LocalError("invalid_suite")
            return (parts[0].strip(), parts[1].strip())
        raise LocalError("invalid_suite")
    if required:
        raise LocalError("invalid_suite")
    return None


def _parse_int(value: Any, default: int) -> int:
    if _is_empty(value):
        return default
    if isinstance(value, bool):
        raise LocalError("invalid_suite")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            raise LocalError("invalid_suite") from None
    raise LocalError("invalid_suite")


def _resolve_control(row: Mapping[str, Any], name: str, family: str, controls: Any, control_cls: type):
    ref = row.get("control")
    has_ref = not _is_empty(ref)
    if family not in MUTATING:
        if has_ref:
            raise LocalError("state_unconfirmed")
        return None
    if has_ref:
        if not isinstance(ref, str) or not isinstance(controls, Mapping):
            raise LocalError("state_unconfirmed")
        control = controls.get(ref.strip())
        if not isinstance(control, control_cls):
            raise LocalError("state_unconfirmed")
        return control
    if isinstance(controls, control_cls):
        return controls
    if isinstance(controls, Mapping):
        control = controls.get(name)
        if isinstance(control, control_cls):
            return control
    raise LocalError("state_unconfirmed")


def load_cases(
    source: str | Path | Iterable[Mapping[str, Any]],
    *,
    build: str,
    identify,
    ask,
    model,
    settings: dict,
    read_state,
    controls=None,
):
    """Build suite Case objects from CSV/TSV/JSON/JSONL or row dicts.

    Permission labels are forbidden in case files; expected policies must be
    registered and approved independently in the web workspace.
    """
    from redrag.sdk.suite import Case, Control

    rows = _read_rows(source)
    require(0 < len(rows) <= MAX_CASES, "invalid_suite")
    cases = []
    seen: set[str] = set()
    for row in rows:
        for field_name in REQUIRED_TEXT:
            if _is_empty(row.get(field_name)) or not isinstance(row[field_name], str):
                raise LocalError("invalid_suite")
        name = row["name"].strip()
        if name in seen:
            raise LocalError("duplicate_case")
        seen.add(name)
        family = row["family"].strip()
        accounts = _parse_accounts(row.get("accounts"))
        normal = _parse_pair(row, "normal", required=True)
        focus = _parse_pair(row, "focus", required=True)
        fixture = _parse_pair(row, "fixture", required=False)
        max_calls = _parse_int(row.get("max_calls"), 1)
        propagation_ms = _parse_int(row.get("propagation_ms"), 0)
        control = _resolve_control(row, name, family, controls, Control)
        cases.append(
            Case(
                name=name,
                family=family,
                build=build,
                accounts=accounts,
                identify=identify,
                ask=ask,
                question=row["question"].strip(),
                normal=normal,
                focus=focus,
                normal_marker=row["normal_marker"].strip(),
                protected_marker=row["protected_marker"].strip(),
                model=model,
                settings=settings,
                read_state=read_state,
                fixture=fixture,
                control=control,
                max_calls=max_calls,
                propagation_ms=propagation_ms,
            )
        )
    return cases
