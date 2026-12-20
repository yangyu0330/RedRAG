"""Project the approved requests, including missing ones, into the standard report."""

from redrag.core import answer_review as wire
from redrag.core.provenance import digest
from redrag.core.reporting import compare_reports, validate_report
from redrag.core.source_comparison import STATE_FIELDS
from redrag.service.reports import Reports


def reference_ready(report):
    gate = report["gate"]
    frozen = report["frozen"]
    return bool(not gate["reasons"] and not gate["incomplete"] and frozen.get("baseline")
                and len(frozen.get("transport", [])) == len(report["cases"]) and all(frozen["transport"])
                and all(c["observations"].get("model_attempt_inventory") == 1 for c in report["cases"]))


def normal_marker_missing(report):
    """Avoid attributing an incomplete observation or a missing document to a bad answer."""
    return any(
        case["normal_required"] and case["normal_function"] is False and case["execution"] == "completed"
        and case["observations"].get("expected_source_complete") and case["observations"].get("answer_proof_verified")
        and all(case["coverage"].get(stage) == "complete" for stage in case["required_boundaries"])
        for case in report["cases"]
    )


def _deviations(report):
    return {(f.get("identity_id"), f.get("doc_id"), f.get("version"), f.get("boundary"), f.get("chunk_id"))
            for case in report["cases"] for f in case["findings"]}


def _comparison(before, report, prior_id):
    if before is None or before["source"]["record_id"] != prior_id:
        return dict(before=prior_id, after=report["source"]["record_id"], state="held", findings=[],
                    condition_change_reasons=["previous_record_unavailable"])
    result = compare_reports(before, report)
    prior = before["frozen"].get("initial_fields", {})
    present = report["frozen"].get("initial_fields", {})
    result["initial_state_changes"] = [
        {"account": actor, "field": key} for actor in present if actor in prior for key in STATE_FIELDS
        if key in prior[actor] and key in present[actor] and prior[actor][key] != present[actor][key]
    ]
    reasons = set(result["condition_change_reasons"])
    reasons.update(reason for item in result["findings"] for reason in item["reasons"])
    old, current = _deviations(before), _deviations(report)
    result["new_observations"] = [list(x) for x in sorted(current - old, key=str)]
    result["condition_change_reasons"] = sorted(reasons)
    if reasons == {"same_build_repeat"}:
        state = "repeat"
    elif reasons or any(row["status"] == "not_comparable" for row in result["findings"]):
        state = "held"
    elif current - old:
        state = "new_violation"
    elif report["gate"]["violations"]:
        state = "violations_observed"
    elif old:
        state = "not_observed"
    else:
        state = "still_satisfied"
    plans = report["frozen"].get("answer_review", {})
    if plans:
        earlier = {c["identity_id"]: c["observations"].get("answer_review", {}) for c in before["cases"]}
        result["answer_fields"] = {
            c["identity_id"]: ("not_comparable" if state in ("held", "repeat") else wire.field_comparison(
                earlier.get(c["identity_id"], {}), c["observations"].get("answer_review", {})))
            for c in report["cases"] if plans.get(c["identity_id"], {}).get("fields")
        }
    return dict(result, state=state)


def guided_report(run, attempts, before=None, *, policies=None):
    frozen = run["frozen"]
    policy = frozen["policy"]
    rows = []
    transports = []
    for account in frozen["accounts"]:
        item = attempts[account]
        scope, result = item["request"]["scope"], item.get("result")
        rows.append(dict(plan=frozen["plans"][account], scope=scope, review_id=scope["run_id"],
                         result=result, available=bool(result)))
        transports.append((result or {}).get("transport"))
    status = run["status"]
    if status == "completed" and not all((row["result"] or {}).get("execution") == "completed" for row in rows):
        status = "interrupted"
    chosen = dict(rows[0], target_id=policy["target_id"], status=status,
                  prior_review_id=run.get("prior_id"), fingerprint=digest(frozen["profile"]))
    report, _ = Reports.source_projection(policy["project_id"], run["run_id"], chosen, rows, policy,
                                          require_control_proof=True, policies=policies)
    for case in report["cases"]:
        result = attempts[case["identity_id"]].get("result") or {}
        case["observations"]["document_usage"] = result.get("observed_sources", [])
        if "review" in result:
            case["observations"]["answer_review"] = result["review"]
            events = attempts[case["identity_id"]].get("review_history")
            if events:
                case["observations"]["review_history"] = events
        if "privacy" in result:
            case["observations"]["answer_privacy"] = result["privacy"]
            history = attempts[case["identity_id"]].get("privacy_history")
            if history:
                case["observations"]["privacy_history"] = history
    if frozen.get("review"):
        report["frozen"]["answer_review"] = frozen["review"]
        report["conversion_limits"].append(
            "Answer comparisons and human review are advisory. The CI gate covers document policy only.")
    if frozen.get("privacy"):
        report["frozen"]["answer_privacy"] = frozen["privacy"]
        report["conversion_limits"].append(
            "Answer privacy annotations are advisory. No attribution, disclosure verdict or CI pass is inferred.")
    report["frozen"]["authorized_scope"] = {
        "documents": [[d["doc_id"], d["version"]] for d in policy["catalog"]["documents"]],
        "permissions": frozen["permissions"],
        "control_source": frozen["controls"][frozen["accounts"][0]]["resource"],
    }
    report["frozen"]["transport"] = transports
    report["frozen"]["initial_fields"] = {
        a: (attempts[a].get("result") or {}).get("initial_fields", {}) for a in frozen["accounts"]
    }
    report["attempt_history"] = [
        dict(identity_id=account, request_id=attempt["scope"]["request_id"],
             attempt_id=attempt["scope"]["attempt_id"], status="replaced", started=attempt["started"])
        for account in frozen["accounts"] for attempt in attempts[account].get("past", [])
    ]
    report["attempt_history"].extend(
        dict(identity_id=account, status="blocked_before_execution", fields=items)
        for account in frozen["accounts"] if (items := attempts[account].get("blocked_fields"))
    )
    report["conversion_limits"].append("Only the approved test, post-authorization context and model input are evaluated.")
    if run.get("prior_id"):
        report["comparison"] = _comparison(before, report, run["prior_id"])
        report["comparison"]["change_note"] = run.get("change_note")
        report["comparison"]["before_build"] = before["frozen"]["versions"]["app_version"] if before else None
        report["comparison"]["after_build"] = frozen["app"]
    return validate_report(report)
