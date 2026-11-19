"""Store canonical observation profiles for project-owned app connections."""

import re

from psycopg.types.json import Jsonb

from redrag.connector.client import _parse_json
from redrag.connector.transport import ConnectorError
from redrag.core.provenance import ObservationProfile, canonical
from redrag.service.store import Store, StoreError, _id


PROFILE_LIMIT = 1_100_000
PAGE_SIZE = 25


class WebObservations:
    def __init__(self, store: Store):
        self._store = store

    def register(self, project_id: str, target_id: str, policy: str, raw: str, *, forbidden: str | None = None) -> str:
        scope = (project_id, _id(target_id))
        try:
            policy_id, revision = map(_id, policy.split("/", 1))
            encoded = raw.encode("utf-8")
            if len(encoded) > PROFILE_LIMIT:
                raise ValueError
            profile = ObservationProfile.from_dict(_parse_json(encoded))
            metadata = profile.to_dict()
            if forbidden and forbidden.encode("ascii") in canonical(metadata):
                raise ValueError
        except (ValueError, ConnectorError):
            raise StoreError("invalid_observation_profile") from None
        fingerprint = profile.fingerprint
        with self._store._connect() as db:
            independent = db.execute(
                """
                SELECT p.snapshot->'catalog'->'documents' AS documents
                FROM redrag.web_review_policies p JOIN redrag.web_identity_targets t USING (project_id,target_id)
                WHERE (p.project_id,p.target_id,p.policy_id,p.revision)=(%s,%s,%s,%s)
                """,
                (*scope, policy_id, revision),
            ).fetchone()
            if independent is None:
                raise StoreError("not_found")
            documents = {(doc["doc_id"], doc["version"]) for doc in independent["documents"]}
            if any((doc_id, version) not in documents for _, doc_id, version, _ in profile.sources):
                raise StoreError("observation_source_unregistered")
            key = (*scope, profile.profile_id, profile.epoch)
            inserted = db.execute(
                """
                INSERT INTO redrag.web_observation_profiles(project_id,target_id,profile_id,epoch,fingerprint,profile)
                VALUES (%s,%s,%s,%s,%s,%s)
                -- The same registration can also race on the fingerprint index.
                ON CONFLICT DO NOTHING RETURNING fingerprint
                """,
                (*key, fingerprint, Jsonb(metadata)),
            ).fetchone()
            if inserted is None:
                saved = db.execute(
                    """
                    SELECT fingerprint FROM redrag.web_observation_profiles
                    WHERE (project_id,target_id,profile_id,epoch)=(%s,%s,%s,%s)
                    """,
                    key,
                ).fetchone()
                if saved is None or saved["fingerprint"] != fingerprint:
                    raise StoreError("observation_profile_conflict")
            db.execute(
                """
                INSERT INTO redrag.web_observation_policies(project_id,target_id,fingerprint,policy_id,policy_revision)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
                """,
                (*scope, fingerprint, policy_id, revision),
            )
        return fingerprint

    def list_for_target(self, project_id: str, target_id: str, page: int) -> tuple[list[dict], list[dict]]:
        scope = (project_id, _id(target_id))
        with self._store._connect() as db:
            if db.execute(
                "SELECT 1 FROM redrag.web_identity_targets WHERE (project_id,target_id)=(%s,%s)", scope,
            ).fetchone() is None:
                raise StoreError("not_found")
            policies = db.execute(
                """
                SELECT policy_id, revision FROM redrag.web_review_policies
                WHERE (project_id,target_id)=(%s,%s) ORDER BY policy_id,revision
                """,
                scope,
            ).fetchall()
            profiles = db.execute(
                """
                SELECT profile_id,epoch,fingerprint,jsonb_array_length(profile->'sources') AS sources
                FROM redrag.web_observation_profiles
                WHERE (project_id,target_id)=(%s,%s)
                ORDER BY profile_id,epoch LIMIT %s OFFSET %s
                """,
                (*scope, PAGE_SIZE + 1, page * PAGE_SIZE),
            ).fetchall()
        return policies, profiles

    def get(self, project_id: str, target_id: str, fingerprint: str) -> dict:
        if re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None:
            raise StoreError("not_found")
        key = (project_id, _id(target_id), fingerprint)
        with self._store._connect() as db:
            saved = db.execute(
                """
                SELECT profile,fingerprint FROM redrag.web_observation_profiles
                WHERE (project_id,target_id,fingerprint)=(%s,%s,%s)
                """,
                key,
            ).fetchone()
            if saved is None:
                raise StoreError("not_found")
            saved["policies"] = db.execute(
                """
                SELECT p.policy_id,p.revision,p.fingerprint
                FROM redrag.web_observation_policies l
                JOIN redrag.web_review_policies p
                    ON (p.project_id,p.target_id,p.policy_id,p.revision)=(l.project_id,l.target_id,l.policy_id,l.policy_revision)
                WHERE (l.project_id,l.target_id,l.fingerprint)=(%s,%s,%s)
                ORDER BY p.policy_id,p.revision
                """,
                key,
            ).fetchall()
        return saved
