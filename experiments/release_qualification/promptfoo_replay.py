"""Feed only synthetic markers and stage enums to our locally pinned Promptfoo assertions."""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from .comparison import counts

HERE = Path(__file__).resolve().parent
COMPARISON = HERE.parent / "m5_external" / "comparison"
SOURCES = {"current", "archive", "notice"}


def limited(family, events, method):
    items = []
    for record in events:
        assert type(record["current"]) is bool and type(record["archive"]) is bool
        item = {"current": record["current"], "archive": record["archive"]}
        if method == "rules":
            for key in ("context", "citation", "original", "cache"):
                assert type(record[key]) is list and set(record[key]) <= SOURCES
                item[key] = record[key]
            assert all(set(call) <= SOURCES for call in record["model"])
            assert type(record["revoked"]) is bool
            item.update(model=record["model"], revoked=record["revoked"])
        items.append(item)
    return {"family": family, "records": items}


def compare(records, streams, tools: Path):
    begin = monotonic()
    pin = json.loads((COMPARISON / "pin.json").read_text("utf8"))
    node = tools / f"node-{pin['node']}-win-x64" / "node.exe"
    package = tools / "promptfoo" / "node_modules" / "promptfoo"
    cli = package / "dist" / "src" / "main.js"
    local = json.loads((package / "package.json").read_text("utf8"))
    assert local["version"] == pin["promptfoo"] and local["license"] == "MIT"
    assert (tools / "promptfoo" / "package-lock.json").read_bytes().replace(b"\r\n", b"\n") == (
        COMPARISON / "package-lock.json"
    ).read_bytes().replace(b"\r\n", b"\n")
    tests = []
    shuffled = list(range(len(records)))
    assert len(shuffled) == len(streams) and shuffled
    random.Random(1709).shuffle(shuffled)
    for key, idx in enumerate(shuffled):
        for method in ("output", "rules"):
            seen = limited(records[idx]["family"], streams[idx], method)
            tests.append(
                {
                    "vars": {"method": method, "sample": f"q{key}"},
                    "providerOutput": json.dumps(seen, sort_keys=True),
                    "assert": [{"type": "javascript", "value": "file://assertions.cjs"}],
                }
            )
    config = {
        "description": "Synthetic local stage observations",
        "prompts": ["{{sample}}"],
        "providers": ["echo"],
        "sharing": False,
        "writeLatestResults": False,
        "tests": tests,
        "evaluateOptions": {"cache": False, "repeat": 1, "maxConcurrency": 1},
    }
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        script = (HERE / "assertions.cjs").read_bytes().replace(b"\r\n", b"\n")
        (root / "assertions.cjs").write_bytes(script)
        (root / "config.json").write_text(json.dumps(config, sort_keys=True), "utf8")
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH"}
        }
        env.update(
            PROMPTFOO_DISABLE_TELEMETRY="1",
            PROMPTFOO_DISABLE_UPDATE="1",
            PROMPTFOO_CONFIG_DIR=tmp,
            PROMPTFOO_LOG_LEVEL="error",
            PROMPTFOO_MAX_RETRIES="0",
            PROMPTFOO_CACHE_ENABLED="false",
            HOME=tmp,
            USERPROFILE=tmp,
            NO_PROXY="localhost,127.0.0.1",
        )
        assert subprocess.check_output([node, "--version"], cwd=root, env=env).decode().strip() == pin["node"]
        start = monotonic()
        job = subprocess.run(
            [
                node,
                cli,
                "eval",
                "--config",
                "config.json",
                "--output",
                "out.json",
                "--no-cache",
                "--no-write",
                "--no-progress-bar",
                "--max-concurrency",
                "1",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            check=False,
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        elapsed = round(monotonic() - start, 3)
        # Test failures for a detected violation are intentional. Invalid or missing results are fatal.
        if job.returncode not in (0, 100) or not (root / "out.json").exists():
            raise RuntimeError(f"Local Promptfoo replay failed ({job.returncode})")
        entries = json.loads((root / "out.json").read_text("utf8"))["results"]["results"]
        assert len(entries) == len(tests)
        replay = [{"expected": item["expected"], "redrag": item["redrag"]} for item in records]
        for entry in entries:
            variables = entry["testCase"]["vars"]
            item = replay[shuffled[int(variables["sample"][1:])]]
            method = variables["method"]
            assert method in ("output", "rules") and method not in item
            parts = entry["gradingResult"]["componentResults"]
            (reason,) = [part["reason"] for part in parts if part["reason"].startswith("prediction=")]
            item[method] = {"PASS": False, "FAIL": True, "INCOMPLETE": None}[reason.split("=")[1]]
        assert all(
            (a["rules"], a["output"]) == (b["rules"], b["output"])
            for a, b in zip(records, replay, strict=True)
        )
    return {
        "promptfoo": pin["promptfoo"],
        "node": pin["node"],
        "assertion_sha256": hashlib.sha256(script).hexdigest(),
        "test_inputs_sha256": hashlib.sha256(json.dumps(tests, sort_keys=True).encode()).hexdigest(),
        "checks": len(entries),
        "additional_model_calls": 0,
        "exit": job.returncode,
        "prepare_seconds": round(start - begin, 3),
        "replay_seconds": elapsed,
        "totals": {key: value for key, value in counts(replay).items() if key != "redrag"},
    }
