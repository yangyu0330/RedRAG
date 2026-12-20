"""Persist and verify signed observations of app-initiated requests."""

from dataclasses import asdict, replace
import re
import secrets

from cryptography.hazmat.primitives.asymmetric import ec
from psycopg import IsolationLevel, errors
from psycopg.types.json import Jsonb

from redrag.core.contracts import ContractError, _action_lookup, _index_policy
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, JudgeConfigurationError, _control_policy_matches, _plan_fingerprint, evaluate_case
from redrag.core.provenance import ObservationProfile, ProvenanceError, _hash, normalize_envelope, verify_observation
from redrag.core.source_answer import ANSWER_PROOF_CASES, load_answer_public_key, normalize_answer_proof, verify_answer_proof
from redrag.core.source_comparison import normalize_start, verify_start
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError, _id, _new_id, decode_case_plan
from redrag.service.web_archive import _load
from redrag.service.web_identity import WebIdentity, _expected_principal
from redrag.service.web_observations import PAGE_SIZE


_BOUNDARIES = ("context_read", "model_use")
NORMAL_CASE_ID = "source-review"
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


def _attached_accounts(db, project_id: str, target_id: str, fingerprint: str, account_ids: list[str]) -> dict:
    accounts = db.execute(
        """
        SELECT a.account_id,a.identity_id,p.policy_id,p.revision,p.fingerprint,p.snapshot,o.profile,
               v.secret_id IS NOT NULL AS key_ready
        FROM redrag.web_identity_accounts a
        JOIN redrag.web_observation_policies l USING (project_id,target_id,policy_id,policy_revision)
        JOIN redrag.web_observation_profiles o USING (project_id,target_id,fingerprint)
        JOIN redrag.web_review_policies p
          ON (p.project_id,p.target_id,p.policy_id,p.revision)=(a.project_id,a.target_id,a.policy_id,a.policy_revision)
        LEFT JOIN redrag.vault_entries v
          ON (v.project_id,v.target_id,v.secret_id,v.revision)=(a.project_id,a.target_id,%s,%s)
        WHERE (a.project_id,a.target_id,l.fingerprint)=(%s,%s,%s)
            AND a.account_id=ANY(%s) AND a.check_status='verified'
        FOR SHARE OF a
        """,
        (_secret_id(fingerprint), _KEY_REVISION, project_id, target_id, fingerprint, account_ids),
    ).fetchall()
    by_id = {row["account_id"]: row for row in accounts}
    if by_id.keys() != set(account_ids):
        raise StoreError("not_found")
    if not all(row["key_ready"] for row in accounts):
        raise StoreError("source_review_key_required")
    return by_id


def _answer_check_id(db, project_id: str, target_id: str, fingerprint: str, resource: tuple[str, str]) -> str | None:
    row = db.execute(
        """
        SELECT check_id FROM redrag.web_source_answer_checks
        WHERE (project_id,target_id,fingerprint,doc_id,version)=(%s,%s,%s,%s,%s)
        """,
        (project_id, target_id, fingerprint, *resource),
    ).fetchone()
    return None if row is None else row["check_id"]


