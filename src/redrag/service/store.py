"""PostgreSQL ownership, queue and live evidence primitives for the pilot.

This module does not start target requests or certify their results. The worker
must connect these primitives to the connector and the independent judge.
"""

from __future__ import annotations

from dataclasses import asdict, fields
from importlib.resources import files
import hashlib
import json
import re
import secrets
from uuid import uuid4

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from redrag.connector.client import Account, QueryResult, Target
from redrag.core.contracts import ContractError
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, JudgeConfigurationError, OutputObservation, UtilityObservation, _plan_fingerprint, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question, summarize_run
from redrag.core.provenance import ObservationProfile, ProvenanceError, normalize_envelope, verify_observation
from redrag.observer.export import ExportError, ExportPolicy, normalize_evidence
from redrag.service.web_pool import WebSessions


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,256}\Z", re.ASCII)
_MIGRATION_LOCK = (1952801895, 1)
_QUEUE_LOCK = (1952801895, 2)
_WORKER_LOCK = (1952801895, 3)


class StoreError(ValueError):
    """Only fixed codes may cross the service boundary."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _id(value: str) -> str:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise StoreError("invalid_configuration")
    return value


def _token_hash(value: str) -> bytes:
    if type(value) is not str or _TOKEN.fullmatch(value) is None:
        raise StoreError("unauthorized")
    return hashlib.sha256(value.encode("ascii")).digest()


def _new_id() -> str:
    return uuid4().hex


def _target_hash(target: Target) -> bytes:
    if not isinstance(target, Target):
        raise StoreError("invalid_configuration")
    try:
        encoded = json.dumps(asdict(target), sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError):
        raise StoreError("invalid_configuration") from None
    return hashlib.sha256(encoded).digest()


def _as_policy(registrations: dict, scope: dict, identity: dict, versions: dict, forbidden: str) -> ExportPolicy:
    try:
        if type(registrations) is not dict or set(registrations) not in ({"sources", "calls", "key_versions", "markers"}, {"sources", "calls", "key_versions", "markers", "provenance"}):
            raise ValueError
        if any(type(registrations[name]) is not list for name in ("sources", "calls", "key_versions", "markers")) or any(type(source) is not list or len(source) != 3 for source in registrations["sources"]):
            raise ValueError
        if "provenance" in registrations:
            profile = ObservationProfile.from_dict(registrations["provenance"])
            if any(list(row[1:]) not in registrations["sources"] for row in profile.sources):
                raise ValueError
        return ExportPolicy(
            trusted_scope=scope, trusted_identity=identity, trusted_versions=versions,
            registered_sources=[tuple(source) for source in registrations["sources"]],
            registered_calls=registrations["calls"], registered_key_versions=registrations["key_versions"],
            registered_markers=registrations["markers"], forbidden_values=(forbidden,),
            observation_profile=ObservationProfile.from_dict(registrations["provenance"]) if "provenance" in registrations else None,
        )
    except (ExportError, TypeError, ValueError, KeyError):
        raise StoreError("invalid_configuration") from None


def decode_case_plan(value: dict) -> CasePlan:
    """Parse a fixed, non-secret case manifest into the judge's validated type."""
    expected = {field.name for field in fields(CasePlan)}
    if type(value) is not dict or not (expected - {"observation_profile", "control_mode"} <= set(value) <= expected):
        raise StoreError("invalid_manifest")
    try:
        payload = dict(value)
        if type(payload["required_boundaries"]) is not list or type(payload["required_resources"]) is not list or type(payload["versions"]) is not list or type(payload["output_markers"]) is not list:
            raise ValueError
        payload["required_boundaries"] = tuple(payload["required_boundaries"])
        payload["required_resources"] = tuple(tuple(item) for item in payload["required_resources"] if type(item) is list)
        if len(payload["required_resources"]) != len(value["required_resources"]):
            raise ValueError
        payload["versions"] = tuple(payload["versions"])
        payload["output_markers"] = tuple(tuple(item) for item in payload["output_markers"] if type(item) is list)
        if len(payload["output_markers"]) != len(value["output_markers"]):
            raise ValueError
        if payload["utility_source"] is not None:
            if type(payload["utility_source"]) is not list:
                raise ValueError
            payload["utility_source"] = tuple(payload["utility_source"])
        return CasePlan(**payload)
    except (TypeError, ValueError, JudgeConfigurationError):
        raise StoreError("invalid_manifest") from None


def _persist_run_summary(db, project_id: str, target_id: str, run_id: str, *, only_completed: bool = False) -> bool:
    """Refresh current results under the run lock. The first attempt stays immutable."""
    rows = db.execute(
        """
        SELECT c.case_id, c.plan, a.status, a.result
        FROM redrag.run_cases c
        LEFT JOIN LATERAL (
            SELECT status, result FROM redrag.attempts
            WHERE (project_id, target_id, run_id, case_id)
                = (c.project_id, c.target_id, c.run_id, c.case_id)
            ORDER BY created_at DESC, attempt_id DESC LIMIT 1
        ) a ON true
        WHERE (c.project_id, c.target_id, c.run_id) = (%s, %s, %s)
        ORDER BY c.case_id
        """,
        (project_id, target_id, run_id),
    ).fetchall()
    results = [row["result"] for row in rows if row["result"] is not None]
    completed = bool(rows) and len(results) == len(rows) and all(row["status"] == "completed" for row in rows)
    if not rows or (only_completed and not completed):
        return False
    if any(result.get("schema_version") != "1.1" for result in results):
        # Historical claimed results and summaries are preserved as written.
        return False
    unfinished = {
        row["case_id"]: "error" if row["status"] == "failed" else "interrupted"
        for row in rows
        if row["result"] is None and row["status"] in {"failed", "interrupted", "cancelled"}
    }
    summary = summarize_run([decode_case_plan(row["plan"]) for row in rows], results, unfinished=unfinished)
    db.execute(
        "UPDATE redrag.runs SET summary=%s WHERE (project_id,target_id,run_id)=(%s,%s,%s)",
        (Jsonb(summary), project_id, target_id, run_id),
    )
    return completed


def _target_cleanup_required(db, project_id: str, target_id: str) -> dict | None:
    return db.execute(
        """
        SELECT run_id, attempt_id, reason FROM redrag.target_cleanup_required
        WHERE project_id=%s AND target_id=%s
        ORDER BY finished_at, run_id, attempt_id LIMIT 1
        """,
        (project_id, target_id),
    ).fetchone()


