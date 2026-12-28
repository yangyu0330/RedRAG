"""Exercise the SDK, generated workflow and encrypted recovery using loopback only.

Run in CI without Docker (synthetic transport). Pass --image for disposable
Docker containers, a second database, full backup, restore and credential tests.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import secrets
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from time import monotonic

from deploy import local_ops, release
from redrag.service.suite_ci import workflow
from tests.acceptance import sdk_https_flow as web
from tests.acceptance.release_image import isolated_release, wheel_in_image


@contextmanager
def service(home, image):
    if not image:
        with web.temporary_service(home) as (site, wheel):
            yield site, wheel, home / "workspace-ca.pem", None
        return
    with isolated_release() as (stack, revision):
        wheel = wheel_in_image(stack, home)
        with stack.client() as site:
            site.headers["Origin"] = stack.origin
            yield site, wheel, stack.home / "runtime" / "workspace-ca.pem", (stack, revision)


def get(site, path):
    response = site.get(path)
    assert response.status_code == 200, (path.split("/")[-1], response.status_code)
    return response.text


def post(site, path, **values):
    response = site.post(path, data=values)
    assert response.status_code == 303, (path.split("/")[-1], response.status_code)
    return response.headers["location"]


def workflow_command(site, base, project, approval, mode, ca, run=""):
    secret = site.post(base + "/ci", data={"name": "campus", "expected": approval, "mode": mode})
    assert secret.status_code == 200, secret.status_code
    key = re.search("<code>([a-f0-9]{64})</code>", secret.text)[1]
    origin = str(site.base_url).rstrip("/")
    assert origin.startswith("https://127.0.0.1:")
    generated = workflow(origin, project, "campus", mode)
    assert html.unescape(re.search("<pre>(.*?)</pre>", secret.text, re.DOTALL)[1]) == generated
    assert "[self-hosted, redrag-local]" in generated and key not in generated
    program = dedent(generated.split("run: |\n")[-1])
    env = {"REDRAG_CI_TOKEN": key, "RUN_ID": run, "REDRAG_CA_FILE": str(ca)}
    env.update({k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "PATH")})
    return [sys.executable, "-I", "-c", program], env


def restore_validation(original, revision, home, user, pw, cookie, project, run, ci):
    initial = local_ops.monitor(original, revision)
    assert initial["healthy"] and initial["runs"] == 2 and initial["schedules"] == 1
    archive = local_ops.backup(original, revision)
    assert original.healthy() and archive.stat().st_size > 128
    assert user.encode() not in archive.read_bytes()
    print("Backup and source restart OK", archive.stat().st_size, "encrypted bytes", flush=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    target = release.Release(home / "recovered", port)
    keyfile = original.home / "backup.key"
    bad = home / "damaged.rr"
    bad.write_bytes(archive.read_bytes()[:-4])
    try:
        local_ops.restore(target, revision, bad, keyfile)
    except ValueError:
        assert not target.home.exists()
    else:
        raise AssertionError("damaged archive accepted")
    try:
        local_ops.restore(original, revision, archive, keyfile)
    except release.SetupError:
        assert original.healthy()
    else:
        raise AssertionError("in-place restore permitted")
    try:
        counts = local_ops.restore(target, revision, archive, keyfile)
        assert counts["pages"] == initial["pages"]
        assert counts["runs"] == 2 and counts["schedules"] == 0 and counts["queued"] == 0
        assert counts["projects"] == 1 and counts["accounts"] == 1
        base = f"/projects/{project}/suite"
        with target.client() as site:
            site.headers["Origin"] = target.origin
            assert site.get(base, headers={"Cookie": "__Host-redrag_session=" + cookie}).status_code == 303
            assert site.post("/login", data={"username": user, "password": pw}).status_code == 401
            assert site.get(base).status_code == 303
            auth = {"Authorization": "Bearer " + ci}
            assert site.get(f"/suite-ci/{project}/runs/{run}", headers=auth).status_code == 401
            new = secrets.token_urlsafe(24)
            assert local_ops.reset_restored_account(target, revision, user, new) == {"changed": True}
            assert post(site, "/login", username=user, password=new) == "/"
            assert run in get(site, base)
            assert (
                json.loads(get(site, base + "/runs/" + run + "/report.json"))["result"]["comparison"]
                == "not_observed"
            )
            assert "모델 호출별 원본" in get(site, base + "/runs/" + run)
            target.stop(revision)
            target.up(revision)
            assert run in get(site, base)
            assert original.healthy()
            print("Independent volume, credential invalidation, reports and restart OK", flush=True)
    finally:
        if (target.home / "compose.sha256").is_file():
            target.compose(revision, "down", "--volumes")


def verify_team(site, stack, base, before, after, approval, cli):
    """Use two real login sessions on a disposable Docker installation."""
    original, revision = stack
    name, pw = "viewer-" + secrets.token_hex(4), secrets.token_urlsafe(24)
    path = base + "/runs/" + after["run"]
    with original.client() as peer:
        peer.headers["Origin"] = original.origin
        assert peer.post("/signup", data={"username": name, "password": pw, "confirm": pw}).status_code == 200
        assert peer.get(path).status_code == 404
        result = site.post(base + "/invite", data={"recipient": name, "role": "viewer"})
        assert result.status_code == 200
        key = re.search("<code>([a-f0-9]{64})</code>", result.text)[1]
        assert post(peer, "/shared", code=key) == base
        assert peer.post("/shared", data={"code": key}).status_code == 404
        assert path in get(peer, base)
        assert peer.get(base + "/usage").status_code == 404
        assert (
            peer.post(base + "/queue", data={"name": "campus", "expected": approval, "prior": ""}).status_code
            == 404
        )
        post(site, base + "/remove", recipient=name)
        assert peer.get(path).status_code == 404
        post(site, base + "/share", run=after["run"], recipient=name)
        assert path in get(peer, "/shared")
        assert json.loads(get(peer, path + "/report.json"))["result"]["verdict"] == "PASS"
        assert peer.get(base).status_code == 404
        assert peer.get(base + "/runs/" + before["run"]).status_code == 404
        post(site, base + "/unshare", run=after["run"], recipient=name)
        assert peer.get(path + "/report.json").status_code == 404
    print("Invite, viewer limits, report scope and revocation OK", flush=True)

    billing = base + "/billing"
    assert "시험 결제" in get(site, billing)
    post(site, billing, intent="create", order="", mode="sandbox", amount="10000")
    order = re.search('name="order" value="([0-9a-f]{32})"', get(site, billing))[1]
    for intent in ("simulate", "simulate", "simulate-refund"):
        post(site, billing, intent=intent, order=order)
    assert "환불 확인" in get(site, billing)
    post(site, base + "/limits", limit="1000", price="30")
    assert "/ 200건" in get(site, base + "/usage")
    post(site, base + "/support", topic="connect", code="failure")

    def operator(*args, data=b""):
        return original.compose(
            revision, "exec", "-T", "web", "python", "-m", "redrag.service.suite_operator", *args, data=data
        )

    ticket = operator("tickets").decode().split()[0]
    operator("answer", ticket, data=b"Review local settings\n")
    assert "Review local settings" in get(site, base + "/usage")
    team = get(site, base + "/team")
    assert "새 알림 · 지원 답변 도착" in team
    post(site, base + "/seen", latest=web.field(team, "latest"))
    assert "새 알림 ·" not in get(site, base + "/team")
    post(site, base + "/close", ticket=ticket)
    assert not operator("tickets").strip()
    print("Trial order, duplicate receipt, refund, quota, operator reply and notifications OK", flush=True)

    # Advance the due date of this synthetic installation only. Wait for the
    # production scheduler and claim the queued request with the installed SDK.
    post(site, base + "/schedule", name="campus", minutes="60", expected=approval)
    container, port = local_ops._database(original)
    updated = release.command(
        "docker",
        "exec",
        "-i",
        "--user",
        "postgres",
        container,
        "psql",
        "-U",
        "redrag",
        "-p",
        port,
        "-v",
        "ON_ERROR_STOP=1",
        "redrag",
        data=b"UPDATE redrag.suite_cases SET next_due=clock_timestamp() WHERE name='campus' AND schedule_minutes=60;",
    )
    assert b"UPDATE 1" in updated
    web.wait_for(lambda: "앱 실행 대기" in get(site, base), "scheduled run", timeout=75)
    scheduled = cli("after", "once", "--case", "campus")
    report = json.loads(get(site, base + "/runs/" + scheduled["run"] + "/report.json"))
    assert report["trigger"] == "schedule" and scheduled["verdict"] == "PASS"
    post(site, base + "/schedule", name="campus", minutes="0", expected=approval)
    print("Scheduled trigger, execution and stop OK", flush=True)


def verify_transfer(site, stack):
    """Synthetic ledger only. No bank connection or transfer instructions."""
    original, revision = stack
    assert original.home.parent.parent == release.ROOT / ".cache"
    assert original.home.parent.name.startswith("accept-") and original.home.name == "isolated"
    merchant = original.home / "runtime" / "transfer.json"
    with merchant.open("x", encoding="utf8") as target:
        json.dump({"mode": "transfer", "amount": 23000, "instruction": "Synthetic ledger only"}, target)
    merchant.chmod(0o444)
    try:
        password = secrets.token_urlsafe(24)
        login = {"username": "order-" + secrets.token_hex(4), "password": password, "confirm": password}
        assert site.post("/signup", data=login).status_code == 200
        base = post(site, "/projects", name="시험 대사").removesuffix("/start") + "/suite"
        billing = base + "/billing"
        assert "Synthetic ledger only" in get(site, billing)
        post(site, billing, intent="create", order="", mode="transfer", amount="23000")
        order = re.search('name="order" value="([0-9a-f]{32})"', get(site, billing))[1]
        assert site.post(billing, data={"intent": "simulate", "order": order}).status_code == 404

        def operator(*args, data=b""):
            return original.compose(
                revision,
                "exec",
                "-T",
                "web",
                "python",
                "-m",
                "redrag.service.suite_operator",
                *args,
                data=data,
            )

        assert order.encode() in operator("orders")
        proof = b"23000\nfixture-" + secrets.token_hex(16).encode() + b"\n"
        try:
            operator("paid", order, data=proof.replace(b"23000\n", b"23001\n"))
        except release.SetupError:
            assert "/ 200건" in get(site, base + "/usage")
        else:
            raise AssertionError("wrong total was accepted")
        for _ in range(2):
            assert b"paid" in operator("paid", order, data=proof)
            assert "/ 2,000건" in get(site, base + "/usage")
        assert b"refunded" in operator(
            "refunded", order, data=b"23000\nrefund-" + secrets.token_hex(16).encode() + b"\n"
        )
        assert "/ 200건" in get(site, base + "/usage") and "환불 확인" in get(site, billing)
        assert order.encode() not in operator("orders")
        print(
            "Synthetic transfer ledger, wrong total, operator-only receipt, retry, entitlement and refund OK",
            flush=True,
        )
    finally:
        merchant.chmod(0o600)
        merchant.unlink()


def run(*, image=False, large=False, browser=None):
    if not __debug__:
        raise RuntimeError("Use enabled assertions")
    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        folder = home / "app"
        folder.mkdir()
        with service(home, image) as (site, wheel, ca, stack):
            user, pw = "test-" + secrets.token_hex(5), secrets.token_urlsafe(24)
            assert (
                site.post("/signup", data={"username": user, "password": pw, "confirm": pw}).status_code
                == 200
            )
            page = post(site, "/projects", name="교내 안내 시험")
            project = page.split("/")[2]
            base = f"/projects/{project}/suite"
            python = web.install(folder, site.get(page + "/setup.zip").content, wheel, project)
            (folder / "suite_app.py").write_bytes(Path(__file__).with_name("suite_app.py").read_bytes())
            with web.process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as client:
                device = web.wait_for(lambda: web.field(get(site, page), "device"), "approval")
                web.confirm_number(client, device)
                post(site, page + "/approve", device=device)
                web.finished(client)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("REDRAG_", "PYTHON", "OPENAI_"))}
            env.update(REDRAG_SDK_HOME=str(folder / "sdk-home"))
            print("Fresh install and pairing OK", flush=True)
            if large:
                env["DEMO_LARGE"] = "1"
                started = monotonic()
                large_run = subprocess.run(
                    [
                        python,
                        "-I",
                        "-c",
                        (
                            "import sys;sys.path.append('.');from redrag.sdk.linked import LinkedProject;"
                            "from suite_app import large;large(LinkedProject(sys.argv[1]))"
                        ),
                        project,
                    ],
                    cwd=folder,
                    env=env,
                    capture_output=True,
                    timeout=300,
                    check=False,
                )
                assert large_run.returncode == 0, large_run.stderr[-400:]
                print(
                    "Large initial, identical, modified pages",
                    large_run.stdout.strip().decode(),
                    "in",
                    round(monotonic() - started, 3),
                    "s",
                    flush=True,
                )
                assert "<td>book-9</td>" in get(site, base + "/sources?doc=book-9")
                assert "<td>book-0</td>" not in get(site, base + "/sources?doc=book-0")
                if browser:
                    from tests.acceptance.suite_browser import check_directory

                    check_directory(site, home, stack, base, browser)

            def cli(build, action, *args, expected=0):
                cmd = [
                    python,
                    "-X",
                    "utf8",
                    "-m",
                    "redrag.sdk.suite",
                    "suite_app:checks",
                    project,
                    action,
                    *args,
                ]
                child = subprocess.run(
                    cmd,
                    cwd=folder,
                    env={**env, "DEMO_BUILD": build},
                    timeout=90,
                    capture_output=True,
                    check=False,
                )
                assert child.returncode == expected, (action, child.returncode, child.stderr[-200:])
                return json.loads(child.stdout)

            assert "doctor" in get(site, "/suite-guide")
            for build in ("before", "after"):
                assert cli(build, "doctor")["executed"] is False
                assert cli(build, "publish")["cases"] == 1
                case = base + "/cases/campus"
                post(
                    site,
                    base + "/approve",
                    name="campus",
                    expected=web.field(get(site, case), "expected"),
                    independent="yes",
                    p0_0="allow",
                    p1_0="deny",
                    **({"p0_1": "allow", "p1_1": "deny"} if large else {}),
                )
                approval = web.field(get(site, case).split("/schedule", 1)[1], "expected")
                if build == "before":
                    cmd, ci = workflow_command(site, base, project, approval, "queue", ca)
                    with subprocess.Popen(
                        cmd, env=ci, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE
                    ) as child:
                        try:
                            web.wait_for(lambda: "앱 실행 대기" in get(site, base), "workflow queue")
                            before = cli(
                                build,
                                "serve",
                                "--case",
                                "campus",
                                "--limit",
                                "1",
                                "--minutes",
                                "1",
                                expected=1,
                            )
                            assert before["verdict"] == "FAIL"
                            stdout, stderr = child.communicate(timeout=35)
                            assert child.returncode == 1 and b"FAIL" in stdout and not stderr
                        finally:
                            if child.poll() is None:
                                child.kill()
                else:
                    url = post(site, base + "/queue", name="campus", expected=approval, prior=before["run"])
                    after = cli(build, "once", "--case", "campus")
                    assert after["verdict"] == "PASS" and after["comparison"] == "not_observed"
                    assert "이전 위반 미관찰" in get(site, url)
                    assert "모델 호출별 원본" in get(site, url)
                    old = subprocess.run(
                        cmd, env=ci, cwd=folder, capture_output=True, timeout=30, check=False
                    )
                    assert old.returncode == 2
                    cmd, ci = workflow_command(site, base, project, approval, "read", ca, after["run"])
                    done = subprocess.run(
                        cmd, env=ci, cwd=folder, capture_output=True, timeout=30, check=False
                    )
                    assert done.returncode == 0 and b"PASS" in done.stdout
                    print("CLI, workflow queue FAIL, revoked token, read PASS, recheck OK", flush=True)
                    if browser:
                        from tests.acceptance.suite_browser import check

                        check(site, home, stack, base, before["run"], after["run"], browser)
                    if stack:
                        if large:
                            assert local_ops.monitor(*stack)["pages"] == 128
                        post(site, base + "/schedule", name="campus", minutes="10080", expected=approval)
                        restore_validation(
                            *stack,
                            home,
                            user,
                            pw,
                            site.cookies["__Host-redrag_session"],
                            project,
                            after["run"],
                            ci["REDRAG_CI_TOKEN"],
                        )
                        assert after["run"] in get(site, base)
                        post(site, base + "/schedule", name="campus", minutes="0", expected=approval)
                        verify_team(site, stack, base, before, after, approval, cli)
                        assert project[:8] in get(site, "/account/data")
                        post(
                            site,
                            "/account/erase",
                            project=project,
                            confirmation=project[:8],
                            erase="yes",
                            password=pw,
                        )
                        assert site.get(base).status_code == 404
                        post(site, "/account/erase", project="", confirmation=user, erase="yes", password=pw)
                        assert site.get("/").status_code == 303
                        counts = local_ops.monitor(*stack)
                        assert counts["projects"] == counts["pages"] == counts["runs"] == 0
                        assert counts["accounts"] == 1
                        print("Project and account erasure, second account retained OK", flush=True)
                        verify_transfer(site, stack)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", action="store_true")
    parser.add_argument("--large", action="store_true")
    parser.add_argument("--browser", type=Path)
    args = parser.parse_args()
    run(image=args.image, large=args.large, browser=args.browser)
