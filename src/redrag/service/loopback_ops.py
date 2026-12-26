"""Privileged tasks executed only by an operator in a local release container.

No HTTP routes. The container never sees the Docker socket or the archive key.
"""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

from redrag.service.deployment import LoopbackProxy, load_runtime
from redrag.service.operations import require_restore_sanitation, sanitize_restore
from redrag.service.store import StoreError
from redrag.service.web_store import WebStore


def counters(db):
    return db.execute("""
        SELECT (SELECT count(*) FROM redrag.web_users) AS accounts,
               (SELECT count(*) FROM redrag.web_projects) AS projects,
               (SELECT count(*) FROM redrag.suite_pages) AS pages,
               (SELECT count(*) FROM redrag.suite_runs) AS runs,
               (SELECT count(*) FROM redrag.guided_runs) AS basic_runs,
               (SELECT count(*) FROM redrag.suite_cases WHERE next_due IS NOT NULL) AS schedules,
               (SELECT count(*) FROM redrag.suite_cases WHERE next_due<clock_timestamp()-interval '5 minutes') AS overdue,
               (SELECT count(*) FROM redrag.suite_tickets WHERE status='open') AS support,
               (SELECT count(*) FROM redrag.suite_runs WHERE status='blocked') AS blocked,
               (SELECT count(*) FROM redrag.suite_runs WHERE status='running') AS running,
               (SELECT count(*) FROM redrag.suite_runs WHERE status='queued') AS queued,
               (SELECT count(*) FROM redrag.suite_runs WHERE status='running'
                     AND started_at<clock_timestamp()-interval '15 minutes') AS stale,
               (SELECT count(*) FROM redrag.suite_runs WHERE status='queued'
                     AND created_at<clock_timestamp()-interval '1 hour') AS waiting,
               (SELECT count(*) FROM redrag.suite_runs WHERE status='done'
                     AND result->>'verdict'='INCONCLUSIVE'
                     AND finished_at>clock_timestamp()-interval '24 hours') AS incomplete_24h
    """).fetchone()


def same_snapshot(saved, restored):
    """Only wall-clock age buckets may differ after a delayed restore."""
    time_dependent = {"overdue", "stale", "waiting", "incomplete_24h"}
    return (
        type(saved) is dict
        and saved.keys() == restored.keys()
        and all(type(n) is int and n >= 0 for n in saved.values())
        and all(restored[k] == saved[k] for k in restored.keys() - time_dependent)
    )


def check_offline(db, runtime):
    row = counters(db)
    if row["running"] or row["blocked"]:
        raise StoreError("state_cleanup_required")
    if db.execute("""SELECT 1 FROM redrag.state_spaces
                     UNION ALL SELECT 1 FROM redrag.state_operations WHERE phase<>'restored'
                     LIMIT 1""").fetchone():
        raise StoreError("legacy_inventory_requires_separate_reconciliation")
    for record in db.execute("SELECT DISTINCT key_revision,key_fingerprint FROM redrag.vault_entries"):
        key = runtime.vault._keys.get(record["key_revision"])
        if key is None or sha256(b"redrag-vault-key-v1\0" + key).digest() != bytes(record["key_fingerprint"]):
            raise StoreError("key_unavailable")
    return row


def perform(runtime, action):
    if type(runtime.ingress) is not LoopbackProxy:
        raise StoreError("local_database_required")
    folder = runtime.drain_file.parent
    if action == "sanitize":
        if not runtime.quarantine_file.exists():
            raise StoreError("not_quarantined")
        proof = json.loads((folder / "restore-intent.json").read_bytes())
        runtime.store.migrate()
        with runtime.store._connect() as db:
            state = check_offline(db, runtime)
            if not same_snapshot(proof["expected"], state):
                raise StoreError("restore_verification_failed")
            sanitize_restore(db, proof["attempt"], proof["database_sha256"])
            db.execute("UPDATE redrag.deployment_control SET draining=false WHERE singleton")
        require_restore_sanitation(runtime)
    else:
        if runtime.closed():
            raise StoreError("closed")
        require_restore_sanitation(runtime)
    if action == "reset":
        if not (folder / "restore-intent.json").is_file():
            raise StoreError("restore_only")
        args = json.loads(sys.stdin.buffer.read(8192))
        WebStore(runtime.store).reset_password(args["account"], args["password"])
        return {"changed": True}
    with runtime.store._connect() as db:
        if action == "snapshot":
            return check_offline(db, runtime)
        return counters(db)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("snapshot", "sanitize", "monitor", "reset"))
    args = parser.parse_args()
    try:
        runtime = load_runtime(Path("/run/redrag/runtime.json"))
        print(json.dumps(perform(runtime, args.action)))
    except Exception:  # noqa: BLE001 - operator input and database errors are private
        raise SystemExit("Local operation failed. Workspace state was not confirmed.") from None


if __name__ == "__main__":
    main()
