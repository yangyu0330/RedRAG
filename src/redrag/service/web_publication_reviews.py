"""Prepare and review prior publication observations for an enrolled app."""

from psycopg.types.json import Jsonb

from redrag.core.contracts import ContractError
from redrag.core.f4_review import BOUNDARIES, SIDES, review_f4, validate_f4_plan
from redrag.core.judge import JudgeConfigurationError
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError, _id, _new_id
from redrag.service.web_archive import _load
from redrag.service.web_observations import PAGE_SIZE


CONTROL_FIELDS = {
    (boundary, side): f"{boundary}_{side}" for boundary in BOUNDARIES for side in SIDES
}
_KEY_ID = "publication-observer"
_KEY_REVISION = "1"
_RECENT = "r.created_at > clock_timestamp() - interval '30 days'"
_STATUS = """
    CASE WHEN r.result IS NOT NULL THEN r.result->>'status'
         WHEN r.expires_at <= clock_timestamp() THEN 'expired'
         ELSE 'awaiting'
    END
"""
_DETAIL_COLUMNS = f"r.review_id,r.plan,r.policy_id,r.policy_revision,r.prior_review_id,r.created_at,r.expires_at,r.result,{_STATUS} AS status"


def _insert_review(db, policy: dict, plan: dict, *, prior_review_id: str | None = None) -> str:
    plan = {**plan, "request_ids": {boundary: {side: _new_id() for side in SIDES} for boundary in BOUNDARIES}}
    try:
        validate_f4_plan(policy, plan)
    except (ContractError, JudgeConfigurationError):
        raise StoreError("invalid_publication_review") from None
    review_id = _new_id()
    db.execute(
        """
        INSERT INTO redrag.web_publication_reviews(project_id,target_id,review_id,policy_id,policy_revision,plan,prior_review_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
        """,
        (plan["project_id"], plan["target_id"], review_id, policy["policy_id"], policy["revision"], Jsonb(plan), prior_review_id),
    )
    return review_id