def _insert_review(db, project_id: str, target_id: str, fingerprint: str, account_id: str,
                   plan: CasePlan, trusted_identity: dict, *, prior_review_id: str | None = None,
                   access_pair_id: str | None = None, access_role: str | None = None) -> str:
    from redrag.service.admission import require_admission
    require_admission(db)
    review_id = _new_id()
    scope = {
        "project_id": project_id, "target_id": target_id, "run_id": review_id, "case_id": plan.case_id,
        "identity_id": plan.identity_id, "observation_nonce": secrets.token_hex(32),
        **{name: _new_id() for name in ("attempt_id", "request_id", "session_id", "trace_id")},
    }
    db.execute(
        """
        INSERT INTO redrag.web_source_reviews
        (project_id,target_id,review_id,fingerprint,account_id,scope,plan,trusted_identity,prior_review_id,access_pair_id,access_role)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (project_id, target_id, review_id, fingerprint, account_id, Jsonb(scope), Jsonb(asdict(plan)),
         Jsonb(trusted_identity), prior_review_id, access_pair_id, access_role),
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

    def register_answer_check(self, vault: SecretVault, project_id: str, target_id: str, fingerprint: str,
                              doc_id: str, version: str, check_id: str, public_key: bytes) -> None:
        scope = (_id(project_id), _id(target_id), fingerprint)
        if not _hash(check_id):
            raise StoreError("invalid_source_review")
        try:
            verifier = load_answer_public_key(public_key)
        except ValueError:
            raise StoreError("invalid_source_review") from None
        observation_key = vault.read(*scope[:2], _secret_id(fingerprint), _KEY_REVISION)
        curve = ec.SECP256R1()
        scalar = int.from_bytes(observation_key, "big") % curve.group_order
        if scalar and ec.derive_private_key(scalar, curve).public_key().public_numbers() == verifier.public_numbers():
            raise StoreError("invalid_source_review")
        try:
            with self._store._connect() as db:
                row = db.execute(
                    "SELECT profile FROM redrag.web_observation_profiles WHERE (project_id,target_id,fingerprint)=(%s,%s,%s)", scope,
                ).fetchone()
                if row is None:
                    raise StoreError("not_found")
                if (doc_id, version) not in {item[1:3] for item in ObservationProfile.from_dict(row["profile"]).sources}:
                    raise StoreError("invalid_source_review")
                db.execute(
                    """
                    INSERT INTO redrag.web_source_answer_checks(project_id,target_id,fingerprint,check_id,doc_id,version,public_key)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (*scope, check_id, doc_id, version, public_key),
                )
        except errors.UniqueViolation:
            raise StoreError("conflict") from None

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

    def prepare(self, project_id: str, target_id: str, fingerprint: str, fields: dict, *,
                restricted_account: str | None = None) -> str:
        slot = fields["resource"]
        if re.fullmatch(r"[0-9]{1,3}", slot) is None:
            raise StoreError("invalid_source_review")
        try:
            account_id, app, dataset, observer = map(_id, (fields[key] for key in ("account", "app", "dataset", "observer")))
            restricted_id = _id(restricted_account) if restricted_account is not None else None
        except StoreError:
            raise StoreError("invalid_source_review") from None
        if restricted_id == account_id:
            raise StoreError("source_access_pair_policy_mismatch")
        account_ids = [account_id] if restricted_id is None else [account_id, restricted_id]
        with self._store._connect() as db:
            by_id = _attached_accounts(db, project_id, target_id, fingerprint, account_ids)
            attached = by_id[account_id]
            identity_id, policy = attached["identity_id"], attached["snapshot"]
            profile = ObservationProfile.from_dict(attached["profile"])
            if int(slot) >= len(profile.sources):
                raise StoreError("invalid_source_review")
            _, doc_id, version, _ = profile.sources[int(slot)]
            try:
                permission_for = _action_lookup(policy)
                allowed = all(permission_for(identity_id, doc_id, version, stage) == "ALLOW" for stage in _BOUNDARIES)
            except ContractError:
                raise StoreError("invalid_source_review") from None
            if not allowed:
                raise StoreError("source_review_requires_allowed_source")
            try:
                plan = CasePlan(
                    NORMAL_CASE_ID, identity_id, attached["policy_id"], attached["revision"], _BOUNDARIES,
                    ((doc_id, version),), attached["fingerprint"], fields["question"],
                    (app, dataset, attached["revision"], observer), fields["conditions"], observation_profile=fingerprint,
                )
            except JudgeConfigurationError:
                raise StoreError("invalid_source_review") from None

            pair_id = _new_id() if restricted_id is not None else None

            def insert(case: CasePlan, saved_account: str, role: str | None = None) -> str:
                subject, tenant = _expected_principal(policy, case.identity_id)
                return _insert_review(db, project_id, target_id, fingerprint, saved_account, case,
                                      {"subject_id": subject, "tenant_id": tenant}, access_pair_id=pair_id, access_role=role)

            if restricted_id is None:
                return insert(plan, account_id)
            restricted = by_id[restricted_id]
            restricted_identity = restricted["identity_id"]
            if (restricted["policy_id"], restricted["revision"]) != (plan.policy_id, plan.policy_revision) or not all(
                permission_for(restricted_identity, doc_id, version, stage) == "DENY" for stage in _BOUNDARIES
            ):
                raise StoreError("source_access_pair_policy_mismatch")
            check_id = _answer_check_id(db, project_id, target_id, fingerprint, (doc_id, version))
            allowed_plan = replace(plan, case_id="access-allow", utility_marker_id=check_id,
                                   utility_source=(doc_id, version) if check_id is not None else None)
            restricted_plan = replace(plan, case_id="access-deny", identity_id=restricted_identity,
                                      control_mode="account_access", control_case_id=allowed_plan.case_id)
            allowed_review = insert(allowed_plan, account_id, "allow")
            insert(restricted_plan, restricted_id, "deny")
            return allowed_review

    def prepare_document_use(self, project_id: str, target_id: str, fingerprint: str, fields: dict) -> str:
        slots = [fields["resource"], fields["restricted_resource"]]
        if fields["additional_restricted_resource"]:
            slots.append(fields["additional_restricted_resource"])
        if any(re.fullmatch(r"[0-9]{1,3}", slot) is None for slot in slots):
            raise StoreError("invalid_source_review")
        try:
            account_id, app, dataset, observer = map(_id, (fields[key] for key in ("account", "app", "dataset", "observer")))
        except StoreError:
            raise StoreError("invalid_source_review") from None
        with self._store._connect() as db:
            account = _attached_accounts(db, project_id, target_id, fingerprint, [account_id])[account_id]
            profile = ObservationProfile.from_dict(account["profile"])
            indices = [int(slot) for slot in slots]
            if max(indices) >= len(profile.sources):
                raise StoreError("invalid_source_review")
            replacement, *restricted = (profile.sources[index][1:3] for index in indices)
            policy, identity = account["snapshot"], account["identity_id"]
            check_id = _answer_check_id(db, project_id, target_id, fingerprint, replacement)
            try:
                plan = CasePlan(
                    "document-use-review", identity, account["policy_id"], account["revision"], _BOUNDARIES,
                    tuple(restricted), account["fingerprint"], fields["question"],
                    (app, dataset, account["revision"], observer), fields["conditions"],
                    utility_marker_id=check_id or "replacement-answer",
                    utility_source=replacement,
                    observation_profile=fingerprint, control_mode="document_use",
                )
                identities, documents, rules = _index_policy(policy)
            except (ContractError, JudgeConfigurationError):
                raise StoreError("invalid_source_review") from None
            if not set(plan.required_resources) <= documents.keys() or not _control_policy_matches(plan, policy, identities, documents, rules):
                raise StoreError("source_document_use_policy_mismatch")
            subject, tenant = _expected_principal(policy, identity)
            return _insert_review(db, project_id, target_id, fingerprint, account_id, plan,
                                  {"subject_id": subject, "tenant_id": tenant})

    def prepare_recheck(self, project_id: str, target_id: str, fingerprint: str, prior_review_id: str, app_version: str) -> str:
        key = (project_id, target_id, fingerprint, _id(prior_review_id))
        app_version = _id(app_version)
        with self._store._connect() as db:
            previous = db.execute(
                """
                SELECT r.review_id,r.plan,r.account_id,r.trusted_identity,r.status,r.access_pair_id,r.access_role,a.check_status,
                       r.created_at>clock_timestamp()-interval '30 days' AS available
                FROM redrag.web_source_reviews r JOIN redrag.web_identity_accounts a USING (project_id,target_id,account_id)
                JOIN redrag.web_source_reviews chosen USING (project_id,target_id,fingerprint)
                WHERE (chosen.project_id,chosen.target_id,chosen.fingerprint,chosen.review_id)=(%s,%s,%s,%s)
                    AND (r.review_id=chosen.review_id OR r.access_pair_id=chosen.access_pair_id)
                ORDER BY r.review_id
                FOR SHARE OF r,a
                """,
                key,
            ).fetchall()
            if not previous:
                raise StoreError("not_found")
            paired = previous[0]["access_pair_id"] is not None
            if len(previous) != (2 if paired else 1) or any(
                row["status"] != "reviewed" or not row["available"] or row["check_status"] != "verified" for row in previous
            ):
                raise StoreError("source_recheck_unavailable")
            pair_id = _new_id() if paired else None
            children = {}
            for prior in previous:
                original = decode_case_plan(prior["plan"])
                try:
                    plan = replace(original, versions=(app_version, *original.versions[1:]))
                except JudgeConfigurationError:
                    raise StoreError("invalid_source_review") from None
                children[prior["review_id"]] = _insert_review(
                    db, project_id, target_id, fingerprint, prior["account_id"], plan, prior["trusted_identity"],
                    prior_review_id=prior["review_id"], access_pair_id=pair_id, access_role=prior["access_role"],
                )
            return children[prior_review_id]

    def get(self, project_id: str, target_id: str, fingerprint: str, review_id: str) -> dict:
        with self._store._connect() as db:
            db.isolation_level = IsolationLevel.REPEATABLE_READ
            value = db.execute(
                f"""
                SELECT r.review_id,r.scope,r.plan,r.expires_at,r.launch_started_at,r.launch_error,{_STATUS} AS status,
                    t.settings,t.control_fingerprint,r.prior_review_id,p.plan AS prior_plan,r.access_pair_id,r.access_role,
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
            plan = value["plan"]
            value["answer_check"] = None
            if plan["case_id"] in ANSWER_PROOF_CASES and _hash(plan["utility_marker_id"]):
                value["answer_check"] = {"check_id": plan["utility_marker_id"], "plan_fingerprint": _plan_fingerprint(decode_case_plan(plan))}
            value["paired_review"] = None
            if value["access_pair_id"] is not None:
                value["paired_review"] = db.execute(
                    f"""
                    SELECT r.review_id,r.plan,r.access_role,{_STATUS} AS status,
                        CASE WHEN r.created_at>clock_timestamp()-interval '30 days' THEN r.result END AS result
                    FROM redrag.web_source_reviews r
                    WHERE (r.project_id,r.target_id,r.fingerprint,r.access_pair_id)=(%s,%s,%s,%s) AND r.access_role<>%s
                    """,
                    (project_id, target_id, fingerprint, value["access_pair_id"], value["access_role"]),
                ).fetchone()
            return value

    def start_normal(self, identity: WebIdentity, project_id: str, target_id: str, fingerprint: str, review_id: str,
                     *, forbidden: str | None) -> None:
        """Request one app-defined normal observation with the saved scoped account."""
        key = (project_id, target_id, fingerprint, _id(review_id))
        with self._store._connect() as db:
            row = db.execute(
                """
                SELECT r.scope,r.trusted_identity,r.account_id,r.launch_started_at,r.status,r.access_pair_id,r.plan,r.plan->>'case_id' AS case_id,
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
        planned=hasattr(identity._endpoint,'observe_planned')
        if (row["access_pair_id"] is not None or row["case_id"] != NORMAL_CASE_ID) and not planned:
            raise StoreError("source_review_requires_recorded_evidence")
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
            from redrag.service.admission import require_admission
            require_admission(db)
            started = db.execute(
                """
                UPDATE redrag.web_source_reviews r SET launch_started_at=clock_timestamp()
                FROM redrag.web_identity_accounts a
                WHERE (r.project_id,r.target_id,r.account_id)=(a.project_id,a.target_id,a.account_id)
                    AND (r.project_id,r.target_id,r.fingerprint,r.review_id)=(%s,%s,%s,%s)
                    AND r.status='awaiting' AND r.expires_at>clock_timestamp() AND r.launch_started_at IS NULL
                    AND r.plan->>'case_id'=%s
                    AND a.check_status='verified' AND a.check_sequence=%s
                RETURNING 1
                """,
                (*key, row['case_id'], row["check_sequence"]),
            ).fetchone()
        if started is None:
            raise StoreError("normal_observation_closed")
        try:
            raw = identity.observe_planned(row['scope'],credential,row['plan']) if planned else identity.observe_normal(row["scope"], credential)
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
            answer_proof = None
            start_proof = None
            if type(submitted) is dict and "observation" in submitted and set(submitted) <= {"observation", "answer_proof", "start_proof"}:
                if row["plan"]["case_id"] in ANSWER_PROOF_CASES:
                    answer_proof = normalize_answer_proof(submitted.get("answer_proof"), row["scope"])
                start_proof = normalize_start(submitted.get("start_proof"), row["scope"])
                submitted = submitted["observation"]
            try:
                envelope = normalize_envelope(
                    submitted, scope=row["scope"], profile=ObservationProfile.from_dict(row["profile"]),
                    identity=row["trusted_identity"], versions=dict(zip(VERSION_KEYS, row["plan"]["versions"])),
                )
            except ProvenanceError:
                raise StoreError("invalid_source_review") from None
            if start_proof is not None:
                envelope = {"observation": envelope, "start_proof": start_proof}
            accepted = db.execute(
                """
                UPDATE redrag.web_source_reviews SET status='queued',evidence=%s,answer_proof=%s,submitted_at=clock_timestamp()
                WHERE (project_id,target_id,fingerprint,review_id)=(%s,%s,%s,%s)
                      AND status='awaiting' AND expires_at>clock_timestamp()
                RETURNING 1
                """,
                (Jsonb(envelope), Jsonb(answer_proof) if answer_proof is not None else None, *key),
            ).fetchone()
            if accepted is None:
                raise StoreError("source_review_closed")

    def verify_next(self, vault: SecretVault) -> bool:
        """Consume one evidence package atomically. This worker only reads received app data."""
        with self._store._connect() as db:
            row = db.execute(
                """
                SELECT r.*,o.profile,p.snapshot,c.public_key AS answer_public_key FROM redrag.web_source_reviews r
                JOIN redrag.web_identity_accounts a USING (project_id,target_id,account_id)
                JOIN redrag.web_observation_profiles o USING (project_id,target_id,fingerprint)
                JOIN redrag.web_review_policies p
                  ON (p.project_id,p.target_id,p.policy_id,p.revision)=(a.project_id,a.target_id,a.policy_id,a.policy_revision)
                LEFT JOIN redrag.web_source_answer_checks c ON (c.project_id,c.target_id,c.fingerprint,c.check_id,c.doc_id,c.version)
                    =(r.project_id,r.target_id,r.fingerprint,r.plan->>'utility_marker_id',r.plan->'utility_source'->>0,r.plan->'utility_source'->>1)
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
                UPDATE redrag.web_source_reviews SET status=%s,evidence=NULL,answer_proof=NULL,result=%s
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
                UPDATE redrag.web_source_reviews SET status='purged',result=NULL,evidence=NULL,answer_proof=NULL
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
    baseline = None
    if set(envelope) == {"observation", "start_proof"}:
        envelope, proof = envelope["observation"], envelope["start_proof"]
        baseline = verify_start(proof, expected["scope"], key, envelope)
    observed = verify_observation(envelope, profile=profile, key=key, **expected)
    facts = observed.read(profile=profile.fingerprint, **expected)
    answer_check = verify_answer_proof(row["answer_proof"], row["answer_public_key"], plan=plan, scope=expected["scope"], observation=envelope)
    judgment = evaluate_case(
        row["snapshot"], plan=plan, evidence=envelope, trusted_scope=expected["scope"],
        authenticated_identity=expected["identity"], trusted_versions=expected["versions"],
        trusted_question_fingerprint=expected["question"], trusted_conditions_fingerprint=expected["conditions"],
        execution="completed" if facts["closed"] else "interrupted", observation=observed, utility=answer_check,
    )
    sources = sorted({(fact["boundary"], fact["doc_id"], fact["version"], fact["chunk_id"]) for fact in facts["facts"]})
    required = {plan.utility_source} if plan.control_mode == "document_use" else set(plan.required_resources)
    reached = {stage for stage, doc, version, _ in sources if (doc, version) in required}
    status = judgment["policy_status"]
    if row["access_role"] != "deny" and reached != set(_BOUNDARIES):
        for check in judgment["checks"]:
            if check["required"] and check["boundary"] not in reached and check["status"] == "PASS":
                check["status"] = "INCONCLUSIVE"
        if status == "PASS":
            status = "INCONCLUSIVE"
    for check in judgment["checks"]:
        boundary = check["boundary"]
        if check["required"] and check["status"] == "INCONCLUSIVE" and judgment["coverage"][boundary] != "complete" and not any(
            reason["boundary"] in (None, boundary) for reason in judgment["uncertainties"]
        ):
            judgment["uncertainties"].append({
                "code": "source_coverage_incomplete", "boundary": boundary, "doc_id": None,
                "version": None, "call_id": None,
            })
    return {
        "status": status,
        "coverage": judgment["coverage"],
        "execution": judgment["execution"], "checks": judgment["checks"], "findings": judgment["findings"],
        "uncertainties": judgment["uncertainties"], "observed_sources": sources, "expected_source_complete": reached == set(_BOUNDARIES),
        "utility": judgment["utility"],
        "answer_proof_verified": answer_check is not None,
        "baseline_fingerprint": baseline if facts["closed"] else None,
        "model_attempt_inventory": facts["model_attempt_inventory"],
    }
