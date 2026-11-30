"""Read independent target and service journals after the real browser flow."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3

from redrag.service.state_control import StateControl
from redrag.service.store import Store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    runtime = json.loads(args.runtime.read_text(encoding="utf-8"))
    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    row = StateControl(store).detail(runtime["project"],runtime["operation"])
    with store._connect() as connection:
        postgres = connection.execute("SELECT current_setting('server_version') AS version").fetchone()["version"]
    db = sqlite3.connect(runtime["target_db"])
    try:
        state,fence = db.execute("SELECT value,fence FROM state").fetchone()
        status,applied,restored = db.execute("SELECT status,applications,restorations FROM operations WHERE id=?",(runtime["operation"],)).fetchone()
    finally:
        db.close()
    checks = {
        "service_restored":row["phase"] == "restored", "target_restored":status == "restored",
        "target_acl_baseline":json.loads(state)["acl"] == [["member-a","private:salary","v1"]],
        "single_apply_restore":(applied,restored) == (1,1),"fenced":fence == 2,
        "history_preserved":[c["action"] for c in row["calls"]] == ["inspect","apply","status","restore"],
    }
    if not all(checks.values()):
        raise RuntimeError("browser_state_audit_failed")
    root = Path(__file__).resolve().parents[2]
    sources = ["src/redrag/service/state_control.py","src/redrag/service/web.py","src/redrag/service/web_state_views.py",
               "experiments/m3_state/target.py","experiments/m3_state/crash_worker.py","tests/test_state_control.py"]
    report = {"format":"m3-browser-state-audit-1","python":platform.python_version(),"postgresql":postgres,
              "browser":"Codex in-app browser via cua_repl", "target":"owned synthetic TLS app",
              "observed_ui":["login","project link","operation list","applied and locked detail","restore button","restored detail and 4 calls","logout"],
              "project_id":runtime["project"],"operation_id":runtime["operation"],"checks":checks,
              "work_calls":row["work_used"],"recovery_calls":row["recovery_used"],"model_calls":0,
              "created_at":row["created_at"].isoformat(),"restored_at":row["restored_at"].isoformat(),
              "audit_source_sha256":{path:hashlib.sha256((root/path).read_bytes()).hexdigest() for path in sources},
              "source_note":"Hashes record audit-time source; subsequent docs/CI updates do not imply rerun browser mutations.",
              "limits":["same-author synthetic target","not external developer validation","no public HTTPS deployment"]}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("Independent target and service browser audit passed")


if __name__ == "__main__":
    main()
