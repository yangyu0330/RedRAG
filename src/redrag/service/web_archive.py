"""Local audit imports in a namespace separate from live attempts and results."""

from __future__ import annotations

import json

from psycopg.types.json import Jsonb

from redrag.core.evidence import VERSION_KEYS, validate_evidence
from redrag.core.judge import fingerprint_policy
from redrag.core.provenance import canonical, digest, normalize_envelope
from redrag.observer.export import _copy_and_scan, _id as _opaque_id
from redrag.service.store import Store, StoreError, _id, _new_id


FILE_LIMIT = 64 * 1024


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _invalid_constant(_constant):
    raise ValueError


def _load(raw: str, forbidden: str | None, *, credential: str | None = None):
    if len(raw.encode("utf-8")) > FILE_LIMIT:
        raise ValueError
    data = json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_constant)
    if type(data) is not dict:
        raise ValueError
    blocked = (b"\x00", forbidden.encode("ascii")) if forbidden else (b"\x00",)
    if credential:
        encoded_credential = credential.encode("ascii")
        blocked += (b"Bearer " + encoded_credential,)
        # A short token can also occur inside a UUID or digest by chance.
        if len(credential) >= 16:
            blocked += (encoded_credential,)
        elif json.dumps(credential) in json.dumps(data):
            raise ValueError
    return _copy_and_scan(data, blocked)


def _v2_references(evidence: dict) -> None:
    references = [*evidence["scope"].values(), *(evidence[key] for key in VERSION_KEYS)]
    references += [evidence["identity"]["subject_id"], evidence["identity"]["tenant_id"]]
    for event in evidence["events"]:
        references.extend((event["call_id"], event["marker_id"]))
        for document in event["documents"] or ():
            references.extend((document["doc_id"], document["version"], document["chunk_id"]))
            references.extend(document.get("derived_from_call_ids", ()))
        fingerprints = [event["request_fingerprint"], *(doc["fingerprint"] for doc in event["documents"] or ())]
        references.extend(fp["key_version"] for fp in fingerprints if fp is not None)
    if not all(_opaque_id(ref, nullable=True) for ref in references):
        raise ValueError


class ArchiveStore:
    def __init__(self, store: Store):
        self._store = store

    def import_evidence(self, project_id: str, raw: str, *, forbidden: str | None = None) -> str:
        try:
            payload = _load(raw, forbidden)
            version, scope = payload["schema_version"], payload["scope"]
            if type(scope) is not dict or type(scope.get("project_id")) is not str:
                raise ValueError
            if scope["project_id"] != project_id:
                raise StoreError("not_found")
            if version == "2.0" and payload.get("origin") == "native":
                validate_evidence(payload)
                _v2_references(payload)
            elif version == "3.0":
                normalized = normalize_envelope(payload, scope=scope)
                if canonical(normalized) != canonical(payload):
                    raise ValueError
            else:
                raise ValueError
        except StoreError:
            raise
        except (TypeError, KeyError, ValueError, UnicodeError, RecursionError, OverflowError):
            raise StoreError("invalid_archive") from None
        record_id, fingerprint = _new_id(), digest(payload)
        key = (project_id, scope["target_id"], scope["attempt_id"])
        with self._store._connect() as db:
            row = db.execute(
                """
                INSERT INTO redrag.web_archives(project_id,target_id,source_attempt_id,archive_id,source_run_id,schema_version,fingerprint,payload)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (project_id,target_id,source_attempt_id) DO NOTHING RETURNING archive_id
                """,
                (*key, record_id, scope["run_id"], version, fingerprint, Jsonb(payload)),
            ).fetchone()
            if row is not None:
                return row["archive_id"]
            previous = db.execute(
                "SELECT archive_id,fingerprint FROM redrag.web_archives WHERE (project_id,target_id,source_attempt_id)=(%s,%s,%s)",
                key,
            ).fetchone()
            if previous["fingerprint"] != fingerprint:
                raise StoreError("archive_conflict")
            return previous["archive_id"]

    def archive(self, project_id: str, archive_id: str) -> dict:
        with self._store._connect() as db:
            row = db.execute(
                """
                SELECT archive_id,target_id,source_run_id,source_attempt_id,schema_version,created_at,purged_at,
                       CASE WHEN created_at>clock_timestamp()-interval '30 days' THEN payload END AS payload
                FROM redrag.web_archives WHERE project_id=%s AND archive_id=%s
                """,
                (project_id, archive_id),
            ).fetchone()
        if row is None:
            raise StoreError("not_found")
        return row

    def archives(self, project_id: str, page: int) -> list[dict]:
        with self._store._connect() as db:
            return db.execute(
                """
                SELECT archive_id,target_id,source_run_id,schema_version,created_at
                FROM redrag.web_archives WHERE project_id=%s ORDER BY created_at DESC,archive_id DESC OFFSET %s LIMIT 26
                """,
                (project_id, page * 25),
            ).fetchall()

    def purge_expired(self) -> None:
        with self._store._connect() as db:
            db.execute(
                """
                UPDATE redrag.web_archives SET payload=NULL,purged_at=clock_timestamp()
                WHERE purged_at IS NULL AND created_at<=clock_timestamp()-interval '30 days'
                """
            )

    def import_policy(self, project_id: str, raw: str, *, forbidden: str | None = None) -> None:
        try:
            snapshot = _load(raw, forbidden)
            if type(snapshot.get("project_id")) is not str:
                raise ValueError
            if snapshot["project_id"] != project_id:
                raise StoreError("not_found")
            if snapshot.get("origin") != "native":
                raise ValueError
            key = (project_id, *(_id(snapshot[field]) for field in ("target_id", "policy_id", "revision")))
            fingerprint = fingerprint_policy(snapshot)
        except StoreError as error:
            if error.code == "not_found":
                raise
            raise StoreError("invalid_review_policy") from None
        except (TypeError, KeyError, ValueError, UnicodeError, RecursionError, OverflowError):
            raise StoreError("invalid_review_policy") from None
        with self._store._connect() as db:
            row = db.execute(
                """
                INSERT INTO redrag.web_review_policies(project_id,target_id,policy_id,revision,fingerprint,snapshot)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT (project_id,target_id,policy_id,revision) DO NOTHING RETURNING fingerprint
                """,
                (*key, fingerprint, Jsonb(snapshot)),
            ).fetchone()
            if row is None:
                previous = db.execute(
                    "SELECT fingerprint FROM redrag.web_review_policies WHERE (project_id,target_id,policy_id,revision)=(%s,%s,%s,%s)",
                    key,
                ).fetchone()
                if previous["fingerprint"] != fingerprint:
                    raise StoreError("policy_revision_conflict")

    def policies(self, project_id: str) -> list[dict]:
        with self._store._connect() as db:
            return db.execute(
                """
                SELECT target_id,policy_id,revision,fingerprint,
                       jsonb_array_length(snapshot->'identities') AS identities,
                       jsonb_array_length(snapshot->'catalog'->'documents') AS documents
                FROM redrag.web_review_policies WHERE project_id=%s ORDER BY target_id,policy_id,revision
                """,
                (project_id,),
            ).fetchall()
