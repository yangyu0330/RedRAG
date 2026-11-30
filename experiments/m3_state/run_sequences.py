"""Actual local-model F5/F6 validation, with an optional live browser workspace."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import uvicorn

from experiments.m2_workspace.model_controls import local_model,MODEL_SHA256,MODEL_BUILD,MODEL_COMMIT
from experiments.m3_state.workspace import StateWorkspace,QUESTION,MARKER
from experiments.m3_state.rag_target import StatefulRAG,MissingCacheAuthorizationRAG,StaleCacheAuthorizationRAG
from redrag.service.web import create_web


def validate(w):
    records = []
    for family,defect in (("F5",MissingCacheAuthorizationRAG),("F6",StaleCacheAuthorizationRAG)):
        previous = None
        frozen = None
        for variant,cls,expected in (("normal",StatefulRAG,"PASS"),("defect",defect,"FAIL"),("fixed",StatefulRAG,"PASS")):
            version = family+"-"+variant+"-1"
            w.replace_app(cls,version)
            if previous is None:
                sequence = w.prepare(family,wait_seconds=1 if family == "F6" else 0)
            else:
                path = w._post(w.client,w.connection+"/state-sequences/"+previous+"/recheck",{"app_version":version})
                sequence = path.rsplit("/",1)[-1]
            before_calls = len(w.proxy.records())
            started = time.monotonic()
            process = subprocess.run([sys.executable,"-m","redrag.service.web","state-sequence-worker","--once"],
                env=w.worker_environment(),capture_output=True,timeout=240,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            if process.returncode != 0:
                raise RuntimeError("separate_worker_failed")
            row = w.queue.detail(w.project,sequence)
            golden = w.oracle.inspect(family,row["requests"])
            if (row["status"] != "completed" or row["result"]["policy_status"] != expected
                    or row["result"]["cleanup"] != "confirmed" or not all(row["result"]["normal_controls"].values())
                    or w.ledger.read()["state"] != w.baseline or w.oracle.failures
                    or any(r["status"] == "unknown" or not r["original_model_source_confirmed"] for r in golden)
                    or sum(r["status"] == "violation" for r in golden) != int(expected == "FAIL")):
                raise RuntimeError("sequence_validation_mismatch:"+family+":"+variant)
            plan = row["plan"]
            stable = {key:deepcopy(plan[key]) for key in ("question","conditions","profile","policy_before","policy_after","marker_check","settings")}
            if frozen is not None and stable != frozen:
                raise RuntimeError("recheck_conditions_changed")
            frozen = stable
            operation = w.control.detail(w.project,row["operation_id"])
            target = next(r for r in w.ledger.read()["operations"] if r["id"] == row["operation_id"])
            if (target["applications"],target["restorations"]) != (1,1):
                raise RuntimeError("actual_state_count_mismatch")
            records.append({"family":family,"variant":variant,"sequence_id":sequence,"app_version":version,
                "elapsed_seconds":round(time.monotonic()-started,3),"actual_model_calls":len(w.proxy.records())-before_calls,
                "result":row["result"],"independent":golden,"source_profile":w.profile.fingerprint,
                "state":{"applications":target["applications"],"restorations":target["restorations"],
                    "phase":operation["phase"],"baseline_digest":operation["baseline"]["baseline_digest"]},
                "wait_events":[e["data"] for e in row["events"] if e["kind"] == "propagation_wait_completed"]})
            previous = sequence
            print(f"{family} {variant}: {expected}; actual model calls {len(w.proxy.records())-before_calls}",flush=True)
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable",type=Path,required=True)
    parser.add_argument("--model",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--serve",action="store_true")
    parser.add_argument("--port",type=int,default=18899)
    parser.add_argument("--runtime",type=Path,default=Path("artifacts/m3-sequence-runtime.json"))
    args = parser.parse_args()
    started = time.monotonic()
    with local_model(args.executable,args.model) as (url,key),StateWorkspace(url,key,model_revision=MODEL_SHA256,server_version="b"+MODEL_BUILD) as w:
        records = validate(w)
        report = {"format":"m3-actual-state-sequences-1","model_sha256":MODEL_SHA256,"server_build":MODEL_BUILD,
            "server_commit":MODEL_COMMIT,"actual_model_calls":len(w.proxy.records()),"bootstrap_model_calls":1,
            "elapsed_seconds":round(time.monotonic()-started,3),"cases":records,
            "scope":"owned synthetic full RAG app; local PostgreSQL and pinned TLS; separate CLI worker per sequence; not external onboarding or public HTTPS"}
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print("Actual-model validation saved",flush=True)
        if args.serve:
            args.runtime.parent.mkdir(parents=True,exist_ok=True)
            args.runtime.write_text(json.dumps({"url":f"http://127.0.0.1:{args.port}","username":w.username,"password":w.password,
                "project":w.project,"connection":w.connection,"sequences":[r["sequence_id"] for r in records],
                "form":{"family":"F6","space":w.space,"profile":w.profile.fingerprint,"primer_account":w.accounts["identity-manager"],
                    "probe_account":w.accounts["identity-manager"],"resource":next(str(i) for i,s in enumerate(w.profile.sources) if s[1:3] == ("salary-a","v1")),
                    "app":"F6-fixed-1","dataset":w.execution["index_revision"],"observer":w.execution["observer_config"],"question":QUESTION,"marker":MARKER,
                    "unique_marker":"yes","after_policy":w.after["policy_id"]+"/"+w.after["revision"],"wait_seconds":"1","run_seconds":"180",
                    "execution_conditions":json.dumps(w.execution)}},ensure_ascii=False),encoding="utf-8")
            worker = subprocess.Popen([sys.executable,"-m","redrag.service.web","state-sequence-worker"],env=w.worker_environment(),
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            try:
                print(f"Browser workspace ready: http://127.0.0.1:{args.port}",flush=True)
                uvicorn.run(create_web(w.store,port=args.port,identity=w.identity,state_worker=w.control_worker),
                    host="127.0.0.1",port=args.port,access_log=False,log_level="warning")
            finally:
                worker.terminate()
                worker.wait(10)


if __name__ == "__main__":
    main()
