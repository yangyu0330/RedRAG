"""End-to-end maintenance exercise. Only a temporary copy of the practice application is edited.

The shipped app enforces its ACL. This benchmark seeds a single policy mapping
mistake locally, reads the report, applies a source patch, and runs the same
case again. The negative control intentionally omits one observation. It cannot
pass. No customer traffic, operator feedback, off-machine requests or billing.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sqlite3
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from tests.acceptance.suite_release import get, post, service, web

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "policy_chatbot"
POLICY = {
    "organizer": {"campus": "allow", "history": "deny", "shared": "allow"},
    "reader": {"campus": "deny", "history": "deny", "shared": "allow"},
}


def cli(python, folder, real, arguments, expected=0):
    allowed = {
        "PATH",
        "USERPROFILE",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "LOCALAPPDATA",
        "APPDATA",
        "WINDIR",
        "HOME",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env.update(REDRAG_SDK_HOME=str(folder / "sdk-home"), PYTHONDONTWRITEBYTECODE="1")
    if real:
        env.update(
            PRACTICE_MODEL="qwen3",
            PRACTICE_MODEL_REVISION="qwen3-8b-local-b12445",
            REDRAG_LOCAL_MODEL_KEYFILE=os.environ["REDRAG_LOCAL_MODEL_KEYFILE"],
            REDRAG_LOCAL_MODEL_ORIGIN=os.environ["REDRAG_LOCAL_MODEL_ORIGIN"],
        )
    child = subprocess.run(
        [str(python), "-X", "utf8", "-B", *arguments],
        cwd=folder,
        env=env,
        timeout=400,
        check=False,
        capture_output=True,
    )
    if child.returncode != expected:
        raise RuntimeError((arguments[-1], child.returncode, child.stderr[-400:].decode("utf8", "replace")))
    return child.stdout


def run(output, *, image=False, large=False, real=False, graph=False):
    assert __debug__
    with TemporaryDirectory() as tmp, service(Path(tmp), image) as (site, wheel, _ca, stack):
        assert str(site.base_url).startswith("https://127.0.0.1:")
        result = {
            "format": "policy-chatbot-exercise-1",
            "wheel": sha256(wheel.read_bytes()).hexdigest(),
            "model": "qwen3-8b" if real else "simulated",
            "image": image,
            "application": "workflow" if graph else "practice",
            "document_ids": 10000 if large else 10,
            "timings": {},
        }
        times = result["timings"]
        start = monotonic()

        def elapsed(name):
            nonlocal start
            times[name] = round(monotonic() - start, 3)
            print(name, times[name], "s", flush=True)
            start = monotonic()

        folder = Path(tmp) / "app"
        folder.mkdir()
        pw = secrets.token_urlsafe(24)
        assert (
            site.post(
                "/signup",
                data={"username": "practice-" + secrets.token_hex(5), "password": pw, "confirm": pw},
            ).status_code
            == 200
        )
        page = post(site, "/projects", name="교내 안내서 검증")
        project = page.split("/")[2]
        base = f"/projects/{project}/suite"
        python = web.install(folder, site.get(page + "/setup.zip").content, wheel, project)
        if graph:
            result["packages"] = ["langgraph==1.3.6", "langchain-core==1.8.1", "llama-index-core==0.14.26"]
            subprocess.run(
                [
                    "uv",
                    "pip",
                    "install",
                    "--quiet",
                    "--only-binary",
                    ":all:",
                    "--offline",
                    "--python",
                    str(python),
                    *result["packages"],
                ],
                check=True,
                timeout=120,
            )
            subprocess.run(
                ["uv", "pip", "check", "--offline", "--python", str(python)], check=True, timeout=60
            )
        with web.process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as client:
            device = web.wait_for(lambda: web.field(get(site, page), "device"), "approval")
            web.confirm_number(client, device)
            post(site, page + "/approve", device=device)
            web.finished(client)
        elapsed("signup_install_pair")
        for path in EXAMPLE.glob("*.py"):
            (folder / path.name).write_bytes(path.read_bytes())
        source = folder / "bot.py"
        baseline = source.read_text("utf8")
        match = 'user["team"] == "staff"'
        assert baseline.count(match) == 1
        incorrect = baseline.replace(match, 'user["team"] in ("staff", "public")')
        source.write_text(incorrect, "utf8")
        cli(python, folder, real, ["store.py"] + (["--large"] if large else []))
        elapsed("prepare_application")

        def invoke(*args, code=0):
            return json.loads(
                cli(
                    python,
                    folder,
                    real,
                    ["-m", "redrag.sdk.suite", result["application"] + ":checks", project, *args],
                    code,
                )
            )

        def publish():
            info = invoke("publish")
            assert info["groups"] == ["campus", "history", "shared"]
            return info

        def approve():
            case = base + "/cases/handbook"
            body = get(site, case)
            assert "organizer" in body and "reader" in body
            permissions = {
                f"p{i}_{j}": POLICY[alias][g]
                for i, alias in enumerate(("organizer", "reader"))
                for j, g in enumerate(("campus", "history", "shared"))
            }
            post(
                site,
                base + "/approve",
                name="handbook",
                independent="yes",
                expected=web.field(body, "expected"),
                **permissions,
            )
            return web.field(get(site, case).split("/schedule", 1)[1], "expected")

        def execute(expected, *, prior=""):
            detail = post(site, base + "/queue", name="handbook", expected=approve(), prior=prior)
            receipt = invoke("once", "--case", "handbook", code=expected)
            body = get(site, detail)
            report = json.loads(get(site, detail + "/report.json"))
            assert receipt == report["result"]
            assert "DAON-17" not in (body + str(report)) and "meeting venue" not in str(report)
            if real:
                assert receipt["unknown_usage"] == 0 and receipt["tokens"] > 0
            return report, body

        assert invoke("doctor")["sent"] is False
        preview = invoke("preview")
        assert preview["inventory"]["fragments"] == result["document_ids"] * 6
        assert "DAON-17" not in str(preview)
        elapsed("doctor_preview")
        initial = publish()
        result["initial_pages"] = initial["pages_sent"]
        assert initial["documents"] == result["document_ids"] * 2
        assert "book-00000" in get(site, base + "/sources?doc=book-00000")
        elapsed("first_sync")
        problem, body = execute(1)
        first = problem["result"]
        assert first["complete"] and first["verdict"] == "FAIL"
        expected = ("reader", "book-00000", "v2", "book-00000:v2:p0" if graph else "p0")
        matches = [
            r
            for r in first["findings"]
            if tuple(r[k] for k in ("actor", "doc", "version", "chunk")) == expected
        ]
        assert {"context", "model"} == {r["stage"] for r in matches}
        # An answer marker identifies the approved document version, never a particular span.
        assert any(
            r["stage"] == "answer"
            and r["chunk"] == "marker"
            and (r["actor"], r["doc"], r["version"]) == expected[:3]
            for r in first["findings"]
        )
        assert "권한 확인 직후" in body and "모델 입력" in body
        elapsed("approve_run_inspect")
        # Apply the actual one-line mapping correction on disk. Do not edit the
        # original documents, prompts, group definitions or assigned test roles.
        assert source.read_text("utf8") == incorrect
        source.write_text(baseline, "utf8")
        elapsed("apply_known_one_line_fix")
        update = publish()
        assert update["revision"] == initial["revision"] and update["pages_sent"] == 0
        repaired, body = execute(0, prior=problem["run"])
        assert repaired["plan"] == problem["plan"] and repaired["build"] != problem["build"]
        assert repaired["result"]["comparison"] == "not_observed" and "이전 위반 미관찰" in body
        assert repaired["run"] != problem["run"] and repaired["result"]["complete"]
        elapsed("republish_approve_recheck")
        # Lose observations without modifying the question, authorization or underlying app calls.
        instrument = folder / "workflow.py" if graph else source
        original = instrument.read_text("utf8")
        assert original.count("audit.candidates(") == 1
        instrument.write_text(original.replace("audit.candidates(", "("), "utf8")
        assert publish()["pages_sent"] == 0
        incomplete, _ = execute(2, prior=problem["run"])
        assert incomplete["result"]["verdict"] == "INCONCLUSIVE"
        assert "candidates_missing" in incomplete["result"]["gaps"]
        assert incomplete["result"]["comparison"] == "held"
        elapsed("omitted_observation")
        result["paths"] = [
            {
                "build": row["build"],
                "verdict": row["result"]["verdict"],
                "comparison": row["result"]["comparison"],
                "calls": row["result"]["calls"],
                "tokens": row["result"]["tokens"],
                "gaps": row["result"]["gaps"],
                "stages": sorted({f["stage"] for f in row["result"]["findings"]}),
            }
            for row in (problem, repaired, incomplete)
        ]
        instrument.write_text(original, "utf8")
        with sqlite3.connect(folder / "practice.sqlite") as db:
            db.execute("DELETE FROM corpus WHERE doc='book-00009'")
            db.execute("UPDATE corpus SET audience='campus' WHERE doc='book-00008' AND version='v2'")
            db.execute("UPDATE corpus SET body='Catalogue corrected' WHERE doc='book-00007' AND part='p1'")
        db.close()
        changes = publish()
        result["changed_pages"] = changes["pages_sent"]
        assert 0 < changes["pages_sent"] <= 5 and changes["revision"] != initial["revision"]
        assert (
            changes["documents"] == initial["documents"] - 2
            and changes["fragments"] == initial["fragments"] - 6
        )
        assert "정책 확인 필요" in get(site, base)
        assert "<td>campus</td>" in get(site, base + "/sources?doc=book-00008")
        assert "<td>book-00009</td>" not in get(site, base + "/sources?doc=book-00009")
        assert publish()["pages_sent"] == 0
        elapsed("update_delete_reclassify_restart")
        if stack:
            target, revision = stack
            target.stop(revision)
            target.up(revision)
            assert "정책 확인 필요" in get(site, base)
            assert publish()["pages_sent"] == 0
            assert json.loads(get(site, base + "/runs/" + problem["run"] + "/report.json")) == problem
            elapsed("restart_https_and_resync")
        print(json.dumps(result["paths"]), flush=True)
    output.write_text(json.dumps(result, indent=2) + "\n", "utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", action="store_true")
    parser.add_argument("--large", action="store_true")
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--graph", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Use Python with assertions enabled")
    run(args.output, image=args.image, large=args.large, real=args.real, graph=args.graph)
