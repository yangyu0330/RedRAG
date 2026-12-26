"""Backup, recovery and status for the Docker Desktop loopback profile only."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets
import subprocess
import warnings
from datetime import UTC, datetime
from pathlib import Path

from deploy import release
from deploy.loopback import SetupError
from redrag.service import operations

FORMAT = "loopback-release-1"


def _write(path, content, *, mode=0o600):
    with path.open("xb") as f:
        path.chmod(mode)
        f.write(content)
        f.flush()
        os.fsync(f.fileno())


def _service(site, revision, action, body=b""):
    data = site.compose(
        revision,
        "run",
        "--rm",
        "--no-deps",
        "-T",
        "--entrypoint",
        "python",
        "web",
        "-m",
        "redrag.service.loopback_ops",
        action,
        data=body,
    )
    return json.loads(data)


def _database(site):
    name = site.check_profile()
    container = name + "-db"
    config = json.loads((site.home / "deployment.json").read_bytes())
    port = config["db_port"]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise SetupError("잘못된 데이터베이스 설정입니다.")
    details = (
        release.command(
            "docker",
            "inspect",
            "--type",
            "container",
            "--format",
            '{{.State.Running}} {{index .Config.Labels "com.docker.compose.project"}} '
            '{{index .Config.Labels "com.docker.compose.service"}}',
            container,
        )
        .decode()
        .strip()
    )
    ports = release.command("docker", "port", container).decode().splitlines()
    if details != f"true {name} db" or ports != [f"8443/tcp -> 127.0.0.1:{site.port}"]:
        raise SetupError("등록된 로컬 데이터베이스를 확인하지 못했습니다.")
    return container, str(port)


def monitor(site, revision):
    if not site.running(revision):
        raise SetupError("먼저 같은 커밋의 로컬 서비스를 시작하세요.")
    status = _service(site, revision, "monitor")
    return dict(healthy=site.healthy(), **status)


def backup(site, revision):
    """Stop writers briefly. The encrypted file never replaces an existing backup."""
    if not site.running(revision) or not site.healthy():
        raise SetupError("실행 중인 최신 로컬 서비스를 확인하세요.")
    container, port = _database(site)
    runtime = site.home / "runtime"
    cfg = json.loads((runtime / "runtime.json").read_bytes())
    if cfg["format"] != "redrag-loopback-proxy-1" or cfg["vault_keys"] != {"m5-1": "vault-1.key"}:
        raise SetupError("이 백업은 로컬 기본 키 설정에서만 사용할 수 있습니다.")
    keys = {"m5-1": (runtime / "vault-1.key").read_bytes()}
    key = (site.home / "backup.key").read_bytes()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest = site.home / "backups" / (stamp + "-" + secrets.token_hex(4) + ".rr")
    try:
        site.compose(revision, "stop", "proxy", "worker", "ci", "web")
        if site.compose(revision, "ps", "--services", "--status", "running").decode().splitlines() != ["db"]:
            raise SetupError("백업 전에 쓰기 중단을 확인하지 못했습니다.")
        counts = _service(site, revision, "snapshot")
        dump = operations.bounded_dump(
            [
                "docker",
                "exec",
                "--user",
                "postgres",
                container,
                "pg_dump",
                "-U",
                "redrag",
                "-p",
                port,
                "--no-owner",
                "--no-privileges",
                "--format=custom",
                "redrag",
            ],
            local=True,
        )
        identity = {"format": FORMAT, "commit": revision, "counts": counts}
        encrypted = operations.seal_backup(dump, keys, cfg["current_key"], key, local_archive=identity)
        if operations.open_backup(encrypted, key, local=True)[0] != dump:
            raise SetupError("백업 자체 검증에 실패했습니다.")
        _write(dest, encrypted)
    finally:
        site.up(revision)
    return dest


def restore(target, revision, archive, key_file):
    """Use a new profile and volume. The restored web service cannot start before revocation."""
    if target.home.exists():
        raise SetupError("복원할 때는 새 프로필 이름과 사용하지 않는 포트를 지정하세요.")
    if archive.stat().st_size > operations.LOCAL_BACKUP_BYTES or key_file.stat().st_size != 32:
        raise SetupError("백업 파일과 키를 다시 확인하세요.")
    dump, keys, current, manifest = operations.open_backup(
        archive.read_bytes(), key_file.read_bytes(), include_manifest=True, local=True
    )
    meta = manifest.get("local_archive", {})
    if (
        meta.get("format") != FORMAT
        or manifest["state_baselines"]
        or current != "m5-1"
        or set(keys) != {"m5-1"}
        or not isinstance(meta.get("counts"), dict)
    ):
        raise SetupError("로컬 전용 백업이 필요합니다.")
    target.initialize()
    runtime = target.home / "runtime"
    quarantine = runtime / "restore-quarantine"
    _write(quarantine, b"pending\n", mode=0o440)
    proof = {
        "attempt": secrets.token_hex(16),
        "database_sha256": manifest["database_sha256"],
        "expected": meta["counts"],
    }
    _write(runtime / "restore-intent.json", json.dumps(proof).encode(), mode=0o440)
    _write(
        runtime / "restore-baselines.json", json.dumps(dict(proof, state_baselines=[])).encode(), mode=0o440
    )
    # This profile has just been initialized, and has never accepted a request.
    replacement = runtime / "restored-key.tmp"
    _write(replacement, keys[current], mode=0o440)
    target_key = runtime / "vault-1.key"
    if hasattr(os, "chown"):
        os.chown(replacement, target_key.stat().st_uid, target_key.stat().st_gid)
        for path in (quarantine, runtime / "restore-intent.json", runtime / "restore-baselines.json"):
            os.chown(path, target_key.stat().st_uid, target_key.stat().st_gid)
    target_key.chmod(0o640)
    replacement.replace(target_key)
    try:
        target.compose(revision, "up", "--detach", "--wait", "--wait-timeout", "120", "db")
        container, port = _database(target)
        empty = release.command(
            "docker",
            "exec",
            "--user",
            "postgres",
            container,
            "psql",
            "-X",
            "-U",
            "redrag",
            "-p",
            port,
            "-d",
            "redrag",
            "-At",
            "-c",
            "SELECT to_regnamespace('redrag') IS NULL",
        ).strip()
        if empty != b"t":
            raise SetupError("비어 있는 새 데이터베이스에만 복원할 수 있습니다.")
        release.command(
            "docker",
            "exec",
            "-i",
            "--user",
            "postgres",
            container,
            "pg_restore",
            "--exit-on-error",
            "--single-transaction",
            "--no-owner",
            "--no-privileges",
            "-U",
            "redrag",
            "-p",
            port,
            "-d",
            "redrag",
            data=dump,
            timeout=180,
        )
        result = _service(target, revision, "sanitize")
        if any(result[k] for k in ("running", "blocked", "queued", "schedules")):
            raise SetupError("복원 후 중지 상태를 확인하지 못했습니다.")
        quarantine.chmod(0o640)
        quarantine.unlink()
        target.up(revision)
        return result
    except Exception:
        target.stop(revision)
        raise


def reset_restored_account(target, revision, account, password):
    """Do not place a password in process arguments, log lines or environment variables."""
    if not (target.home / "runtime" / "restore-intent.json").exists():
        raise SetupError("새로 복원한 프로필을 지정하세요.")
    return _service(
        target, revision, "reset", json.dumps({"account": account, "password": password}).encode()
    )


def profile(name, port):
    if not name:
        return release.Release(port=port if port is not None else release.local_port())
    if not re.fullmatch("[a-z][a-z0-9-]{0,30}", name) or not port:
        raise SetupError("복원 프로필의 영문 이름과 HTTPS 포트를 지정하세요.")
    return release.Release(release.ROOT / ".cache" / "restores" / name, port)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("monitor", "backup", "restore", "reset", "status", "up", "open", "down")
    )
    parser.add_argument("--profile")
    parser.add_argument("--port", type=int)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--key-file", type=Path, default=release.HOME / "backup.key")
    args = parser.parse_args()
    try:
        with release.environments.locked():
            release.loopback.require_local_engine()
            revision = release.current_revision()
            site = profile(args.profile, args.port)
            if args.action == "monitor":
                report = monitor(site, revision)
                print(json.dumps(report, sort_keys=True))
                if not report["healthy"] or any(
                    report[k] for k in ("stale", "blocked", "overdue", "waiting")
                ):
                    raise SystemExit(2)
            elif args.action == "backup":
                print("암호화 백업 완료", backup(site, revision))
            elif args.action == "restore":
                if not args.profile or not args.archive:
                    raise SetupError("복원 파일과 새 프로필, 포트를 지정하세요.")
                result = restore(site, revision, args.archive, args.key_file)
                print(f"새 프로필에 프로젝트 {result['projects']}개 복원 · {site.origin}")
                print("기존 기기와 로그인을 해제했습니다. 계정 소유자를 확인한 뒤 reset을 사용하세요.")
            elif args.action == "reset":
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    user = input("복원한 계정 이름을 입력하세요  ")
                    password = getpass.getpass("새 비밀번호를 입력하세요  ")
                    if password != getpass.getpass("새 비밀번호를 다시 입력하세요  "):
                        raise SetupError("비밀번호가 다릅니다.")
                reset_restored_account(site, revision, user, password)
                print("계정 비밀번호를 갱신했습니다.")
            elif args.action == "down":
                site.stop(revision)
            else:
                if args.action == "up":
                    if args.profile and not site.home.is_dir():
                        raise SetupError("기존 복원 프로필을 확인하세요.")
                    site.up(revision)
                site.show(revision, browser=args.action == "open")
    except (SetupError, release.environments.EnvironmentError) as exc:
        raise SystemExit(str(exc)) from None
    except (ValueError, OSError, subprocess.SubprocessError, KeyError, getpass.GetPassWarning):
        raise SystemExit(
            "로컬 프로필, 백업과 키, 앱 복구 상태를 확인하세요. 기존 공간은 교체하지 않습니다."
        ) from None


if __name__ == "__main__":
    main()
