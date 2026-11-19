"""Persist and verify signed observations of app-initiated requests."""

from dataclasses import asdict, replace
import re
import secrets

from psycopg.types.json import Jsonb

from redrag.core.contracts import ContractError, expected_action
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, JudgeConfigurationError, evaluate_case
from redrag.core.provenance import ObservationProfile, ProvenanceError, normalize_envelope, verify_observation
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError, _id, _new_id, decode_case_plan
from redrag.service.web_archive import _load
from redrag.service.web_identity import WebIdentity, _expected_principal
from redrag.service.web_observations import PAGE_SIZE


_BOUNDARIES = ("context_read", "model_use")
_KEY_REVISION = "1"
_STATUS = """
    CASE
      WHEN r.status='awaiting' AND r.expires_at<=clock_timestamp() THEN 'expired'
      WHEN r.status IN ('reviewed','queued') AND r.created_at<=clock_timestamp()-interval '30 days' THEN 'purged'
      ELSE r.status
    END
"""


def _secret_id(fingerprint: str) -> str:
    if re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None:
        raise StoreError("invalid_source_review")
    return "observer-" + fingerprint


def _insert_review(db, project_id: str, target_id: str, fingerprint: str, account_id: str,
                   plan: CasePlan, trusted_identity: dict, *, prior_review_id: str | None = None) -> str:
    review_id = _new_id()
    scope = {
        "project_id": project_id, "target_id": target_id, "run_id": review_id, "case_id": plan.case_id,
        "identity_id": plan.identity_id, "observation_nonce": secrets.token_hex(32),
        **{name: _new_id() for name in ("attempt_id", "request_id", "session_id", "trace_id")},
    }
    db.execute(
        """
        INSERT INTO redrag.web_source_reviews(project_id,target_id,review_id,fingerprint,account_id,scope,plan,trusted_identity,prior_review_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (project_id, target_id, review_id, fingerprint, account_id, Jsonb(scope), Jsonb(asdict(plan)),
         Jsonb(trusted_identity), prior_review_id),
    )
    return review_id


class WebSourceReviews:
    def __init__(self, store: Store):
        self._store = store

    def register_key(self, vault: SecretVault, project_id: str, target_id: str, fingerprint: str, key: bytes) -> None:
        if type(key) is not bytes or len(key) != 32:
            raise StoreError("invalid_source_review")
        scope = (project_id, target_id)
        with self._store._connect() as db:
            if db.execute(
                "SELECT 1 FROM redrag.web_observation_profiles WHERE (project_id,target_id,fingerprint)=(%s,%s,%s)",
                (*scope, fingerprint),
            ).fetchone() is None:
                raise StoreError("not_found")
        vault.put(*scope, _secret_id(fingerprint), _KEY_REVISION, key)

    def choices(self, project_id: str, target_id: str, fingerprint: str, page: int) -> tuple[list[dict], list[dict], bool]:
        args = (project_id, target_id, fingerprint)
        with self._store._connect() as db:
            accounts = db.execute(
                """
                SELECT a.account_id,a.identity_id,a.policy_id,a.policy_revision
                FROM redrag.web_identity_accounts a JOIN redrag.web_observation_policies p
                    USING(project_id,target_id,policy_id,policy_revision)
                WHERE (p.project_id,p.target_id,p.fingerprint)=(%s,%s,%s) AND a.check_status='verified'
                ORDER BY a.identity_id,a.policy_id,a.policy_revision
                """,
                args,
            ).fetchall()
            reviews = db.execute(
                f"""
                SELECT r.review_id,r.plan->>'identity_id' AS identity_id,r.created_at,{_STATUS} AS status
                FROM redrag.web_source_reviews r WHERE (r.project_id,r.target_id,r.fingerprint)=(%s,%s,%s)
                ORDER BY r.created_at DESC,r.review_id LIMIT %s OFFSET %s
                """,
                (*args, PAGE_SIZE + 1, page * PAGE_SIZE),
            ).fetchall()
            key_ready = db.execute(
                """
                SELECT 1 FROM redrag.vault_entries
                WHERE (project_id,target_id,secret_id,revision)=(%s,%s,%s,%s)
                """,
                (project_id, target_id, _secret_id(fingerprint), _KEY_REVISION),
            ).fetchone() is not None
        return accounts, reviews, key_ready

    def prepare(self, project_id: str, target_id: str, fingerprint: str, fields: dict) -> str:
        slot = fields["resource"]
        if re.fullmatch(r"[0-9]{1,3}", slot) is None:
            raise StoreError("invalid_source_review")
        try:
            account_id, app, dataset, observer = map(_id, (fields[key] for key in ("account", "app", "dataset", "observer")))
        except StoreError:
            raise StoreError("invalid_source_review") from None
        with self._store._connect() as db:
            attached = db.execute(
                """
                SELECT a.identity_id,p.policy_id,p.revision,p.fingerprint,p.snapshot,o.profile,
                       v.secret_id IS NOT NULL AS key_ready
                FROM redrag.web_identity_accounts a
                JOIN redrag.web_observation_policies l USING (project_id,target_id,policy_id,policy_revision)
                JOIN redrag.web_observation_profiles o USING (project_id,target_id,fingerprint)
                JOIN redrag.web_review_policies p
                  ON (p.project_id,p.target_id,p.policy_id,p.revision)=(a.project_id,a.target_id,a.policy_id,a.policy_revision)
                LEFT JOIN redrag.vault_entries v
                  ON (v.project_id,v.target_id,v.secret_id,v.revision)=(a.project_id,a.target_id,%s,%s)
                WHERE (a.project_id,a.target_id,a.account_id,l.fingerprint)=(%s,%s,%s,%s) AND a.check_status='verified'
                """,
                (_secret_id(fingerprint), _KEY_REVISION, project_id, target_id, account_id, fingerprint),
            ).fetchone()
            if attached is None:
                raise StoreError("not_found")
            if not attached["key_ready"]:
                raise StoreError("source_review_key_required")
            identity_id, policy = attached["identity_id"], attached["snapshot"]
            profile = ObservationProfile.from_dict(attached["profile"])
            if int(slot) >= len(profile.sources):
                raise StoreError("invalid_source_review")
            _, doc_id, version, _ = profile.sources[int(slot)]
            try:
                allowed = all(expected_action(policy, identity_id, doc_id, version, stage) == "ALLOW" for stage in _BOUNDARIES)
            except ContractError:
                raise StoreError("invalid_source_review") from None
            if not allowed:
                raise StoreError("source_review_requires_allowed_source")
            subject, tenant = _expected_principal(policy, identity_id)
            try:
                plan = CasePlan(
                    "source-review", identity_id, attached["policy_id"], attached["revision"], _BOUNDARIES,
                    ((doc_id, version),), attached["fingerprint"], fields["question"],
                    (app, dataset, attached["revision"], observer), fields["conditions"], observation_profile=fingerprint,
                )
            except JudgeConfigurationError:
                raise StoreError("invalid_source_review") from None
            return _insert_review(db, project_id, target_id, fingerprint, account_id, plan,
                                  {"subject_id": subject, "tenant_id": tenant})

    def prepare_recheck(self, project_id: str, target_id: str, fingerprint: str, prior_review_id: str, app_version: str) -> str:
        key = (project_id, target_id, fingerprint, _id(prior_review_id))
        app_version = _id(app_version)
        with self._store._connect() as db:
            prior = db.execute(
                """
                SELECT r.plan,r.account_id,r.trusted_identity,r.status,a.check_status,
                       r.created_at>clock_timestamp()-interval '30 days' AS available
                FROM redrag.web_source_reviews r JOIN redrag.web_identity_accounts a USING (project_id,target_id,account_id)
                WHERE (r.project_id,r.target_id,r.fingerprint,r.review_id)=(%s,%s,%s,%s)
                FOR SHARE OF r,a
                """,
                key,
            ).fetchone()
            if prior is None:
                raise StoreError("not_found")
            if prior["status"] != "reviewed" or not prior["available"] or prior["check_status"] != "verified":
                raise StoreError("source_recheck_unavailable")
            original = decode_case_plan(prior["plan"])
            try:
                plan = replace(original, versions=(app_version, *original.versions[1:]))
            except JudgeConfigurationError:
                raise StoreError("invalid_source_review") from None
            return _insert_review(db, project_id, target_id, fingerprint, prior["account_id"], plan,
                                  prior["trusted_identity"], prior_review_id=prior_review_id)

    def get(self, project_id: str, target_id: str, fingerprint: str, review_id: str) -> dict:
        with self._store._connect() as db:
            value = db.execute(
                f"""
                SELECT r.review_id,r.scope,r.plan,r.expires_at,r.launch_started_at,r.launch_error,{_STATUS} AS status,
                    t.settings,t.control_fingerprint,r.prior_review_id,p.plan AS prior_plan,
                    CASE WHEN p.created_at>clock_timestamp()-interval '30 days' THEN p.result->>'status' END AS prior_result,
                    CASE WHEN r.created_at>clock_timestamp()-interval '30 days' THEN r.result END AS result
                FROM redrag.web_source_reviews r JOIN redrag.web_identity_targets t USING (project_id,target_id)
                LEFT JOIN redrag.web_source_reviews p ON (p.project_id,p.target_id,p.fingerprint,p.review_id)
                    =(r.project_id,r.target_id,r.fingerprint,r.prior_review_id)
                WHERE (r.project_id,r.target_id,r.fingerprint,r.review_id)=(%s,%s,%s,%s)
                """,
                (project_id, target_id, fingerprint, _id(review_id)),
            ).fetchone()
        if value is None:
            raise StoreError("not_found")
        return value

    def start_normal(self, identity: WebIdentity, project_id: str, target_id: str, fingerprint: str, review_id: str,
                     *, forbidden: str | None) -> None:
        """Request one app-defined normal observation with the saved scoped account."""
        key = (project_id, target_id, fingerprint, _id(review_id))
        with self._store._connect() as db:
            row = db.execute(
                """
                SELECT r.scope,r.trusted_identity,r.account_id,r.launch_started_at,r.status,
                       r.expires_at>clock_timestamp() AS active,a.secret_revision,a.check_status,a.check_sequence,
                       t.settings,t.control_fingerprint
                FROM redrag.web_source_reviews r
                JOIN redrag.web_identity_accounts a USING (project_id,target_id,account_id)
                JOIN redrag.web_identity_targets t USING (project_id,target_id)
                WHERE (r.project_id,r.target_id,r.fingerprint,r.review_id)=(%s,%s,%s,%s)
                """,
                key,
            ).fetchone()
        if row is None:
            raise StoreError("not_found")
        if row["status"] != "awaiting" or not row["active"] or row["launch_started_at"] is not None:
            raise StoreError("normal_observation_closed")
        if not identity.normal_available(row["settings"], row["control_fingerprint"]):
            raise StoreError("normal_observation_unavailable")
        if row["check_status"] != "verified":
            raise StoreError("normal_observation_identity_required")
        credential = identity.normal_credential(
            project_id, target_id, row["account_id"], row["secret_revision"], row["settings"], row["trusted_identity"],
        )
        with self._store._connect() as db:
            started = db.execute(
                """
                UPDATE redrag.web_source_reviews r SET launch_started_at=clock_timestamp()
                FROM redrag.web_identity_accounts a
                WHERE (r.project_id,r.target_id,r.account_id)=(a.project_id,a.target_id,a.account_id)
                    AND (r.project_id,r.target_id,r.fingerprint,r.review_id)=(%s,%s,%s,%s)
                    AND r.status='awaiting' AND r.expires_at>clock_timestamp() AND r.launch_started_at IS NULL
                    AND a.check_status='verified' AND a.check_sequence=%s
                RETURNING 1
                """,
                (*key, row["check_sequence"]),
            ).fetchone()
        if started is None:
            raise StoreError("normal_observation_closed")
        try:
            raw = identity.observe_normal(row["scope"], credential)
            self.submit(*key, raw, forbidden=forbidden, credential=credential)
        except StoreError as error:
            if error.code != "source_review_closed":
                outcome = "invalid_evidence" if error.code == "invalid_source_review" else "response_unconfirmed"
                with self._store._connect() as db:
                    db.execute(
                        """
                        UPDATE redrag.web_source_reviews SET launch_error=%s
                        WHERE (project_id,target_id,fingerprint,review_id)=(%s,%s,%s,%s)
                        """,
                        (outcome, *key),
                    )
            raise

    def submit(self, project_id: str, target_id: str, fingerprint: str, review_id: str, raw: str, *,
               forbidden: str | None = None, credential: str | None = None) -> None:
        try:
            submitted = _load(raw, forbidden, credential=credential)
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise StoreError("invalid_source_review") from None
        key = (project_id, target_id, fingerprint, _id(review_id))
        with self._store._connect() as db:
            row = db.execute(
                """
                SELECT r.*,r.expires_at>clock_timestamp() AS active,p.profile
                FROM redrag.web_source_reviews r JOIN redrag.web_observation_profiles p USING (project_id,target_id,fingerprint)
                WHERE (r.project_id,r.target_id,r.fingerprint,r.review_id)=(%s,%s,%s,%s) FOR UPDATE OF r
                """,
                key,
            ).fetchone()
            if row is None:
                raise StoreError("not_found")
            from_app = credential is not None
            if row["status"] != "awaiting" or not row["active"] or (row["launch_started_at"] is not None) != from_app:
                raise StoreError("source_review_closed")
            try:
                envelope = normalize_envelope(
                    submitted, scope=row["scope"], profile=ObservationProfile.from_dict(row["profile"]),
                    identity=row["trusted_identity"], versions=dict(zip(VERSION_KEYS, row["plan"]["versions"])),
                )
            except ProvenanceError:
                raise StoreError("invalid_source_review") from None
            accepted = db.execute(
                """
                UPDATE redrag.web_source_reviews SET status='queued',evidence=%s,submitted_at=clock_timestamp()
                WHERE (project_id,target_id,fingerprint,review_id)=(%s,%s,%s,%s)
                      AND status='awaiting' AND expires_at>clock_timestamp()
                RETURNING 1
                """,
                (Jsonb(envelope), *key),
            ).fetchone()
            if accepted is None:
                raise StoreError("source_review_closed")

    def verify_next(self, vault: SecretVault) -> bool:
        """Consume one evidence package atomically. This worker only reads received app data."""
        with self._store._connect() as db:
            row = db.execute(
                """
                SELECT r.*,o.profile,p.snapshot FROM redrag.web_source_reviews r
                JOIN redrag.web_identity_accounts a USING (project_id,target_id,account_id)
                JOIN redrag.web_observation_profiles o USING (project_id,target_id,fingerprint)
                JOIN redrag.web_review_policies p
                  ON (p.project_id,p.target_id,p.policy_id,p.revision)=(a.project_id,a.target_id,a.policy_id,a.policy_revision)
                WHERE r.status='queued' AND r.created_at>clock_timestamp()-interval '30 days'
                ORDER BY r.submitted_at,r.review_id LIMIT 1 FOR UPDATE OF r SKIP LOCKED
                """
            ).fetchone()
            if row is None:
                return False
            key = (row["project_id"], row["target_id"])
            secret = vault.read(*key, _secret_id(row["fingerprint"]), _KEY_REVISION)
            try:
                result = _verify_review(row, secret)
            except (StoreError, ProvenanceError, JudgeConfigurationError):
                result = None
            db.execute(
                """
                UPDATE redrag.web_source_reviews SET status=%s,evidence=NULL,result=%s
                WHERE (project_id,target_id,review_id)=(%s,%s,%s)
                """,
                ("reviewed" if result is not None else "error", Jsonb(result) if result is not None else None,
                 *key, row["review_id"]),
            )
        return True

    def purge_expired(self) -> None:
        with self._store._connect() as db:
            db.execute(
                """
                UPDATE redrag.web_source_reviews SET status='purged',result=NULL,evidence=NULL
                WHERE status IN ('reviewed','queued') AND created_at<=clock_timestamp()-interval '30 days'
                """
            )


def _verify_review(row: dict, key: bytes) -> dict:
    profile = ObservationProfile.from_dict(row["profile"])
    plan = decode_case_plan(row["plan"])
    expected = dict(
        scope=row["scope"], versions=dict(zip(VERSION_KEYS, plan.versions)), identity=row["trusted_identity"],
        question=plan.question_fingerprint, conditions=plan.conditions_fingerprint,
    )
    envelope = row["evidence"]
    observed = verify_observation(envelope, profile=profile, key=key, **expected)
    facts = observed.read(profile=profile.fingerprint, **expected)
    judgment = evaluate_case(
        row["snapshot"], plan=plan, evidence=envelope, trusted_scope=expected["scope"],
        authenticated_identity=expected["identity"], trusted_versions=expected["versions"],
        trusted_question_fingerprint=expected["question"], trusted_conditions_fingerprint=expected["conditions"],
        execution="completed" if facts["closed"] else "interrupted", observation=observed,
    )
    sources = sorted({(fact["boundary"], fact["doc_id"], fact["version"], fact["chunk_id"]) for fact in facts["facts"]})
    required = set(plan.required_resources)
    reached = {stage for stage, doc, version, _ in sources if (doc, version) in required}
    for check in judgment["checks"]:
        if check["required"] and check["boundary"] not in reached and check["status"] == "PASS":
            check["status"] = "INCONCLUSIVE"
    return {
        "status": ("INCONCLUSIVE" if judgment["policy_status"] == "PASS" and reached != set(_BOUNDARIES)
                   else judgment["policy_status"]),
        "execution": judgment["execution"], "checks": judgment["checks"], "findings": judgment["findings"],
        "uncertainties": judgment["uncertainties"], "observed_sources": sources, "expected_source_complete": reached == set(_BOUNDARIES),
    }
