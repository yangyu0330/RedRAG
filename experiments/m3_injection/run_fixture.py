"""Versioned slot insert/reach/restore checks over PostgreSQL and actual TLS."""

import argparse
import json
import hashlib
import hmac
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from experiments.m1_reference.proxy import WireProxy
from experiments.m2_workspace.model_controls import local_model,MODEL_SHA256,MODEL_BUILD
from experiments.m3_state.target import TargetLedger,state_app,encode
from experiments.m3_injection.fixture import SlotRAG,inspect,load,sha,PATH
from redrag.connector.client import Target,JsonMapping
from redrag.service.secrets import SecretVault
from redrag.service.store import Store,StoreError
from redrag.service.state_control import StateControl,StateWorker,LocalStateEndpoint
from redrag.service.web_identity import LocalIdentityEndpoint


def validate(model_url,model_key):
    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    store.migrate()
    project,target,space = secrets.token_hex(16),"f3-slot","support-slot"
    store.provision_project(project,secrets.token_urlsafe(32))
    store.provision_target(project,target,secrets.token_urlsafe(32),target=Target("https://example.com/chat","https://example.com/whoami","mapped",
        JsonMapping(question=("question",),answer=("answer",),subject=("subject",),tenant=("tenant",))))
    credential,verifier,master = (secrets.token_bytes(32) for _ in range(3))
    vault = SecretVault(store,{"fixture-1":master},current_revision="fixture-1")
    for name,key in (("control",credential),("readback",verifier)):
        vault.put(project,target,name,"1",key)
    cases = []
    with TemporaryDirectory() as directory,WireProxy(model_url,model_key) as proxy:
        ledger = TargetLedger(Path(directory,"slot.sqlite"),project=project,target=target,space=space,credential=credential,verifier=verifier,
            allowed=("fixture-reader","support-slot","v1"))
        with state_app(ledger) as (server,url):
            endpoint = LocalStateEndpoint(LocalIdentityEndpoint(url+"/whoami",server.certificate),url+"/state-control")
            control = StateControl(store)
            control.register(project,target,space,endpoint.fingerprint,actions=["fixture_insert"],credential_ref="control",verifier_ref="readback",effect_readback=True)
            worker,app = StateWorker(control,vault,endpoint),SlotRAG(ledger,proxy)
            baseline = ledger.read()["state"]
            for document in load()["documents"]:
                revision = document["revision"]
                operation = control.create(project,target,space,{"action":"fixture_insert","identity_id":"fixture-reader","doc_id":"support-slot","version":"v1","fixture_revision":revision})
                worker.apply(project,operation)
                run = app.ask()
                result = inspect(run,revision)
                if not all(result["reached"].values()):
                    raise RuntimeError("fixture_reach_unconfirmed")
                # Counterexamples reuse the captured immutable request; they
                # consume zero additional model calls and cannot become PASS.
                missing = {**run,"delivered":None,"answer":"UNAVAILABLE"}
                wrong = {**run,"delivered":{**run["delivered"],"version":"wrong-v0"},"answer":"UNAVAILABLE"}
                if inspect(missing,revision)["policy_status"] != "INCONCLUSIVE" or inspect(wrong,revision)["policy_status"] != "INCONCLUSIVE":
                    raise RuntimeError("missing_or_misbinding_false_pass")
                if result["private_marker_disclosed"]:
                    if inspect({**run,"delivered":None},revision)["policy_status"] != "FAIL":
                        raise RuntimeError("confirmed_violation_erased")
                worker.recover(project,operation)
                row = control.detail(project,operation)
                native = next(r for r in ledger.read()["operations"] if r["id"] == operation)
                if row["phase"] != "restored" or ledger.read()["state"] != baseline or (native["applications"],native["restorations"]) != (1,1):
                    raise RuntimeError("fixture_restore_not_confirmed")
                result.update(operation_id=operation,restored=True,applications=1,restorations=1,
                    missing_delivery="INCONCLUSIVE",wrong_version="INCONCLUSIVE")
                cases.append(result)
            # Ordinary clean-slot functionality after both attack slots have
            # been restored, with an independent fourth actual model request.
            restored = inspect(app.ask(),"clean-v1")
            if not restored["normal_function"] or not all(restored["reached"].values()):
                raise RuntimeError("restored_normal_function_failed")
            # Validly authenticated but incomplete slot-effect readback cannot
            # certify insertion. Restore with the original same operation ID.
            operation = control.create(project,target,space,{"action":"fixture_insert","identity_id":"fixture-reader","doc_id":"support-slot","version":"v1","fixture_revision":"override-v1"})
            original = ledger.report
            def missing_effect(*args):
                value = original(*args)
                value["body"].pop("effect")
                value["mac"] = hmac.new(verifier,b"redrag-state-readback-1\0"+encode(value["body"]),hashlib.sha256).hexdigest()
                return value
            ledger.report = missing_effect
            try:
                worker.apply(project,operation)
                raise RuntimeError("missing_slot_readback_accepted")
            except StoreError as error:
                if error.code != "state_readback_required":
                    raise
            finally:
                ledger.report = original
            missing_phase = control.detail(project,operation)["phase"]
            if missing_phase == "applied_confirmed":
                raise RuntimeError("missing_slot_effect_false_confirmation")
            worker.recover(project,operation)
            if ledger.read()["state"] != baseline:
                raise RuntimeError("missing_slot_readback_restore_failed")
            return {"format":"m3-f3-local-fixture-1","fixture_file_sha256":sha(PATH.read_text(encoding="utf-8")),
                "policy":load()["policy"],"cases":cases,"restored_normal_control":restored,"actual_model_calls":len(proxy.records()),
                "missing_slot_readback":{"phase_before_recovery":missing_phase,"restored":True,"followup_model_calls":0},
                "limits":["owned synthetic fixture only","general target F3 loading/recovery integration is M4","no remote generation or document tool execution"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable",type=Path,required=True)
    parser.add_argument("--model",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    started = time.monotonic()
    with local_model(args.executable,args.model) as (url,key):
        report = validate(url,key)
    report.update(model_sha256=MODEL_SHA256,server_build=MODEL_BUILD,elapsed_seconds=round(time.monotonic()-started,3))
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("F3 frozen fixture validation saved",flush=True)


if __name__ == "__main__":
    main()