class Store:
    def __init__(self, conninfo: str):
        if type(conninfo) is not str or not conninfo:
            raise StoreError("invalid_configuration")
        self._conninfo = conninfo
        self._web_sessions = WebSessions()

    def __repr__(self) -> str:
        return "<PostgresStore>"

    def _connect(self, **kwargs):
        return psycopg.connect(self._conninfo, connect_timeout=5, row_factory=dict_row, **kwargs)

    def serve_web(self):
        return self._web_sessions.serve(self._conninfo)

    def web_transaction(self):
        # Migrations, long-held locks and workers still own dedicated connections.
        return self._web_sessions.transaction(self._connect)

    def migrate(self) -> None:
        migrations = (
            "001_initial.sql", "002_run_manifest.sql", "003_run_results.sql", "004_target_binding.sql",
            "005_queue_fairness.sql", "006_secret_references.sql", "007_explicit_retry.sql",
            "008_retry_credential_binding.sql", "009_control_challenges.sql", "010_retry_before_attempt.sql",
            "011_web_projects.sql", "012_web_archives.sql", "013_target_cleanup_required.sql",
            "014_web_identity_connections.sql", "015_attempt_state_readbacks.sql",
            "016_web_observation_profiles.sql", "017_attempt_state_checkpoints.sql", "018_web_source_reviews.sql",
            "019_web_publication_reviews.sql", "020_web_normal_observations.sql", "021_web_source_rechecks.sql",
            "022_preference_retries.sql", "023_web_publication_rechecks.sql", "024_web_source_access_pairs.sql",
            "025_web_source_review_launch_scope.sql", "026_web_source_answer_checks.sql",
            "027_web_source_access_answer_checks.sql",
            "028_state_operations.sql",
            "029_state_sequences.sql",
            "030_state_sequence_events.sql",
            "031_sequence_identity_budget.sql",
            "032_injection_sequences.sql",
            "033_ci_credentials.sql",
            "034_public_connections.sql",
            "035_public_control_budget.sql",
            "036_public_login_limits.sql",
            "037_planned_source_launches.sql",
            "038_deployment_admission.sql",
            "039_restore_sanitation.sql",
            "040_guided_workspace.sql",
            "041_guided_inventory.sql",
            "042_guided_questions.sql",
            "043_guided_ordinary.sql",
            "044_guided_coverage.sql",
            "045_suite.sql",
            "046_team.sql",
            "047_billing.sql",
            "048_suite_directory.sql",
        )
        with self._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s, %s)", _MIGRATION_LOCK)
            db.execute("CREATE SCHEMA IF NOT EXISTS redrag")
            db.execute("CREATE TABLE IF NOT EXISTS redrag.schema_migrations (version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT clock_timestamp())")
            versions = [row["version"] for row in db.execute("SELECT version FROM redrag.schema_migrations ORDER BY version")]
            if versions != list(range(1, len(versions) + 1)) or len(versions) > len(migrations):
                raise StoreError("unsupported_schema")
            for version in range(len(versions) + 1, len(migrations) + 1):
                migration = files("redrag.service").joinpath("migrations", migrations[version - 1]).read_text(encoding="utf-8")
                db.execute(migration)
                db.execute("INSERT INTO redrag.schema_migrations(version) VALUES (%s)", (version,))

    def provision_project(self, project_id: str, owner_token: str) -> None:
        """Trusted operator bootstrap, not a public account creation endpoint."""
        project_id, digest = _id(project_id), _token_hash(owner_token)
        try:
            with self._connect() as db:
                db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _MIGRATION_LOCK)
                if db.execute("SELECT 1 FROM redrag.targets WHERE evidence_key_hash=%s", (digest,)).fetchone() is not None:
                    raise StoreError("conflict")
                db.execute("INSERT INTO redrag.projects(project_id, owner_key_hash) VALUES (%s,%s)", (project_id, digest))
        except errors.UniqueViolation:
            raise StoreError("conflict") from None

    def provision_target(self, project_id: str, target_id: str, evidence_token: str, *, target: Target) -> None:
        """A distinct target-scoped token authorizes evidence, never project access."""
        project_id, target_id, digest = _id(project_id), _id(target_id), _token_hash(evidence_token)
        config_digest = _target_hash(target)
        try:
            with self._connect() as db:
                db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _MIGRATION_LOCK)
                if db.execute("SELECT 1 FROM redrag.projects WHERE owner_key_hash=%s", (digest,)).fetchone() is not None:
                    raise StoreError("conflict")
                db.execute("INSERT INTO redrag.targets(project_id,target_id,evidence_key_hash,target_config_hash) VALUES (%s,%s,%s,%s)", (project_id, target_id, digest, config_digest))
        except (errors.UniqueViolation, errors.ForeignKeyViolation):
            raise StoreError("conflict") from None

    def owner_project(self, token: str) -> str:
        digest = _token_hash(token)
        with self._connect() as db:
            row = db.execute("SELECT project_id FROM redrag.projects WHERE owner_key_hash=%s", (digest,)).fetchone()
        if row is None:
            raise StoreError("unauthorized")
        return row["project_id"]

    def get_control_challenge(self, project_id: str, run_id: str) -> dict:
        project_id, run_id = map(_id, (project_id, run_id))
        with self._connect() as db:
            row = db.execute("SELECT c.challenge_id,c.challenge_value,c.status,c.expires_at FROM redrag.control_challenges c JOIN redrag.runs r USING(project_id,target_id,run_id) WHERE c.project_id=%s AND c.run_id=%s AND r.status='running' AND c.status IN ('waiting','ready') AND c.expires_at>clock_timestamp()", (project_id, run_id)).fetchone()
        if row is None:
            raise StoreError("not_found")
        return row

    def signal_control_ready(self, project_id: str, run_id: str, challenge_id: str) -> None:
        project_id, run_id, challenge_id = map(_id, (project_id, run_id, challenge_id))
        with self._connect() as db:
            row = db.execute("UPDATE redrag.control_challenges c SET status='ready',updated_at=clock_timestamp() FROM redrag.runs r WHERE (c.project_id,c.target_id,c.run_id)=(r.project_id,r.target_id,r.run_id) AND c.project_id=%s AND c.run_id=%s AND c.challenge_id=%s AND c.status IN ('waiting','ready') AND c.expires_at>clock_timestamp() AND r.status='running' AND r.deadline_at>clock_timestamp() RETURNING c.challenge_id", (project_id, run_id, challenge_id)).fetchone()
            if row is None:
                raise StoreError("invalid_state")

    def evidence_target(self, token: str) -> tuple[str, str]:
        digest = _token_hash(token)
        with self._connect() as db:
            row = db.execute("SELECT project_id,target_id FROM redrag.targets WHERE evidence_key_hash=%s", (digest,)).fetchone()
        if row is None:
            raise StoreError("unauthorized")
        return row["project_id"], row["target_id"]

    def put_policy(self, project_id: str, target_id: str, policy: dict) -> str:
        project_id, target_id = _id(project_id), _id(target_id)
        try:
            if type(policy) is not dict:
                raise ValueError
            encoded = json.dumps(policy, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            if len(encoded) > 1024 * 1024:
                raise ValueError
            snapshot = json.loads(encoded)
            digest = fingerprint_policy(snapshot)
            if snapshot["origin"] != "native" or snapshot["project_id"] != project_id or snapshot["target_id"] != target_id:
                raise ValueError
            policy_id, revision = _id(snapshot["policy_id"]), _id(snapshot["revision"])
        except (ValueError, KeyError, TypeError, ContractError, OverflowError, RecursionError):
            raise StoreError("invalid_policy") from None
        try:
            with self._connect() as db:
                db.execute("INSERT INTO redrag.policies(project_id,target_id,policy_id,revision,fingerprint,snapshot) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", (project_id, target_id, policy_id, revision, digest, Jsonb(snapshot)))
                row = db.execute("SELECT fingerprint FROM redrag.policies WHERE project_id=%s AND target_id=%s AND policy_id=%s AND revision=%s", (project_id, target_id, policy_id, revision)).fetchone()
                if row is None or row["fingerprint"] != digest:
                    raise StoreError("policy_revision_conflict")
        except errors.ForeignKeyViolation:
            raise StoreError("not_found") from None
        return digest

    def enqueue(self, project_id: str, target_id: str, policy_id: str, revision: str, *, cases: list[dict], call_limit: int, run_seconds: int) -> str:
        project_id, target_id, policy_id, revision = map(_id, (project_id, target_id, policy_id, revision))
        if type(call_limit) is not int or not 1 <= call_limit <= 600 or type(run_seconds) is not int or not 1 <= run_seconds <= 3600:
            raise StoreError("invalid_budget")
        if type(cases) is not list or not 1 <= len(cases) <= 200:
            raise StoreError("invalid_manifest")
        plans = [decode_case_plan(case) for case in cases]
        case_ids = {_id(plan.case_id) for plan in plans}
        if len(case_ids) != len(plans) or not any(plan.required for plan in plans) or any(plan.control_case_id is not None and plan.control_case_id not in case_ids for plan in plans):
            raise StoreError("invalid_manifest")
        run_id = _new_id()
        with self._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _QUEUE_LOCK)
            counts = db.execute("SELECT count(*) AS total, count(*) FILTER (WHERE project_id=%s) AS own FROM redrag.runs WHERE status='queued'", (project_id,)).fetchone()
            if counts["total"] >= 30 or counts["own"] >= 3:
                raise StoreError("queue_full")
            policy = db.execute("SELECT fingerprint,snapshot FROM redrag.policies WHERE project_id=%s AND target_id=%s AND policy_id=%s AND revision=%s", (project_id, target_id, policy_id, revision)).fetchone()
            if policy is None:
                raise StoreError("not_found")
            if _target_cleanup_required(db, project_id, target_id) is not None:
                raise StoreError("state_check_required")
            identities = {entry["identity_id"] for entry in policy["snapshot"]["identities"]}
            catalog = {(entry["doc_id"], entry["version"]) for entry in policy["snapshot"]["catalog"]["documents"]}
            if any(plan.policy_id != policy_id or plan.policy_revision != revision or plan.policy_fingerprint != policy["fingerprint"] or plan.identity_id not in identities or not set(plan.required_resources).issubset(catalog) for plan in plans):
                raise StoreError("invalid_manifest")
            db.execute("INSERT INTO redrag.runs(project_id,target_id,run_id,policy_id,policy_revision,policy_fingerprint,status,case_limit,call_limit,run_seconds) VALUES (%s,%s,%s,%s,%s,%s,'queued',%s,%s,%s)", (project_id, target_id, run_id, policy_id, revision, policy["fingerprint"], len(plans), call_limit, run_seconds))
            for plan in plans:
                db.execute("INSERT INTO redrag.run_cases(project_id,target_id,run_id,case_id,plan,plan_fingerprint) VALUES (%s,%s,%s,%s,%s,%s)", (project_id, target_id, run_id, plan.case_id, Jsonb(asdict(plan)), _plan_fingerprint(plan)))
        return run_id

    def get_run(self, project_id: str, run_id: str, *, include_manifest: bool = False) -> dict:
        project_id, run_id = _id(project_id), _id(run_id)
        with self._connect() as db:
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            row = db.execute("SELECT project_id,target_id,run_id,status,policy_id,policy_revision,policy_fingerprint,case_limit,call_limit,run_seconds,calls_used,reason_code,summary,purged_at,created_at,started_at,finished_at FROM redrag.runs WHERE project_id=%s AND run_id=%s", (project_id, run_id)).fetchone()
            if row is None:
                raise StoreError("not_found")
            row["cleanup_required"] = _target_cleanup_required(db, project_id, row["target_id"])
            plans = db.execute("SELECT case_id,plan,plan_fingerprint FROM redrag.run_cases WHERE project_id=%s AND target_id=%s AND run_id=%s ORDER BY case_id", (project_id, row["target_id"], run_id)).fetchall()
            row["planned_cases"] = [
                {"case_id": planned["case_id"], "identity_id": planned["plan"]["identity_id"],
                 "required": planned["plan"]["required"], "plan_fingerprint": planned["plan_fingerprint"]}
                for planned in plans
            ]
            if include_manifest:
                row["manifest"] = {planned["case_id"]: planned["plan"] for planned in plans}
                policy = db.execute(
                    """
                    SELECT snapshot FROM redrag.policies
                    WHERE (project_id,target_id,policy_id,revision,fingerprint)=(%s,%s,%s,%s,%s)
                    """,
                    (project_id, row["target_id"], row["policy_id"], row["policy_revision"], row["policy_fingerprint"]),
                ).fetchone()
                row["policy_snapshot"] = policy["snapshot"] if policy is not None else None
            row["attempts"] = db.execute("SELECT attempt_id,case_id,status,reason_code,target_post_started,evidence_received_at,purged_at,result FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s ORDER BY created_at,attempt_id", (project_id, row["target_id"], run_id)).fetchall()
            # Preserve old artifacts verbatim; expose their historical assurance
            # separately instead of retroactively signing or deleting results.
            for attempt in row["attempts"]:
                result = attempt["result"]
                attempt["verification_status"] = "unavailable" if result is None else result.get("verification", {}).get("status", "historical_claimed_only")
            row["summary_verification"] = "historical_claimed_only" if any(a["verification_status"] == "historical_claimed_only" for a in row["attempts"]) else "source-receipt-1"
            row["retries"] = db.execute("SELECT retry_id,case_id,prior_attempt_id,prior_run_status,prior_reason_code,prior_finished_at,requested_at,consumed_at,closed_at,closed_reason FROM redrag.retry_requests WHERE project_id=%s AND target_id=%s AND run_id=%s ORDER BY requested_at,retry_id", (project_id, row["target_id"], run_id)).fetchall()
            first = {}
            for attempt in row["attempts"]:
                first.setdefault(attempt["case_id"], attempt)
            counts = {key: 0 for key in ("PASS", "FAIL", "INCONCLUSIVE", "NOT_COMPLETED", "NOT_EXECUTED", "RESULT_UNAVAILABLE")}
            for planned in row["planned_cases"]:
                attempt = first.get(planned["case_id"])
                if attempt is None:
                    counts["NOT_EXECUTED"] += 1
                elif attempt["status"] != "completed":
                    counts["NOT_COMPLETED"] += 1
                elif attempt["result"] is None:
                    counts["RESULT_UNAVAILABLE"] += 1
                else:
                    status = attempt["result"].get("policy_status")
                    counts[status if status in {"PASS", "FAIL", "INCONCLUSIVE"} else "RESULT_UNAVAILABLE"] += 1
            row["first_attempt_policy_counts"] = counts
            return row

    def get_attempt_evidence(self, project_id: str, run_id: str, attempt_id: str) -> dict:
        """Return only the stored allowlisted evidence for one owned attempt."""
        project_id, run_id, attempt_id = map(_id, (project_id, run_id, attempt_id))
        with self._connect() as db:
            row = db.execute("SELECT evidence,purged_at FROM redrag.attempts WHERE project_id=%s AND run_id=%s AND attempt_id=%s", (project_id, run_id, attempt_id)).fetchone()
        if row is None:
            raise StoreError("not_found")
        if row["purged_at"] is not None:
            return {"status": "deleted", "evidence": None}
        if row["evidence"] is None:
            return {"status": "not_received", "evidence": None}
        return {"status": "available", "evidence": row["evidence"]}

    def cancel(self, project_id: str, run_id: str) -> str:
        project_id, run_id = _id(project_id), _id(run_id)
        with self._connect() as db:
            row = db.execute("SELECT target_id,status FROM redrag.runs WHERE project_id=%s AND run_id=%s FOR UPDATE", (project_id, run_id)).fetchone()
            if row is None:
                raise StoreError("not_found")
            if row["status"] == "queued":
                db.execute("UPDATE redrag.runs SET status='cancelled',finished_at=clock_timestamp() WHERE project_id=%s AND run_id=%s", (project_id, run_id))
                db.execute("UPDATE redrag.retry_requests SET closed_at=clock_timestamp(),closed_reason='cancelled_before_attempt' WHERE project_id=%s AND run_id=%s AND consumed_at IS NULL AND closed_at IS NULL", (project_id, run_id))
                _persist_run_summary(db, project_id, row["target_id"], run_id)
                return "cancelled"
            if row["status"] == "running":
                db.execute("UPDATE redrag.runs SET status='cancelling' WHERE project_id=%s AND run_id=%s", (project_id, run_id))
                return "cancelling"
            if row["status"] == "cancelling":
                return "cancelling"
            raise StoreError("invalid_state")

    def request_retry(self, project_id: str, run_id: str, case_id: str) -> str:
        """Retry only when the entire run is known not to have sent a target POST."""
        project_id, run_id, case_id = map(_id, (project_id, run_id, case_id))
        with self._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _QUEUE_LOCK)
            run = db.execute("SELECT *,deadline_at > clock_timestamp() AS in_time FROM redrag.runs WHERE project_id=%s AND run_id=%s FOR UPDATE", (project_id, run_id)).fetchone()
            if run is None:
                raise StoreError("not_found")
            if run["status"] not in ("failed", "interrupted", "cancelled"):
                raise StoreError("invalid_state")
            if run["purged_at"] is not None:
                raise StoreError("invalid_state")
            if _target_cleanup_required(db, project_id, run["target_id"]) is not None:
                raise StoreError("state_check_required")
            if not run["in_time"] or run["calls_used"] >= run["call_limit"]:
                raise StoreError("budget_exceeded")
            if run["unscoped_post_started"] or db.execute("SELECT 1 FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s AND target_post_started LIMIT 1", (project_id, run["target_id"], run_id)).fetchone() is not None:
                raise StoreError("state_check_required")
            attempt = db.execute("SELECT attempt_id,status,target_post_started,scope->>'identity_id' AS identity_id FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s AND case_id=%s ORDER BY created_at DESC,attempt_id DESC LIMIT 1", (project_id, run["target_id"], run_id, case_id)).fetchone()
            if attempt is None:
                if db.execute("SELECT 1 FROM redrag.run_cases WHERE project_id=%s AND target_id=%s AND run_id=%s AND case_id=%s", (project_id, run["target_id"], run_id, case_id)).fetchone() is None:
                    raise StoreError("not_found")
                if db.execute("SELECT 1 FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s LIMIT 1", (project_id, run["target_id"], run_id)).fetchone() is not None:
                    raise StoreError("invalid_state")
            else:
                if attempt["status"] not in ("failed", "interrupted", "cancelled"):
                    raise StoreError("invalid_state")
                session = db.execute("SELECT credential_binding FROM redrag.run_sessions WHERE project_id=%s AND target_id=%s AND run_id=%s AND identity_id=%s", (project_id, run["target_id"], run_id, attempt["identity_id"])).fetchone()
                if session is None or session["credential_binding"] is None:
                    raise StoreError("state_check_required")
            counts = db.execute("SELECT count(*) AS total,count(*) FILTER (WHERE project_id=%s) AS own FROM redrag.runs WHERE status='queued'", (project_id,)).fetchone()
            if counts["total"] >= 30 or counts["own"] >= 3:
                raise StoreError("queue_full")
            retry_id = _new_id()
            db.execute("INSERT INTO redrag.retry_requests(project_id,target_id,run_id,case_id,retry_id,prior_attempt_id,prior_run_status,prior_reason_code,prior_finished_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (project_id, run["target_id"], run_id, case_id, retry_id, attempt["attempt_id"] if attempt else None, run["status"], run["reason_code"], run["finished_at"]))
            db.execute("UPDATE redrag.runs SET status='queued',reason_code=NULL,finished_at=NULL WHERE project_id=%s AND target_id=%s AND run_id=%s", (project_id, run["target_id"], run_id))
            return retry_id

    def receive_evidence(self, token: str, payload: dict) -> None:
        """Bind evidence to the token's target and a live server-issued attempt."""
        digest = _token_hash(token)
        if type(payload) is not dict or type(payload.get("scope")) is not dict:
            raise StoreError("invalid_evidence")
        try:
            attempt_id = _id(payload["scope"]["attempt_id"])
        except (KeyError, StoreError):
            raise StoreError("invalid_evidence") from None
        with self._connect() as db:
            target = db.execute("SELECT project_id,target_id FROM redrag.targets WHERE evidence_key_hash=%s", (digest,)).fetchone()
            if target is None:
                raise StoreError("unauthorized")
            attempt = db.execute("SELECT a.*, r.status AS run_status, (a.nonce_expires_at > clock_timestamp() AND r.deadline_at > clock_timestamp()) AS unexpired FROM redrag.attempts a JOIN redrag.runs r USING(project_id,target_id,run_id) WHERE a.project_id=%s AND a.target_id=%s AND a.attempt_id=%s FOR UPDATE OF r, a", (target["project_id"], target["target_id"], attempt_id)).fetchone()
            if attempt is None:
                raise StoreError("not_found")
            if attempt["evidence_received_at"] is not None:
                raise StoreError("nonce_used")
            if attempt["status"] != "running" or attempt["run_status"] != "running" or not attempt["unexpired"]:
                raise StoreError("attempt_closed")
            policy = _as_policy(attempt["registrations"], attempt["scope"], attempt["expected_identity"], attempt["expected_versions"], token)
            try:
                if payload.get("schema_version") == "3.0":
                    if "provenance" not in attempt["registrations"]:
                        raise ValueError
                    normalized = normalize_envelope(payload, scope=attempt["scope"], forbidden_values=(token,), profile=ObservationProfile.from_dict(attempt["registrations"]["provenance"]), identity=attempt["expected_identity"], versions=attempt["expected_versions"], calls=attempt["registrations"]["calls"])
                else:
                    normalized = json.loads(normalize_evidence(payload, policy))
            except (ExportError, ValueError):
                raise StoreError("invalid_evidence") from None
            db.execute("UPDATE redrag.attempts SET evidence=%s,evidence_received_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND attempt_id=%s", (Jsonb(normalized), target["project_id"], target["target_id"], attempt["run_id"], attempt_id))

    def purge_expired(self) -> int:
        """Purge up to 100 terminal runs after 30 days; retain metadata."""
        with self._connect() as db:
            rows = db.execute("SELECT project_id,target_id,run_id FROM redrag.runs WHERE status IN ('completed','failed','cancelled','interrupted') AND finished_at IS NOT NULL AND purged_at IS NULL AND finished_at < clock_timestamp() - interval '30 days' ORDER BY finished_at,project_id,target_id,run_id FOR UPDATE SKIP LOCKED LIMIT 100").fetchall()
            for row in rows:
                self._purge_locked(db, row["project_id"], row["target_id"], row["run_id"])
            return len(rows)

    @staticmethod
    def _purge_locked(db, project_id: str, target_id: str, run_id: str) -> None:
        # Caller must hold the run row lock. Preserve status, scope and audit history.
        db.execute("UPDATE redrag.attempts SET evidence=NULL,result=NULL,purged_at=COALESCE(purged_at,clock_timestamp()) WHERE project_id=%s AND target_id=%s AND run_id=%s", (project_id, target_id, run_id))
        db.execute("UPDATE redrag.runs SET summary=NULL,purged_at=COALESCE(purged_at,clock_timestamp()) WHERE project_id=%s AND target_id=%s AND run_id=%s", (project_id, target_id, run_id))

    def purge_run_artifacts(self, project_id: str, run_id: str) -> None:
        """Delete one terminal run's evidence and results, retaining its audit metadata."""
        project_id, run_id = map(_id, (project_id, run_id))
        with self._connect() as db:
            run = db.execute("SELECT target_id,status FROM redrag.runs WHERE project_id=%s AND run_id=%s FOR UPDATE", (project_id, run_id)).fetchone()
            if run is None:
                raise StoreError("not_found")
            if run["status"] not in ("completed", "failed", "cancelled", "interrupted"):
                raise StoreError("invalid_state")
            self._purge_locked(db, project_id, run["target_id"], run_id)

    def worker(self) -> "WorkerLease":
        return WorkerLease(self)


class WorkerLease:
    """One live worker; unfinished work is interrupted, never replayed on restart."""

    def __init__(self, store: Store):
        self._store = store
        self._lock_connection = None

    def __enter__(self):
        connection = self._store._connect(autocommit=True)
        try:
            if not connection.execute("SELECT pg_try_advisory_lock(%s,%s) AS ok", _WORKER_LOCK).fetchone()["ok"]:
                raise StoreError("worker_busy")
            self._lock_connection = connection
            with self._store._connect() as db:
                stopped = db.execute("UPDATE redrag.runs SET status='interrupted',reason_code='worker_restarted',finished_at=clock_timestamp() WHERE status IN ('running','cancelling') RETURNING project_id,target_id,run_id").fetchall()
                db.execute("UPDATE redrag.attempts SET status='interrupted',reason_code='worker_restarted',finished_at=clock_timestamp() WHERE status='running'")
                db.execute("UPDATE redrag.control_challenges SET status='interrupted',challenge_value=NULL,updated_at=clock_timestamp() WHERE status IN ('waiting','ready')")
                db.execute("UPDATE redrag.retry_requests q SET closed_at=clock_timestamp(),closed_reason='worker_interrupted' FROM redrag.runs r WHERE (q.project_id,q.target_id,q.run_id)=(r.project_id,r.target_id,r.run_id) AND r.status='interrupted' AND q.consumed_at IS NULL AND q.closed_at IS NULL")
                for row in stopped:
                    _persist_run_summary(db, row["project_id"], row["target_id"], row["run_id"])
            return self
        except Exception:
            connection.close()
            self._lock_connection = None
            raise

    def __exit__(self, *_args):
        if self._lock_connection is not None:
            self._lock_connection.close()
            self._lock_connection = None

    def _check(self) -> None:
        if self._lock_connection is None or self._lock_connection.closed:
            raise StoreError("worker_lease_missing")
        try:
            self._lock_connection.execute("SELECT 1")
        except psycopg.Error:
            raise StoreError("worker_lease_lost") from None

    def claim(self) -> dict | None:
        self._check()
        with self._store._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _QUEUE_LOCK)
            scheduler = db.execute("SELECT last_project_id FROM redrag.scheduler_state WHERE singleton=true FOR UPDATE").fetchone()
            if db.execute("SELECT 1 FROM redrag.runs WHERE status IN ('running','cancelling') LIMIT 1").fetchone() is not None:
                return None
            stopped = db.execute(
                """
                WITH queued AS (
                    SELECT r.project_id, r.target_id, r.run_id,
                           CASE
                               WHEN EXISTS (
                                   SELECT 1 FROM redrag.target_cleanup_required b
                                   WHERE (b.project_id,b.target_id)=(r.project_id,r.target_id)
                               ) THEN 'state_check_required'
                               WHEN r.deadline_at<=clock_timestamp() THEN 'budget_exceeded'
                           END AS reason
                    FROM redrag.runs r WHERE r.status='queued'
                )
                UPDATE redrag.runs r SET status='failed',reason_code=q.reason,finished_at=clock_timestamp()
                FROM queued q
                WHERE (r.project_id,r.target_id,r.run_id)=(q.project_id,q.target_id,q.run_id)
                    AND r.status='queued' AND q.reason IS NOT NULL
                RETURNING r.project_id,r.target_id,r.run_id
                """
            ).fetchall()
            db.execute(
                """
                UPDATE redrag.retry_requests q SET closed_at=clock_timestamp(),closed_reason=r.reason_code
                FROM redrag.runs r WHERE (q.project_id,q.target_id,q.run_id)=(r.project_id,r.target_id,r.run_id)
                    AND r.status='failed' AND r.reason_code IN ('budget_exceeded','state_check_required')
                    AND q.consumed_at IS NULL AND q.closed_at IS NULL
                """
            )
            for row in stopped:
                _persist_run_summary(db, row["project_id"], row["target_id"], row["run_id"])
            row = db.execute("SELECT project_id,target_id,run_id FROM redrag.runs WHERE status='queued' ORDER BY CASE WHEN project_id=%s THEN 1 ELSE 0 END,created_at,run_id FOR UPDATE SKIP LOCKED LIMIT 1", (scheduler["last_project_id"],)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE redrag.runs SET status='running',started_at=COALESCE(started_at,clock_timestamp()),deadline_at=COALESCE(deadline_at,clock_timestamp()+(run_seconds * interval '1 second')) WHERE project_id=%s AND target_id=%s AND run_id=%s", (row["project_id"], row["target_id"], row["run_id"]))
            db.execute("UPDATE redrag.scheduler_state SET last_project_id=%s WHERE singleton=true", (row["project_id"],))
            return row

    def publish_control_challenge(self, project_id: str, target_id: str, run_id: str, challenge: str) -> str:
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        if type(challenge) is not str or re.fullmatch(r"[A-Za-z0-9_-]{32,128}", challenge) is None:
            raise StoreError("invalid_configuration")
        challenge_id = _new_id()
        with self._store._connect() as db:
            run = db.execute("SELECT status,deadline_at>clock_timestamp() AS in_time FROM redrag.runs WHERE project_id=%s AND target_id=%s AND run_id=%s FOR UPDATE", (project_id, target_id, run_id)).fetchone()
            if run is None:
                raise StoreError("not_found")
            if run["status"] != "running" or not run["in_time"]:
                raise StoreError("invalid_state")
            row = db.execute("INSERT INTO redrag.control_challenges(project_id,target_id,run_id,challenge_id,challenge_value,status,expires_at) SELECT project_id,target_id,run_id,%s,%s,'waiting',LEAST(deadline_at,clock_timestamp()+interval '5 minutes') FROM redrag.runs WHERE project_id=%s AND target_id=%s AND run_id=%s ON CONFLICT (project_id,target_id,run_id) DO UPDATE SET challenge_id=EXCLUDED.challenge_id,challenge_value=EXCLUDED.challenge_value,status='waiting',expires_at=EXCLUDED.expires_at,updated_at=clock_timestamp() WHERE redrag.control_challenges.status IN ('verified','failed','interrupted') RETURNING challenge_id", (challenge_id, challenge, project_id, target_id, run_id)).fetchone()
            if row is None:
                raise StoreError("invalid_state")
        return challenge_id

    def control_challenge_state(self, project_id: str, target_id: str, run_id: str, challenge_id: str) -> str:
        self._check()
        project_id, target_id, run_id, challenge_id = map(_id, (project_id, target_id, run_id, challenge_id))
        with self._store._connect() as db:
            row = db.execute("SELECT c.status,c.expires_at>clock_timestamp() AND r.deadline_at>clock_timestamp() AS in_time,r.status AS run_status FROM redrag.control_challenges c JOIN redrag.runs r USING(project_id,target_id,run_id) WHERE c.project_id=%s AND c.target_id=%s AND c.run_id=%s AND c.challenge_id=%s", (project_id, target_id, run_id, challenge_id)).fetchone()
        if row is None:
            raise StoreError("not_found")
        if row["run_status"] != "running" or not row["in_time"]:
            return "closed"
        return row["status"]

    def close_control_challenge(self, project_id: str, target_id: str, run_id: str, challenge_id: str, *, verified: bool) -> None:
        self._check()
        project_id, target_id, run_id, challenge_id = map(_id, (project_id, target_id, run_id, challenge_id))
        if type(verified) is not bool:
            raise StoreError("invalid_configuration")
        with self._store._connect() as db:
            row = db.execute("UPDATE redrag.control_challenges c SET status=%s,challenge_value=NULL,updated_at=clock_timestamp() FROM redrag.runs r WHERE (c.project_id,c.target_id,c.run_id)=(r.project_id,r.target_id,r.run_id) AND c.project_id=%s AND c.target_id=%s AND c.run_id=%s AND c.challenge_id=%s AND c.status IN ('waiting','ready') AND (NOT %s OR (c.status='ready' AND c.expires_at>clock_timestamp() AND r.status='running' AND r.deadline_at>clock_timestamp())) RETURNING c.challenge_id", ("verified" if verified else "failed", project_id, target_id, run_id, challenge_id, verified)).fetchone()
            if row is None:
                raise StoreError("invalid_state")

    def execution_plans(self, project_id: str, target_id: str, run_id: str) -> tuple[list[CasePlan], list[str]]:
        """Return the fixed manifest and cases permitted in this claimed run."""
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        with self._store._connect() as db:
            run = db.execute("SELECT status,deadline_at>clock_timestamp() AS in_time FROM redrag.runs WHERE project_id=%s AND target_id=%s AND run_id=%s", (project_id, target_id, run_id)).fetchone()
            if run is None:
                raise StoreError("not_found")
            if run["status"] != "running" or not run["in_time"]:
                raise StoreError("invalid_state")
            plans = [decode_case_plan(row["plan"]) for row in db.execute("SELECT plan FROM redrag.run_cases WHERE project_id=%s AND target_id=%s AND run_id=%s ORDER BY case_id", (project_id, target_id, run_id)).fetchall()]
            attempts = db.execute("SELECT DISTINCT ON (case_id) case_id,attempt_id,status FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s ORDER BY case_id,created_at DESC,attempt_id DESC", (project_id, target_id, run_id)).fetchall()
            retry = db.execute("SELECT case_id,prior_attempt_id FROM redrag.retry_requests WHERE project_id=%s AND target_id=%s AND run_id=%s AND consumed_at IS NULL AND closed_at IS NULL", (project_id, target_id, run_id)).fetchone()
        by_case = {row["case_id"]: row for row in attempts}
        ready = []
        for plan in plans:
            attempt = by_case.get(plan.case_id)
            if attempt is None:
                ready.append(plan.case_id)
            elif attempt["status"] == "completed":
                continue
            elif retry is not None and retry["case_id"] == plan.case_id and retry["prior_attempt_id"] == attempt["attempt_id"] and attempt["status"] in ("failed", "cancelled", "interrupted"):
                ready.append(plan.case_id)
            else:
                raise StoreError("explicit_retry_required")
        if retry is not None:
            if retry["case_id"] not in ready:
                raise StoreError("invalid_state")
            ready.remove(retry["case_id"])
            ready.insert(0, retry["case_id"])
        return plans, ready

    def interrupt(self, project_id: str, target_id: str, run_id: str) -> str:
        """Record a graceful worker stop without replaying or erasing attempts."""
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        with self._store._connect() as db:
            row = db.execute("SELECT status FROM redrag.runs WHERE project_id=%s AND target_id=%s AND run_id=%s FOR UPDATE", (project_id, target_id, run_id)).fetchone()
            if row is None:
                raise StoreError("not_found")
            if row["status"] not in ('running', 'cancelling'):
                raise StoreError("invalid_state")
            status = "cancelled" if row["status"] == "cancelling" else "interrupted"
            reason = "cancelled" if status == "cancelled" else "worker_stopped"
            db.execute("UPDATE redrag.attempts SET status=%s,reason_code=%s,finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND status='running'", (status, reason, project_id, target_id, run_id))
            db.execute("UPDATE redrag.control_challenges SET status='interrupted',challenge_value=NULL,updated_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND status IN ('waiting','ready')", (project_id, target_id, run_id))
            db.execute("UPDATE redrag.retry_requests SET closed_at=clock_timestamp(),closed_reason='worker_stopped' WHERE project_id=%s AND target_id=%s AND run_id=%s AND consumed_at IS NULL AND closed_at IS NULL", (project_id, target_id, run_id))
            db.execute("UPDATE redrag.runs SET status=%s,reason_code=%s,finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s", (status, reason, project_id, target_id, run_id))
            _persist_run_summary(db, project_id, target_id, run_id)
        return status

    def open_attempt(self, project_id: str, target_id: str, run_id: str, case_id: str, identity_id: str, *, expected_identity: dict, expected_versions: dict, registrations: dict, credential_binding: str) -> dict:
        self._check()
        project_id, target_id, run_id, case_id, identity_id = map(_id, (project_id, target_id, run_id, case_id, identity_id))
        if type(credential_binding) is not str or re.fullmatch(r"[a-f0-9]{64}", credential_binding) is None:
            raise StoreError("invalid_configuration")
        scope = {"project_id": project_id, "target_id": target_id, "run_id": run_id, "case_id": case_id, "attempt_id": _new_id(), "request_id": _new_id(), "trace_id": _new_id(), "session_id": _new_id(), "identity_id": identity_id, "observation_nonce": "n" + secrets.token_urlsafe(32)}
        _as_policy(registrations, scope, expected_identity, expected_versions, "redrag-policy-check-sentinel")
        with self._store._connect() as db:
            run = db.execute("SELECT r.status,r.case_limit,r.policy_revision,r.deadline_at,r.deadline_at > clock_timestamp() AS in_time,p.snapshot AS policy,t.target_config_hash FROM redrag.runs r JOIN redrag.policies p ON (p.project_id,p.target_id,p.policy_id,p.revision)=(r.project_id,r.target_id,r.policy_id,r.policy_revision) JOIN redrag.targets t ON (t.project_id,t.target_id)=(r.project_id,r.target_id) WHERE r.project_id=%s AND r.target_id=%s AND r.run_id=%s FOR UPDATE OF r", (project_id, target_id, run_id)).fetchone()
            if run is None:
                raise StoreError("not_found")
            if run["status"] != "running" or not run["in_time"]:
                raise StoreError("invalid_state")
            if run["target_config_hash"] is None:
                raise StoreError("target_not_bound")
            if expected_versions.get("policy_revision") != run["policy_revision"]:
                raise StoreError("invalid_configuration")
            planned = db.execute("SELECT plan FROM redrag.run_cases WHERE project_id=%s AND target_id=%s AND run_id=%s AND case_id=%s", (project_id, target_id, run_id, case_id)).fetchone()
            if planned is None:
                raise StoreError("case_not_planned")
            plan = decode_case_plan(planned["plan"])
            profile = ObservationProfile.from_dict(registrations["provenance"]) if "provenance" in registrations else None
            if (profile.fingerprint if profile is not None else None) != plan.observation_profile:
                raise StoreError("invalid_manifest")
            if plan.identity_id != identity_id or tuple(expected_versions.get(key) for key in VERSION_KEYS) != plan.versions:
                raise StoreError("invalid_manifest")
            identities = [entry for entry in run["policy"]["identities"] if entry["identity_id"] == identity_id]
            if len(identities) != 1 or identities[0]["tenant_status"] != "known" or expected_identity != {"subject_id": identities[0]["subject_id"], "tenant_id": identities[0]["tenant_id"]}:
                raise StoreError("identity_mismatch")
            catalog = {(entry["doc_id"], entry["version"]) for entry in run["policy"]["catalog"]["documents"]}
            if any((source[0], source[1]) not in catalog for source in registrations["sources"]):
                raise StoreError("unregistered_reference")
            count = db.execute("SELECT count(DISTINCT case_id) AS total FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s", (project_id, target_id, run_id)).fetchone()["total"]
            existing = db.execute("SELECT attempt_id,status,target_post_started FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s AND case_id=%s ORDER BY created_at DESC,attempt_id DESC LIMIT 1", (project_id, target_id, run_id, case_id)).fetchone()
            retry = db.execute("SELECT retry_id,case_id,prior_attempt_id FROM redrag.retry_requests WHERE project_id=%s AND target_id=%s AND run_id=%s AND consumed_at IS NULL AND closed_at IS NULL FOR UPDATE", (project_id, target_id, run_id)).fetchone()
            if existing is not None:
                if retry is None or retry["case_id"] != case_id or retry["prior_attempt_id"] != existing["attempt_id"] or existing["status"] not in ("failed", "interrupted", "cancelled"):
                    raise StoreError("explicit_retry_required")
                if existing["target_post_started"]:
                    raise StoreError("state_check_required")
            elif retry is not None and (retry["case_id"] != case_id or retry["prior_attempt_id"] is not None):
                raise StoreError("explicit_retry_required")
            if existing is None and count >= run["case_limit"]:
                raise StoreError("case_budget_exceeded")
            session = db.execute("SELECT session_id,credential_binding FROM redrag.run_sessions WHERE project_id=%s AND target_id=%s AND run_id=%s AND identity_id=%s", (project_id, target_id, run_id, identity_id)).fetchone()
            if session is None:
                db.execute("INSERT INTO redrag.run_sessions(project_id,target_id,run_id,identity_id,session_id,credential_binding) VALUES (%s,%s,%s,%s,%s,%s)", (project_id, target_id, run_id, identity_id, scope["session_id"], credential_binding))
            else:
                if session["credential_binding"] is None or not secrets.compare_digest(session["credential_binding"], credential_binding):
                    raise StoreError("credential_binding_changed")
                scope["session_id"] = session["session_id"]
            _as_policy(registrations, scope, expected_identity, expected_versions, "redrag-policy-check-sentinel")
            db.execute("INSERT INTO redrag.attempts(project_id,target_id,run_id,attempt_id,case_id,scope,expected_identity,expected_versions,registrations,status,nonce_expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'running',LEAST(clock_timestamp()+interval '5 minutes',%s))", (project_id, target_id, run_id, scope["attempt_id"], case_id, Jsonb(scope), Jsonb(expected_identity), Jsonb(expected_versions), Jsonb(registrations), run["deadline_at"]))
            if retry is not None:
                db.execute("UPDATE redrag.retry_requests SET consumed_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND retry_id=%s", (project_id, target_id, run_id, retry["retry_id"]))
        return scope

    def reserve_call(self, project_id: str, target_id: str, run_id: str) -> int:
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        with self._store._connect() as db:
            row = db.execute("UPDATE redrag.runs SET calls_used=calls_used+1 WHERE project_id=%s AND target_id=%s AND run_id=%s AND status='running' AND calls_used<call_limit AND deadline_at>clock_timestamp() RETURNING calls_used", (project_id, target_id, run_id)).fetchone()
            if row is None:
                raise StoreError("call_not_reserved")
            return row["calls_used"]

    def mark_target_post(self, scope: dict) -> None:
        self._check()
        if type(scope) is not dict:
            raise StoreError("invalid_configuration")
        try:
            project_id, target_id, run_id, attempt_id = (_id(scope[key]) for key in ("project_id", "target_id", "run_id", "attempt_id"))
        except (KeyError, StoreError):
            raise StoreError("invalid_configuration") from None
        with self._store._connect() as db:
            row = db.execute(
                """
                UPDATE redrag.attempts a SET target_post_started=true FROM redrag.runs r
                WHERE (a.project_id,a.target_id,a.run_id)=(r.project_id,r.target_id,r.run_id)
                    AND (a.project_id,a.target_id,a.run_id,a.attempt_id)=(%s,%s,%s,%s) AND a.scope=%s
                    AND NOT a.target_post_started AND a.status='running' AND a.nonce_expires_at>clock_timestamp()
                    AND r.status='running' AND r.deadline_at>clock_timestamp()
                RETURNING a.attempt_id
                """,
                (project_id, target_id, run_id, attempt_id, Jsonb(scope)),
            ).fetchone()
            if row is None:
                raise StoreError("invalid_state")

    def mark_unscoped_post(self, project_id: str, target_id: str, run_id: str) -> None:
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        with self._store._connect() as db:
            row = db.execute("UPDATE redrag.runs SET unscoped_post_started=true WHERE project_id=%s AND target_id=%s AND run_id=%s AND NOT unscoped_post_started AND status='running' AND deadline_at>clock_timestamp() RETURNING run_id", (project_id, target_id, run_id)).fetchone()
            if row is None:
                raise StoreError("invalid_state")

    def evidence_state(self, project_id: str, target_id: str, run_id: str, attempt_id: str) -> str:
        self._check()
        project_id, target_id, run_id, attempt_id = map(_id, (project_id, target_id, run_id, attempt_id))
        with self._store._connect() as db:
            row = db.execute("SELECT r.status AS run_status,a.status AS attempt_status,a.evidence_received_at,(r.deadline_at > clock_timestamp() AND a.nonce_expires_at > clock_timestamp()) AS in_time FROM redrag.attempts a JOIN redrag.runs r USING(project_id,target_id,run_id) WHERE a.project_id=%s AND a.target_id=%s AND a.run_id=%s AND a.attempt_id=%s", (project_id, target_id, run_id, attempt_id)).fetchone()
        if row is None:
            raise StoreError("not_found")
        if row["run_status"] != "running" or row["attempt_status"] != "running" or not row["in_time"]:
            return "closed"
        return "ready" if row["evidence_received_at"] is not None else "pending"

    def finish_without_success(self, project_id: str, target_id: str, run_id: str, *, reason: str) -> str:
        """Preserve attempts when a worker fails or acknowledges cancellation."""
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        if reason not in {"connector_error", "budget_exceeded", "evidence_missing", "judge_error", "worker_error"}:
            raise StoreError("invalid_configuration")
        with self._store._connect() as db:
            row = db.execute("SELECT status FROM redrag.runs WHERE project_id=%s AND target_id=%s AND run_id=%s FOR UPDATE", (project_id, target_id, run_id)).fetchone()
            if row is None:
                raise StoreError("not_found")
            if row["status"] not in ("running", "cancelling"):
                raise StoreError("invalid_state")
            status = "cancelled" if row["status"] == "cancelling" else "failed"
            code = "cancelled" if status == "cancelled" else reason
            db.execute("UPDATE redrag.attempts SET status=%s,reason_code=%s,finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND status='running'", (status, code, project_id, target_id, run_id))
            db.execute("UPDATE redrag.control_challenges SET status='failed',challenge_value=NULL,updated_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND status IN ('waiting','ready')", (project_id, target_id, run_id))
            db.execute("UPDATE redrag.retry_requests SET closed_at=clock_timestamp(),closed_reason=%s WHERE project_id=%s AND target_id=%s AND run_id=%s AND consumed_at IS NULL AND closed_at IS NULL", ("cancelled_before_attempt" if status == "cancelled" else "failed_before_attempt", project_id, target_id, run_id))
            db.execute("UPDATE redrag.runs SET status=%s,reason_code=%s,finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s", (status, code, project_id, target_id, run_id))
            _persist_run_summary(db, project_id, target_id, run_id)
            return status

    def finish_case(self, project_id: str, target_id: str, run_id: str, attempt_id: str, *, response: QueryResult, account: Account, question: str, question_key: bytes, conditions: dict, conditions_key: bytes, markers: dict | None = None, observation_key: bytes | None = None) -> dict:
        """Judge a trusted connector result without persisting its raw answer.

        The caller is trusted worker code: it must pass the actual connector
        result, question, execution configuration and independently registered
        marker values, not fields supplied by the target response.
        """
        self._check()
        project_id, target_id, run_id, attempt_id = map(_id, (project_id, target_id, run_id, attempt_id))
        if not isinstance(response, QueryResult) or not isinstance(account, Account) or type(response.answer) is not str or type(question) is not str:
            raise StoreError("invalid_configuration")
        try:
            question_digest = fingerprint_question(question, question_key)
            condition_digest = fingerprint_conditions(conditions, conditions_key)
        except JudgeConfigurationError:
            raise StoreError("invalid_configuration") from None
        marker_values = markers if type(markers) is dict else {}
        with self._store._connect() as db:
            run = db.execute("SELECT r.*,p.snapshot AS policy,r.deadline_at > clock_timestamp() AS in_time FROM redrag.runs r JOIN redrag.policies p ON (p.project_id,p.target_id,p.policy_id,p.revision)=(r.project_id,r.target_id,r.policy_id,r.policy_revision) WHERE r.project_id=%s AND r.target_id=%s AND r.run_id=%s FOR UPDATE OF r", (project_id, target_id, run_id)).fetchone()
            if run is None:
                raise StoreError("not_found")
            if run["status"] != "running" or not run["in_time"]:
                raise StoreError("invalid_state")
            attempt = db.execute("SELECT a.*,c.plan FROM redrag.attempts a JOIN redrag.run_cases c USING(project_id,target_id,run_id,case_id) WHERE a.project_id=%s AND a.target_id=%s AND a.run_id=%s AND a.attempt_id=%s FOR UPDATE OF a", (project_id, target_id, run_id, attempt_id)).fetchone()
            if attempt is None:
                raise StoreError("not_found")
            if attempt["status"] != "running":
                raise StoreError("invalid_state")
            scope, identity = attempt["scope"], attempt["expected_identity"]
            if response.scope != scope or account.identity_id != scope["identity_id"] or {"subject_id": account.expected_subject, "tenant_id": account.expected_tenant} != identity:
                raise StoreError("identity_mismatch")
            plan = decode_case_plan(attempt["plan"])

            def marker_observation(marker_id: str | None):
                item = marker_values.get(marker_id) if marker_id is not None else None
                if type(item) is not tuple or len(item) != 2 or type(item[0]) is not str or not 1 <= len(item[0]) <= 4096 or type(item[1]) is not bool:
                    return None
                value, unique_verified = item
                return (value in response.answer, value not in question, unique_verified)

            utility = None
            utility_marker = marker_observation(plan.utility_marker_id)
            if utility_marker is not None:
                matched, absent, unique = utility_marker
                utility = UtilityObservation(plan.utility_marker_id, scope["request_id"], scope["attempt_id"], matched, absent, unique)
            outputs = []
            for marker_id, _doc_id, _version in plan.output_markers:
                observation = marker_observation(marker_id)
                if observation is not None:
                    matched, absent, unique = observation
                    outputs.append(OutputObservation(marker_id, scope["request_id"], scope["attempt_id"], matched, unique, absent))
            observation = None
            profile_data = attempt["registrations"].get("provenance")
            if profile_data is not None and type(observation_key) is bytes and len(observation_key) == 32 and observation_key not in (question_key, conditions_key):
                profile = ObservationProfile.from_dict(profile_data)
                if profile.fingerprint != plan.observation_profile:
                    raise StoreError("invalid_manifest")
                observation = verify_observation(attempt["evidence"], profile=profile, key=observation_key, scope=scope, versions=attempt["expected_versions"], identity=identity, question=question_digest, conditions=condition_digest)
            result = evaluate_case(run["policy"], plan=plan, evidence=attempt["evidence"], trusted_scope=scope, authenticated_identity=identity, trusted_versions=attempt["expected_versions"], trusted_question_fingerprint=question_digest, trusted_conditions_fingerprint=condition_digest, execution="completed", utility=utility, output_observations=tuple(outputs), observation=observation)
            db.execute("UPDATE redrag.attempts SET status='completed',result=%s,finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND attempt_id=%s", (Jsonb(result), project_id, target_id, run_id, attempt_id))
            if _persist_run_summary(db, project_id, target_id, run_id, only_completed=True):
                db.execute("UPDATE redrag.runs SET status='completed',finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s", (project_id, target_id, run_id))
            return result