class WebPublicationReviews:
    def __init__(self, store: Store):
        self._store = store

    def register_key(self, vault: SecretVault, project_id: str, target_id: str, key: bytes) -> None:
        scope = (_id(project_id), _id(target_id))
        if type(key) is not bytes or len(key) != 32:
            raise StoreError("invalid_publication_review")
        with self._store._connect() as db:
            saved = db.execute(
                "SELECT 1 FROM redrag.web_identity_targets WHERE (project_id,target_id)=(%s,%s)", scope,
            ).fetchone()
        if saved is None:
            raise StoreError("not_found")
        vault.put(*scope, _KEY_ID, _KEY_REVISION, key)

    def listing(self, project_id: str, target_id: str, page: int) -> tuple[list[dict], bool]:
        with self._store._connect() as db:
            reviews = db.execute(
                f"""
                SELECT r.review_id,r.plan->>'doc_id' AS doc_id,r.plan->>'version' AS version,
                       r.created_at,{_STATUS} AS status
                FROM redrag.web_publication_reviews r WHERE (r.project_id,r.target_id)=(%s,%s) AND {_RECENT}
                ORDER BY r.created_at DESC,r.review_id LIMIT %s OFFSET %s
                """,
                (project_id, target_id, PAGE_SIZE + 1, page * PAGE_SIZE),
            ).fetchall()
            key_ready = self._key_registered(db, project_id, target_id)
        return reviews, key_ready

    def _key_registered(self, db, project_id: str, target_id: str) -> bool:
        return db.execute(
            "SELECT 1 FROM redrag.vault_entries WHERE (project_id,target_id,secret_id,revision)=(%s,%s,%s,%s)",
            (project_id, target_id, _KEY_ID, _KEY_REVISION),
        ).fetchone() is not None

    def prepare(self, project_id: str, target_id: str, endpoint_fingerprint: bytes, fields: dict) -> str:
        scope = (project_id, _id(target_id))
        selections = {slot: _id(fields[name]) for slot, name in CONTROL_FIELDS.items()}
        with self._store._connect() as db:
            accounts = db.execute(
                """
                SELECT a.account_id,a.identity_id,a.policy_id,a.policy_revision,p.fingerprint,p.snapshot
                FROM redrag.web_identity_accounts a
                JOIN redrag.web_identity_targets t USING (project_id,target_id)
                JOIN redrag.web_review_policies p
                  ON (p.project_id,p.target_id,p.policy_id,p.revision)=(a.project_id,a.target_id,a.policy_id,a.policy_revision)
                WHERE (a.project_id,a.target_id)=(%s,%s) AND a.account_id=ANY(%s)
                    AND a.check_status='verified' AND t.control_fingerprint=%s
                """,
                (*scope, list(set(selections.values())), endpoint_fingerprint),
            ).fetchall()
            attached = {row["account_id"]: row for row in accounts}
            revisions = {(row["policy_id"], row["policy_revision"]) for row in accounts}
            if set(attached) != set(selections.values()) or len(revisions) != 1:
                raise StoreError("invalid_publication_review")
            if not self._key_registered(db, *scope):
                raise StoreError("publication_key_required")
            source = accounts[0]
            plan = {
                "project_id": project_id, "target_id": target_id,
                **{name: fields[name] for name in ("doc_id", "version", "app_revision", "dataset_revision")},
                "policy_fingerprint": source["fingerprint"],
                "cases": {
                    boundary: {side: attached[selections[boundary, side]]["identity_id"] for side in SIDES}
                    for boundary in BOUNDARIES
                },
            }
            return _insert_review(db, source["snapshot"], plan)

    def prepare_recheck(self, project_id: str, target_id: str, endpoint_fingerprint: bytes, prior_review_id: str, app_revision: str) -> str:
        """Prepare a new capture scope from the previous registered conditions."""
        scope = (project_id, _id(target_id))
        prior_review_id = _id(prior_review_id)
        with self._store._connect() as db:
            prior = db.execute(
                f"""
                SELECT r.plan,r.policy_id,r.policy_revision,r.result IS NOT NULL AS submitted,p.snapshot,t.control_fingerprint
                FROM redrag.web_publication_reviews r
                JOIN redrag.web_identity_targets t USING (project_id,target_id)
                JOIN redrag.web_review_policies p
                  ON (p.project_id,p.target_id,p.policy_id,p.revision)=(r.project_id,r.target_id,r.policy_id,r.policy_revision)
                WHERE (r.project_id,r.target_id,r.review_id)=(%s,%s,%s) AND {_RECENT}
                FOR SHARE OF r
                """,
                (*scope, prior_review_id),
            ).fetchone()
            if prior is None:
                raise StoreError("not_found")
            if not prior["submitted"] or prior["control_fingerprint"] != endpoint_fingerprint:
                raise StoreError("publication_recheck_unavailable")
            principals = {identity for roles in prior["plan"]["cases"].values() for identity in roles.values()}
            accounts = db.execute(
                """
                SELECT identity_id FROM redrag.web_identity_accounts
                WHERE (project_id,target_id,policy_id,policy_revision)=(%s,%s,%s,%s)
                    AND identity_id=ANY(%s) AND check_status='verified'
                FOR SHARE
                """,
                (*scope, prior["policy_id"], prior["policy_revision"], list(principals)),
            ).fetchall()
            if {account["identity_id"] for account in accounts} != principals:
                raise StoreError("publication_recheck_unavailable")
            if not self._key_registered(db, *scope):
                raise StoreError("publication_key_required")
            return _insert_review(db, prior["snapshot"], {**prior["plan"], "app_revision": app_revision}, prior_review_id=prior_review_id)

    def get(self, project_id: str, target_id: str, review_id: str) -> dict:
        with self._store._connect() as db:
            saved = db.execute(
                f"""
                SELECT {_DETAIL_COLUMNS}, EXISTS (
                    SELECT 1 FROM redrag.web_publication_reviews p
                    WHERE (p.project_id,p.target_id,p.review_id)=(r.project_id,r.target_id,r.prior_review_id)
                        AND p.created_at>clock_timestamp()-interval '30 days'
                ) AS prior_available
                FROM redrag.web_publication_reviews r WHERE (r.project_id,r.target_id,r.review_id)=(%s,%s,%s) AND {_RECENT}
                """,
                (project_id, target_id, _id(review_id)),
            ).fetchone()
        if saved is None:
            raise StoreError("not_found")
        return saved

    def compare(self, project_id: str, target_id: str, before: str, after: str) -> tuple[dict, dict]:
        before, after = _id(before), _id(after)
        if before == after:
            raise StoreError("invalid_publication_comparison")
        with self._store._connect() as db:
            rows = db.execute(
                f"""
                SELECT {_DETAIL_COLUMNS}
                FROM redrag.web_publication_reviews r WHERE (r.project_id,r.target_id)=(%s,%s)
                    AND r.review_id=ANY(%s) AND {_RECENT}
                """,
                (project_id, target_id, [before, after]),
            ).fetchall()
        if len(rows) != 2:
            raise StoreError("not_found")
        by_id = {row["review_id"]: row for row in rows}
        earlier, later = by_id[before], by_id[after]
        if earlier["created_at"] > later["created_at"] or earlier["result"] is None or later["result"] is None:
            raise StoreError("invalid_publication_comparison")
        return earlier, later

    def submit(self, vault: SecretVault, project_id: str, target_id: str, review_id: str, raw: str, *, forbidden: str | None) -> None:
        scope = (project_id, target_id, _id(review_id))
        saved = self.get(*scope)
        if saved["status"] != "awaiting":
            raise StoreError("publication_review_closed")
        try:
            envelope = _load(raw, forbidden)
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise StoreError("invalid_publication_evidence") from None
        try:
            key = vault.read(project_id, target_id, _KEY_ID, _KEY_REVISION)
        except StoreError:
            raise StoreError("publication_key_unavailable") from None

        with self._store._connect() as db:
            policy = db.execute(
                """
                SELECT snapshot FROM redrag.web_review_policies
                WHERE (project_id,target_id,policy_id,revision)=(%s,%s,%s,%s)
                """,
                (project_id, target_id, saved["policy_id"], saved["policy_revision"]),
            ).fetchone()
            result = review_f4(policy["snapshot"], plan=saved["plan"], envelope=envelope, key=key)
            if not result["authenticated_capture"]:
                raise StoreError("invalid_publication_evidence")
            updated = db.execute(
                """
                UPDATE redrag.web_publication_reviews SET result=%s,submitted_at=clock_timestamp()
                WHERE (project_id,target_id,review_id)=(%s,%s,%s)
                    AND result IS NULL AND expires_at>clock_timestamp()
                """,
                (Jsonb(result), *scope),
            )
            if updated.rowcount != 1:
                raise StoreError("publication_review_closed")

    def purge_expired(self) -> None:
        with self._store._connect() as db:
            db.execute("DELETE FROM redrag.web_publication_reviews WHERE created_at<=clock_timestamp()-interval '30 days'")
