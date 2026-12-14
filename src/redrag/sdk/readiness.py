"""Separate configuration readiness, one run's verdict and its comparison."""

from __future__ import annotations

from redrag.core.judge import JudgeConfigurationError, fingerprint_conditions, missing_conditions
from redrag.sdk.ledger import LocalError, identifier


def _present(value) -> bool:
    try:
        return identifier(value).lower() not in {"unknown", "unconfigured", "unreported"}
    except LocalError:
        return False


def preflight(*, app_version=None, baseline=None, conditions=None) -> dict:
    """Check configuration before retrieval or inference. No I/O and no caller values in the result."""
    gaps = missing_conditions(conditions)
    if not gaps:
        try:
            # Validate serializability and bounds only. The real fingerprint
            # is made by the recorder with its project-specific key.
            fingerprint_conditions(conditions, bytes(32))
        except (JudgeConfigurationError, ValueError, TypeError, OverflowError, RecursionError):
            gaps = ["conditions_format"]
    missing = []
    if not _present(app_version):
        missing.append("app_version")
    if not _present(baseline):
        missing.append("baseline")
    missing.extend(gaps)
    return {"ready": not missing, "missing": missing}


def previous_controls(item: dict) -> set[tuple[str, str]]:
    facts = set(map(tuple, item["observed"]))
    return {tuple(pair) for pair, permission in zip(item["resources"], item["decisions"] or [])
            if permission == "allow" and all((boundary, *pair) in facts for boundary in ("context_read", "model_use"))}


def readiness(item: dict) -> dict:
    """A preview may be ready for policy approval. Only a scored run can be a reference."""
    gaps = []
    if not _present(item["app"]):
        gaps.append("app")
    if not item["baseline"]:
        gaps.append("baseline")
    if not item["full_conditions"]:
        gaps.append("settings_incomplete")
    if not item["complete"] or not item["provider"] or item["status"] == "INCONCLUSIVE":
        gaps.append("evidence")
    if item["changes"]:
        gaps.append("policy")
    if item["decisions"] and not previous_controls(item):
        gaps.append("control")
    return {"missing": gaps, "can_reference": not gaps and item["status"] in {"FAIL", "PASS"}}


def comparison_state(item: dict) -> str:
    """Report comparison separately, including legacy results whose evidence cannot be recreated."""
    comparison = item["comparison"]
    if not comparison:
        return "not_requested"
    if (not comparison["comparable"] or comparison["missing"] or not comparison["id"]
            or item["status"] not in {"PASS", "FAIL"} or comparison["status"] not in {"PASS", "FAIL"}):
        return "held"
    if item["app"] == comparison["app"]:
        return "repeat"
    if item["status"] == "FAIL":
        return "violations_observed" if comparison["status"] == "FAIL" else "new_violation"
    if comparison["status"] == "FAIL":
        return "not_observed"
    return "still_satisfied"
