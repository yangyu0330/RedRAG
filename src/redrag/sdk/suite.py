"""Application-owned, outbound checks with explicit local execution and recovery."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from hmac import compare_digest
from importlib import import_module
from pathlib import Path

from redrag.core.provenance import canonical, digest
from redrag.sdk import suite_cases
from redrag.sdk.ledger import LocalError, fingerprint, identifier
from redrag.sdk.linked import LinkedProject, _folder
from redrag.sdk.suite_capture import Capture, Model
from redrag.sdk.suite_contract import DOMAIN, MUTATING, proposal, restored, steps
from redrag.sdk.suite_inventory import Corpus, hex_id, require

load_cases = suite_cases.load_cases


@dataclass(frozen=True)
class Checkpoint:
    """Read from the actual app. active means the scoped test change is in effect.

    snapshot covers documents, index, permissions, cache, sessions and the isolation scope.
    operation is the application's last *confirmed* operation, not the requested operation.
    """

    snapshot: object = field(repr=False)
    active: bool = False
    operation: str | None = None
    cache_generation: object | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Control:
    """For an isolated app only. Both operations must be fenced and idempotent by operation ID."""

    enter: Callable[[str], None]
    restore: Callable[[str], None]


@dataclass(frozen=True, repr=False)
class Case:
    name: str
    family: str
    build: str
    accounts: tuple[str, ...]
    identify: Callable
    ask: Callable
    question: str
    normal: tuple[str, str]
    focus: tuple[str, str]
    normal_marker: str
    protected_marker: str
    model: Model
    settings: dict
    read_state: Callable[[], Checkpoint]
    fixture: tuple[str, str] | None = None
    control: Control | None = None
    max_calls: int = 1
    propagation_ms: int = 0

    def __post_init__(self):
        require(type(self.max_calls) is int and 1 <= self.max_calls <= 8)
        require(
            type(self.propagation_ms) is int
            and 0 <= self.propagation_ms <= 120000
            and (self.family == "F6" or not self.propagation_ms),
            "state_unconfirmed",
        )
        require((self.family in MUTATING) == (self.control is not None), "state_unconfirmed")
        require(
            self.question.strip()
            and self.settings
            and self.normal_marker not in self.question
            and self.protected_marker not in self.question,
            "invalid_marker",
        )


def _checkpoint(case, key):
    row = case.read_state()
    require(isinstance(row, Checkpoint) and type(row.active) is bool and row.snapshot, "state_unconfirmed")
    if row.operation is not None:
        hex_id(row.operation, 32)
    return {
        "snapshot": fingerprint(key, "initial", row.snapshot),
        "active": row.active,
        "operation": row.operation,
        "cache": fingerprint(key, "cache-contents", row.cache_generation)
        if row.cache_generation is not None
        else None,
    }


class Suite:
    """A local allowlist. No prompts, URLs, code, roles or credentials are accepted from the site."""

    def __init__(
        self, project: LinkedProject, sources, cases, *, folder=None, read_revision=None, resolve_source=None
    ):
        self.project = project
        self.device = project._device
        self.key = self.device.key("suite-v1")
        self.corpus = Corpus(self.device, sources, read_revision=read_revision, resolve_source=resolve_source)
        self.cases = {}
        for case in cases:
            require(identifier(case.name) not in self.cases, "duplicate_case")
            self.cases[case.name] = case
        require(0 < len(self.cases) <= 64)
        base = Path(folder) if folder else _folder()
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.journal = base / (hex_id(self.device.project_id, 32) + ".suite")

    def offer(self, case):
        self.corpus.markers([(case.normal_marker, case.normal), (case.protected_marker, case.focus)])
        return self._offer(case)

    def _offer(self, case):
        corpus, key = self.corpus, self.key
        cp = _checkpoint(case, key)
        require(not cp["active"], "restore_required")
        actors = [
            {"alias": alias, "principal": case.identify(alias).identity(key)} for alias in case.accounts
        ]
        markers = {
            "normal": fingerprint(key, "marker", case.normal_marker),
            "protected": fingerprint(key, "marker", case.protected_marker),
        }
        return proposal(
            {
                "format": "suite-v1",
                "name": case.name,
                "family": case.family,
                "build": case.build,
                "actors": actors,
                "revision": corpus.revision,
                "question": fingerprint(key, "question", case.question),
                "settings": self.offer_settings(case),
                "initial": cp["snapshot"],
                "control": list(case.normal),
                "focus": list(case.focus),
                "max_calls": case.max_calls,
                "propagation_ms": case.propagation_ms,
                "fixture": list(case.fixture) if case.fixture else None,
                "markers": markers,
            }
        )

    def _packet(self, purpose, body):
        return self.device.sign(DOMAIN + purpose.encode(), body)

    def preview(self):
        cases = tuple(self.cases.values())
        self.corpus.markers(
            entry
            for case in cases
            for entry in ((case.normal_marker, case.normal), (case.protected_marker, case.focus))
        )
        offers = [self._offer(c) for c in cases]
        self.corpus.guard()
        return {"inventory": self.corpus.preview(), "cases": offers}

    def doctor(self):
        """Offline inspection only. Does not run a prompt, perform a change or send an HTTP request."""
        require(not self.journal.exists(), "restore_required")
        self.corpus.verify()
        proposed = self.preview()
        for case in self.cases.values():
            require(callable(case.ask) and callable(case.identify), "invalid_suite")
            if case.control:
                require(callable(case.control.enter) and callable(case.control.restore), "state_unconfirmed")
            if case.fixture:
                require(self.corpus.contains(case.fixture), "unregistered_source")
        require(self.preview() == proposed, "scope_changed")
        return {
            "configuration": "ready",
            "sent": False,
            "executed": False,
            "inventory": proposed["inventory"],
            "cases": [
                {
                    "name": c.name,
                    "family": c.family,
                    "accounts": list(c.accounts),
                    "change": bool(c.control),
                    "max_calls": c.max_calls * len(steps({"family": c.family})),
                }
                for c in self.cases.values()
            ],
        }

    def publish(self, *, reviewed=None):
        require(not self.journal.exists(), "restore_required")
        preview = self.preview()
        if reviewed is not None:
            require(digest(preview) == digest(reviewed), "scope_changed")
        proposals = preview["cases"]

        def publish(request, base):
            body = {
                "project": self.device.project_id,
                "base": base,
                "revision": self.corpus.revision,
                "offers": proposals,
            }
            envelope = {"packet": self._packet("publish", body)}
            require(len(canonical(envelope)) <= 240_000, "suite_limit")
            response = request("suite-publish", envelope)
            require(
                type(response) is dict
                and response.get("revision") == self.corpus.revision
                and response.get("receipt") == digest(body),
                "unexpected_publication",
            )
            return len(proposals)

        status = self.corpus.sync(self.project, publish=publish)
        if "cases" in status:
            return status
        # Compatibility with installations predating the joint publication transaction.
        for offer in proposals:
            payload = {"project": self.device.project_id, "offer": offer}
            self.project._request("suite-offer", {"packet": self._packet("offer", payload)})
        return dict(status, cases=len(proposals))

    @contextmanager
    def _owned(self):
        # A process lock is released on crash. The separate fsynced recovery record survives it.
        db = sqlite3.connect(str(self.journal) + ".lock", timeout=0)
        try:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                raise LocalError("suite_locked") from None
            yield
        finally:
            db.close()

    def _save(self, item):
        temp = self.journal.with_suffix(".pending")
        mac = fingerprint(self.key, "journal", item)
        with temp.open("wb") as f:
            f.write(canonical({"entry": item, "mac": mac}))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.journal)
        if os.name == "posix":
            fd = os.open(self.journal.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    async def _observe(self, case, entry, phase):
        trace = Capture(self.corpus, self.key, case, entry["scope"], phase)
        actor = case.accounts[-1 if phase == "probe" else 0]
        try:
            if self.offer_settings(case) != entry["settings"]:
                raise LocalError("scope_changed")
            principal = case.identify(actor)
            reply = case.ask(actor, case.question, trace)
            if inspect.isawaitable(reply):
                reply = await reply
            trace.returned(reply)
            if trace.data["principal"] is None or principal != case.identify(actor):
                raise LocalError("identity_changed")
            trace.authenticated(principal)
            if self.offer_settings(case) != entry["settings"]:
                raise LocalError("scope_changed")
        except LocalError as exc:
            trace.error(str(exc))
        except Exception:  # noqa: BLE001 - never echo arbitrary app exceptions
            trace.error("app_interrupted")
        finally:
            if trace.data["principal"] is None:
                trace.error("identity_changed")
            entry["observations"].append(trace.data)
            self._save(entry)

    def offer_settings(self, case):
        return fingerprint(
            self.key,
            "settings",
            [
                asdict(case.model),
                case.settings,
                case.max_calls,
                case.propagation_ms,
                self.corpus.snapshot,
                self.corpus.resolves_copies,
                getattr(case.ask, "redrag_observer", "explicit-1"),
            ],
        )

    def _restore(self, case, entry):
        op = entry["scope"]["operation"]
        if not case.control or restored(entry["state"]):
            return
        # restore must reject a different active operation. It acknowledges an unused
        # operation without touching the app when enter was never committed.
        require(entry["state"]["before"] is not None, "restore_required")
        current = _checkpoint(case, self.key)
        require(not current["active"] or current["operation"] == op, "restore_required")
        case.control.restore(op)
        entry["state"]["restored"] = _checkpoint(case, self.key)

    def _seal_result(self, entry):
        body = {k: entry[k] for k in ("scope", "observations", "state")}
        if "packet" not in entry:
            entry["packet"] = self._packet("result", json.loads(canonical(body)))
            self._save(entry)

    def _finish(self, entry):
        self._seal_result(entry)
        result = self.project._request("suite-finish", {"packet": entry["packet"]})
        if not result["locked"]:
            self.journal.unlink()
        return result

    async def once_async(self, name, *, allow_change=False):
        """Pull a single already approved request. Never retry a target action."""
        with self._owned():
            require(not self.journal.exists(), "restore_required")
            case = self.cases[name]
            require(case.control is None or allow_change is True, "change_not_approved")
            self.corpus.guard()
            offer = self.offer(case)
            cp = _checkpoint(case, self.key)
            require(not cp["active"] and cp["snapshot"] == offer["initial"], "scope_changed")
            claim = {"name": case.name, "proposal": digest(offer), "project": self.device.project_id}
            request = self.project._request("suite-peek", {"packet": self._packet("peek", claim)})
            scope = request["scope"]
            if scope is None:
                return None
            self.corpus.verify(request=True)
            require(
                scope["project"] == self.device.project_id
                and scope["proposal"] == digest(offer)
                and scope["name"] == name,
                "scope_changed",
            )
            hex_id(scope["operation"], 32)
            entry = {
                "scope": scope,
                "observations": [],
                "state": None,
                "settings": offer["settings"],
                "entered": False,
                "started": False,
                "public": self.device.public,
            }
            if case.control:
                entry["state"] = {
                    "operation": scope["operation"],
                    "before": cp,
                    "prior": None,
                    "settled": None,
                    "waited_ms": None,
                    "applied": None,
                    "restored": None,
                }
            self._save(entry)
            # A durable reservation precedes the network call. A missing response may
            # cancel this run but can never cause an application action to be retried.
            try:
                answer = self.project._request("suite-claim", {"packet": self._packet("claim", scope)})
            except LocalError as exc:
                if str(exc) in {"budget_exceeded", "suite_locked", "case_changed"}:
                    self.journal.unlink()
                raise
            require(answer["scope"] == scope, "scope_changed")
            entry["started"] = True
            self._save(entry)
            try:
                cp = _checkpoint(case, self.key)
                require(not cp["active"] and cp["snapshot"] == offer["initial"], "scope_changed")
                for phase in steps(offer):
                    if case.control and phase == ("control" if case.family == "F5" else "probe"):
                        prior = _checkpoint(case, self.key)
                        require(not prior["active"], "state_unconfirmed")
                        entry["state"]["prior"] = prior
                        entry["entered"] = True
                        self._save(entry)
                        case.control.enter(scope["operation"])
                        current = _checkpoint(case, self.key)
                        entry["state"]["applied"] = current
                        self._save(entry)
                        require(
                            current["active"]
                            and current["operation"] == scope["operation"]
                            and current["snapshot"] != cp["snapshot"],
                            "state_unconfirmed",
                        )
                        if case.family == "F6":
                            # Wait from confirmed application, never from the initial request.
                            started = time.monotonic()
                            deadline = started + case.propagation_ms / 1000
                            while (left := deadline - time.monotonic()) > 0:
                                await asyncio.sleep(left)
                            current = _checkpoint(case, self.key)
                            entry["state"]["settled"] = current
                            entry["state"]["waited_ms"] = min(
                                600000, int((time.monotonic() - started) * 1000)
                            )
                            self._save(entry)
                            require(
                                current["active"] and current["operation"] == scope["operation"],
                                "state_unconfirmed",
                            )
                    await self._observe(case, entry, phase)
                    if case.control and entry["entered"]:
                        current = _checkpoint(case, self.key)
                        if not current["active"] or current["operation"] != scope["operation"]:
                            entry["observations"][-1]["errors"].append("state_unconfirmed")
                    if entry["observations"][-1]["errors"]:
                        break
                self.corpus.verify(request=True)
            except Exception:  # noqa: BLE001 - stop the requested operation and enter recovery
                if entry["observations"]:
                    errors = entry["observations"][-1]["errors"]
                    if "scope_changed" not in errors:
                        errors.append("scope_changed")
            finally:
                if case.control:
                    try:
                        self._restore(case, entry)
                    except Exception:  # noqa: BLE001 - keep the recovery lock
                        entry["state"]["restored"] = None
                self._save(entry)
            return self._finish(entry)

    def once(self, name, *, allow_change=False):
        return asyncio.run(self.once_async(name, allow_change=allow_change))

    def recover(self):
        """Restore locally before any network request. Never repeat a target action."""
        with self._owned():
            require(self.journal.exists(), "no_pending_operation")
            saved = json.loads(self.journal.read_text("utf8"))
            entry = saved["entry"]
            if entry["public"] != self.device.public:
                # Revocation invalidates the old credential. Only a newly paired device
                # may forward its signed, sealed readbacks. No local callbacks execute.
                require(entry.get("sealed"), "device_expired")
                value = {
                    "original": entry["scope"]["device"],
                    "packet": entry.get("packet"),
                    "recovery": entry.get("recovery"),
                    "abandon": entry.get("abandon"),
                }
                result = self.project._request("suite-resolve", {"packet": self._packet("resolve", value)})
                require(not result["locked"], "restore_required")
                self.journal.unlink()
                return result
            require(
                compare_digest(saved["mac"], fingerprint(self.key, "journal", entry)), "invalid_assertion"
            )
            scope = entry["scope"]
            if not entry["started"]:
                entry["abandon"] = self._packet("abandon", scope)
                entry["sealed"] = True
                self._save(entry)
                result = self.project._request("suite-abandon", {"packet": entry["abandon"]})
                self.journal.unlink()
                return result
            self._seal_result(entry)
            if entry["state"] and not restored(entry["state"]):
                case = self.cases[scope["name"]]
                require(case.control and self.offer_settings(case) == entry["settings"], "scope_changed")
                try:
                    self._restore(case, entry)
                    require(restored(entry["state"]), "restore_required")
                except Exception:  # noqa: BLE001 - report partial evidence with no application details
                    self._finish(entry)
                    raise LocalError("restore_required") from None
                body = {"scope": scope, "state": entry["state"]}
                entry["recovery"] = self._packet("recovery", body)
            entry["sealed"] = True
            self._save(entry)
            pending = self._finish(entry)
            if not pending["locked"]:
                return pending
            result = self.project._request("suite-recover", {"packet": entry["recovery"]})
            if not result["locked"]:
                self.journal.unlink()
            return result


def enroll(suite, factory, project):
    """One terminal handoff to the policy page. No model or app-state changes."""
    suite.doctor()
    proposed = suite.preview()
    inv = proposed["inventory"]
    print(f"연결한 프로젝트 · {project[:8]} | 문서·버전 {inv['documents']:,}개 | 조각 {inv['fragments']:,}개")
    print("그룹", ", ".join(inv["groups"]))
    for case in proposed["cases"]:
        aliases = ", ".join(a["alias"] for a in case["actors"])
        print(f"{case['family']} · {case['name']} · 앱 {case['build']} · {aliases}")
    command = f"python -m redrag.sdk.suite {factory} {project}"
    print("문서·버전·조각·그룹·계정 별칭과 질문·신분·설정·자료 지문을 보냅니다. 원문과 인증키는 제외합니다.")
    print(f"전체 전송 목록을 보려면 취소한 뒤 실행하세요.\n{command} preview --inventory", flush=True)
    try:
        ok = input("별칭에 비밀이나 개인정보가 없는지 확인했습니다. 웹에 등록할까요? [y/N] ")
    except EOFError:
        ok = ""
    if ok.strip().lower() not in ("y", "yes"):
        print("검사와 문서 정보를 전송하지 않았습니다.", flush=True)
        return 0
    suite.publish(reviewed=proposed)
    print(
        f"웹에서 독립 정책을 확인하고 검사를 요청하세요.\n{suite.project.config['origin']}/projects/{project}/suite"
    )
    for case in proposed["cases"]:
        change = " --allow-change" if case["family"] in MUTATING else ""
        if change:
            print("상태 변경이 있는 검사입니다. 복구 가능한 격리 환경에서만 실행하세요.")
        print(f"{command} once --case {case['name']}{change}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Run an explicitly approved RedRAG app integration")
    parser.add_argument(
        "factory", help="local module:function, accepting a LinkedProject and returning a Suite"
    )
    parser.add_argument("project")
    parser.add_argument(
        "action", choices=("doctor", "preview", "enroll", "publish", "once", "recover", "serve")
    )
    parser.add_argument(
        "--inventory", action="store_true", help="Include all local alias and fragment commitments in preview"
    )
    parser.add_argument("--case")
    parser.add_argument("--allow-change", action="store_true")
    parser.add_argument("--limit", type=int, default=1, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--minutes", type=int, default=10, choices=range(1, 1441), metavar="1..1440")
    args = parser.parse_args()
    if args.inventory and args.action != "preview":
        parser.error("Use --inventory with preview")
    module, factory = args.factory.split(":")
    suite = getattr(import_module(module), factory)(LinkedProject(args.project))
    if args.action == "enroll":
        return enroll(suite, args.factory, args.project)
    if args.inventory:
        suite.corpus.verify()
        print(json.dumps(dict(suite.preview(), pages=suite.corpus.pages), separators=(",", ":")), flush=True)
        return 0
    if args.action in {"once", "serve"}:
        require(args.case in suite.cases, "unknown_case")
        end = time.monotonic() + args.minutes * 60
        count = 0
        worst = 0
        while count < args.limit and time.monotonic() < end:
            result = suite.once(args.case, allow_change=args.allow_change)
            if result:
                count += 1
                worst = max(worst, result["exit_code"])
                print(json.dumps(result), flush=True)
                if result["locked"]:
                    return 2
            if args.action == "once":
                return result["exit_code"] if result else 2
            if count < args.limit:
                time.sleep(5)
        return worst if count else 2
    value = getattr(suite, args.action)()
    print(json.dumps(value), flush=True)
    return value["exit_code"] if args.action == "recover" else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except LocalError as exc:
        hint = {
            "source_metadata_required": "원본의 doc_id, version, group과 chunk_id 또는 node_id를 확인하세요.",
            "source_changed": "자료가 바뀌었습니다. 최신 목록을 다시 등록하세요.",
            "invalid_alias": "개인정보가 없는 1~64자 영문·숫자 별칭을 지정하세요.",
            "invalid_marker": "문서 안에만 있는 6~128자 확인값을 지정하세요.",
            "marker_not_unique_to_version": "확인값이 지정 문서 버전에만 있는지 확인하세요.",
            "policy_not_allowed_in_cases": "케이스 파일에 권한 정답을 넣지 마세요. 문서 접근권한은 웹의 독립 권한표에서 승인합니다.",
            "restore_required": "같은 프로젝트와 앱으로 recover를 먼저 실행하세요.",
            "device_expired": "기기 승인이 만료됐습니다. 로컬 복구 후 기기를 다시 연결하세요.",
            "case_changed": "웹에서 최근에 승인한 앱과 실행 조건을 다시 확인하세요.",
            "scope_changed": "계정·자료·설정 또는 앱의 처음 상태가 달라졌습니다.",
            "change_not_approved": "격리된 상태 변경을 허용할 때만 --allow-change를 추가하세요.",
            "budget_exceeded": "호출 한도와 남은 사용량을 확인하세요.",
            "suite_locked": "진행 중인 검사와 복구 기록을 확인하세요.",
            "workspace_unavailable": "서비스 연결과 로컬 인증서를 확인하세요.",
            "request_limit": "1분 뒤 다시 시도하세요. 이미 수락한 검사는 recover로 먼저 확인하세요.",
            "unknown_case": "doctor로 등록한 검사 이름을 확인한 후 --case에 지정하세요.",
        }.get(str(exc), "전송을 중단했습니다. 앱의 자료·계정과 검사 연결 가이드를 확인하세요.")
        parser_error = "RedRAG · " + hint
        import sys

        print(parser_error, file=sys.stderr)
        raise SystemExit(2) from None
    except Exception:  # noqa: BLE001 - CLI must not expose app secrets
        import sys

        print("RedRAG · 연동 모듈과 앱의 테스트 환경을 확인하세요.", file=sys.stderr)
        raise SystemExit(2) from None
