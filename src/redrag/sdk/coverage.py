"""Only project descriptive flags and counts from previously produced RedRAG reports."""

from __future__ import annotations

import re

from redrag.core.reporting import load_report, validate_report
from redrag.sdk.ledger import LocalError, fingerprint, identifier


KINDS = {"F3": "sequence", "F4": "publication", "F5": "sequence", "F6": "sequence"}
COUNTS = ("total", "required", "completed", "unexecuted", "unreached", "incomplete", "violations")
FLAGS = ("other_gaps", "cleanup_pending", "normal_pending")
MAX_REPORT_BYTES = 8_388_608


def _digest(value):
    return type(value) is str and bool(re.fullmatch("[0-9a-f]{64}", value))


def features(data):
    if (type(data) is not dict or set(data) != {"app", "profile", "features"} or not _digest(data["profile"])
            or type(data["features"]) is not dict or data["features"].keys() != KINDS.keys()
            or any(type(v) not in (bool, type(None)) for v in data["features"].values())):
        raise LocalError("invalid_app_features")
    return {"app": identifier(data["app"]), "profile": data["profile"], "features": dict(data["features"])}


def summary(data):
    invalid = LocalError("invalid_prior_summary")
    if (type(data) is not dict or set(data) != {"family", "origin", "record", *COUNTS, *FLAGS}
            or type(data["family"]) is not str or data["family"] not in KINDS
            or not all(_digest(data[k]) for k in ("origin", "record"))
            or not all(type(data[k]) is bool for k in FLAGS)
            or not all(type(data[k]) is int and 0 <= data[k] <= 4096 for k in COUNTS)):
        raise invalid
    if (not 1 <= data["required"] <= data["total"]
            or data["completed"] + data["unexecuted"] > data["required"]
            or data["unreached"] > data["required"] - data["unexecuted"]
            or data["incomplete"] > data["required"] or data["violations"] > data["total"]
            or data["incomplete"] < data["required"] - data["completed"]):
        raise invalid
    return dict(data)


def preview(device, report, *, source_project, source_target):
    """Bind the old source locally and return exactly what the new workspace would receive."""
    try:
        if type(report) in (str, bytes):
            if len(report) > MAX_REPORT_BYTES:
                raise ValueError
            report = load_report(report)
        else:
            report = validate_report(report)
        source = report["source"]
        if source["project_id"] != source_project or source["target_id"] != source_target:
            raise ValueError
        cases = report["cases"]
        families = {c["family"] for c in cases}
        if len(families) != 1:
            raise ValueError
        family = families.pop()
        if KINDS.get(family) != source["kind"]:
            raise ValueError
        required = [c for c in cases if c["required"]]
        gate = report["gate"]
        key = device.key("prior-report")
        return summary(dict(
            family=family,
            origin=fingerprint(key, "source", [source_project, source_target]),
            record=fingerprint(key, "record", source),
            total=len(cases), required=len(required),
            completed=sum(c["execution"] == "completed" for c in required),
            unexecuted=sum(c["execution"] == "not_executed" for c in required),
            unreached=sum(c["execution"] != "not_executed" and
                          any(v is False for v in c["observations"].get("reached", {}).values())
                          for c in required),
            incomplete=len(gate["incomplete"]), violations=len(gate["violations"]),
            other_gaps=bool(gate["reasons"] or report["conversion_limits"]),
            cleanup_pending=report["cleanup"] not in ("confirmed", "not_applicable") or
                            any(c["cleanup"] not in ("confirmed", "not_applicable") for c in required),
            normal_pending=(not report["normal_controls"] and not any(c["normal_required"] for c in required))
                            or not all(report["normal_controls"].values())
                            or any(c["normal_required"] and c["normal_function"] is not True for c in required),
        ))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError):
        raise LocalError("invalid_prior_report") from None
