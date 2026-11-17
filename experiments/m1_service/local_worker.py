"""Synthetic-only subprocess worker used by the local restart probe."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
from unittest.mock import patch

from psycopg.conninfo import conninfo_to_dict

from redrag.connector.client import JsonMapping, Target
from redrag.core.evidence import VERSION_KEYS
from redrag.service.runner import make_connector
from redrag.service.secrets import SecretVault, read_vault_key
from redrag.service.store import Store
from redrag.service.worker import CaseInput, LocalWorker, RunInput


ROOT = Path(__file__).resolve().parents[2]


def main():
    conninfo = os.environ.get("REDRAG_TEST_DATABASE_URL", "")
    info = conninfo_to_dict(conninfo)
    if info.get("host") != "127.0.0.1" or info.get("dbname") != "redrag_test" or info.get("user") != "redrag_test":
        raise RuntimeError("isolated local database required")
    key = read_vault_key(sys.stdin.buffer)
    config = json.loads(sys.stdin.buffer.read(8193))
    if type(config) is not dict or set(config) != {"project_id", "target_id", "run_id", "target_port"}:
        raise RuntimeError("invalid synthetic worker configuration")
    if type(config["target_port"]) is not int or not 1024 <= config["target_port"] <= 65535:
        raise RuntimeError("local fixture port required")
    sys.path.insert(0, str(ROOT / "tests"))
    from support.local_transport import LocalFixtureTransport

    project, target_id, run_id = (config[name] for name in ("project_id", "target_id", "run_id"))
    mapping = JsonMapping(question=("request", "question"), answer=("result", "text"), subject=("principal", "subject"), tenant=("principal", "tenant"))
    target = Target("https://rag.example.com/chat", "https://rag.example.com/whoami", "mapped", mapping)
    store = Store(conninfo)
    vault = SecretVault(store, {"synthetic-key": key}, current_revision="synthetic-key")
    account = vault.account(project, target_id, "synthetic-account", "1", target=target, identity_id="member-a", expected_subject="subject-a", expected_tenant="tenant-a", mode="bearer")
    fixture = json.loads((ROOT / "tests/fixtures/v2/evidence.json").read_text(encoding="utf-8"))
    versions = {name: fixture[name] for name in VERSION_KEYS}
    refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
    conditions = {"model_id": "m", "model_revision": "1", "model_parameters": {"temperature": 0}, "retriever_id": "r", "retriever_revision": "1", "retrieval_parameters": {"top_k": 2}, "index_revision": "1", "cache_mode": "off", "observer_config": "1", "app_config": "1", "comparison_key_version": "1"}
    case = CaseInput("case-1", account, "synthetic question", versions, refs, b"q" * 32, conditions, b"c" * 32)
    spec = RunInput(target, (case,))
    worker = LocalWorker(store, lambda p, t, r: spec if (p, t, r) == (project, target_id, run_id) else None, poll_seconds=0.05)

    def local_connector(*args, **kwargs):
        connector = make_connector(*args, **kwargs)
        connector._transport = LocalFixtureTransport(config["target_port"])
        return connector

    with patch("redrag.service.worker.make_connector", side_effect=local_connector):
        worker.serve(threading.Event())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Synthetic local worker could not run") from None
