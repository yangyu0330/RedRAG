"""Explicitly paired, outbound-only SDK for a RedRAG HTTPS workspace."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import time

from cryptography.hazmat.primitives.asymmetric import ec
import httpx

from redrag.service.ingress import WebIngress
from redrag.core.source_comparison import missing_state
from redrag.sdk import coverage, inventory
from redrag.sdk.catalog import Catalog
from redrag.sdk.ledger import LocalError, _home
from redrag.sdk.linked_capture import Capture, Device
from redrag.sdk.questions import selected
from redrag.sdk.readiness import preflight


def _folder():
    folder = _home().parent / "connections" if not os.environ.get("REDRAG_SDK_HOME") else _home() / "connections"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def _path(project):
    if type(project) is not str or not re.fullmatch("[a-f0-9]{32}", project):
        raise LocalError("invalid_project")
    return _folder() / (project + ".json")


def _read(path):
    try:
        if path.stat().st_size > 16384:
            raise ValueError
        item = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(item, dict):
            raise ValueError
        return item
    except (ValueError, OSError):
        raise LocalError("connection_file_unavailable") from None


def _validate(config):
    if type(config) is not dict or type(config.get("origin")) is not str:
        raise LocalError("invalid_connection_settings")
    if config.get("version") == "redrag-https-1":
        if set(config) != {"version", "project", "origin"}:
            raise LocalError("invalid_connection_settings")
        try:
            WebIngress(config["origin"])
        except ValueError:
            raise LocalError("invalid_connection_settings") from None
    elif (set(config) != {"version", "project", "origin", "ca"}
          or config["version"] != "redrag-loopback-1"
          or not re.fullmatch(r"https://127\.0\.0\.1:[1-9][0-9]{3,4}", config["origin"])
          or not 1024 <= int(config["origin"].rsplit(":", 1)[-1]) <= 65535
          or type(config["ca"]) is not str or not config["ca"].startswith("-----BEGIN CERTIFICATE-----")
          or "PRIVATE" in config["ca"]):
        raise LocalError("invalid_connection_settings")
    _path(config["project"])


def _save(project, payload):
    dest = _path(project)
    tmp = dest.with_suffix("." + secrets.token_hex(8))
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
        json.dump(payload, stream)
    os.replace(tmp, dest)


@contextmanager
def _connection(config):
    # One client per bounded operation. No shared cookie jar, token, origin or
    # TLS context between projects, threads or separate publication attempts.
    _validate(config)
    try:
        ctx = True
        if config["version"] == "redrag-loopback-1":
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_verify_locations(cadata=config["ca"])
        client = httpx.Client(verify=ctx, trust_env=False, timeout=15, follow_redirects=False)
    except (httpx.HTTPError, ValueError, ssl.SSLError, OSError):
        raise LocalError("workspace_unavailable") from None
    with client as opened:
        yield opened


def _post(config, token, action, fields):
    with _connection(config) as client:
        return _send(client, config, token, action, fields)


def _send(client, config, token, action, fields):
    origin = config["origin"]
    try:
        client.cookies.clear()
        res = client.post(f'{origin}/app-link/{config["project"]}/{action}', json=fields,
                          headers={"Origin": origin, "Authorization": "Bearer " + token})
        value = res.json()
    except (httpx.HTTPError, ValueError, ssl.SSLError, OSError):
        raise LocalError("workspace_unavailable") from None
    if res.status_code != 200 or not isinstance(value, dict):
        code = value.get("error") if type(value) is dict else None
        raise LocalError(code if code in {"device_expired", "already_connected", "pending_limit", "already_started",
                                          "request_closed", "sample_changed", "invalid_control", "account_limit",
                                          "invalid_sample", "invalid_identity", "invalid_receipt", "not_found",
                                          "invalid_inventory", "questions_changed", "ordinary_busy",
                                          "ordinary_registration_changed", "invalid_ordinary_tests",
                                          "invalid_app_features", "invalid_prior_summary",
                                          "prior_report_conflict", "prior_report_limit", "suite_locked",
                                          "inventory_limit", "inventory_changed", "missing_page", "invalid_suite",
                                          "invalid_assertion", "invalid_page", "case_changed", "suite_limit", "request_limit",
                                          "restore_required", "suite_expired", "budget_exceeded"}
                         else "connection_refused")
    return value


def connect(path, *, browser=True, reuse=False):
    """Create private material locally. The downloaded settings carry no credential."""
    config = _read(Path(path))
    _validate(config)
    project = config["project"]
    if reuse and _path(project).exists():
        prior = LinkedProject(project)
        if prior.config != config:
            raise LocalError("connection_changed")
        try:
            state = prior._request("status", {}).get("state")
        except LocalError as exc:
            if str(exc) != "device_expired":
                raise
            state = "expired"
        if state == "active":
            print(f"RedRAG  {config['origin']}   기존 기기 승인을 확인했습니다.", flush=True)
            return
        if state not in ("expired", "revoked"):
            raise LocalError("connection_refused")
    journal = _folder() / (project + ".suite")
    if journal.is_file():
        try:
            if not json.loads(journal.read_text("utf8"))["entry"].get("sealed"):
                raise LocalError("restore_required")
        except (KeyError, TypeError, ValueError, OSError):
            raise LocalError("restore_required") from None
    signer = ec.generate_private_key(ec.SECP256R1())
    token = secrets.token_hex(32)
    device = Device(project, bytes.fromhex(token), signer)
    request = _post(config, token, "pair", {"public_key": device.public})
    if type(request.get("device")) is not str or not re.fullmatch("[0-9a-f]{32}", request["device"]):
        raise LocalError("connection_refused")
    code = request["device"][:8].upper()
    print(f"RedRAG  {config['origin']}   연결 번호 {code}", flush=True)
    print("5분 안에 프로젝트의 ‘내 앱 연결’에서 같은 번호를 확인하고 승인하세요.", flush=True)
    if browser:
        import webbrowser
        webbrowser.open(config["origin"] + "/projects/" + project + "/start")
    until = time.monotonic() + 300
    while time.monotonic() < until:
        state = _post(config, token, "status", {}).get("state")
        if state not in ("pending", "active"):
            raise LocalError("connection_refused")
        if state == "active":
            _save(project, dict(config=config, token=token, signer=f"{signer.private_numbers().private_value:064x}"))
            print("연결됐습니다. 이제 앱에서 기존 테스트를 실행하세요.", flush=True)
            return
        time.sleep(2)
    raise LocalError("device_expired")


class LinkedProject:
    """Capture a fresh request after authentication in the developer's own app."""

    def __init__(self, project_id):
        record = _read(_path(project_id))
        try:
            self.config = record["config"]
            _validate(self.config)
            self._token = record["token"]
            signer = ec.derive_private_key(int(record["signer"], 16), ec.SECP256R1())
            if project_id != self.config["project"] or not re.fullmatch("[0-9a-f]{64}", self._token):
                raise ValueError
            self._device = Device(project_id, bytes.fromhex(self._token), signer)
        except (ValueError, KeyError, TypeError):
            raise LocalError("invalid_connection_settings") from None

    def _request(self, action, body):
        return _post(self.config, self._token, action, body)

    @contextmanager
    def _inventory_connection(self):
        config, token = dict(self.config), self._token
        with _connection(config) as client:
            def request(action, body):
                if action not in {"inventory-status", "inventory-stage", "inventory-page",
                                  "inventory-pages", "inventory-commit", "suite-publish"}:
                    raise LocalError("invalid_inventory")
                return _send(client, config, token, action, body)
            yield request

    def report(self, run):
        return self._request("report", {"run": run})

    def suite(self, documents, cases, *, read_revision=None, resolve_source=None):
        """Bind ordinary app records, LangChain documents or LlamaIndex nodes to local policy tests."""
        from redrag.sdk.suite import Suite
        return Suite(self, documents, cases, read_revision=read_revision, resolve_source=resolve_source)

    def preview_app(self, sources, *, project_metadata=None, settings=None):
        """Build an offline, pre-question preview. Review the return value before publishing it."""
        if project_metadata is not None and type(project_metadata) is not dict:
            raise LocalError("invalid_display_fields")
        metadata = project_metadata or {}
        app = {k: metadata[k] for k in ("name", "description", "framework") if k in metadata}
        return inventory.preview_inventory(self._device, Catalog(sources), include_metadata=True, app=app,
                                           conditions=settings, use_aliases=True)

    def preview_inventory(self, catalog, *, include_metadata=False, app=None, conditions=None):
        """Preview locally. No text or metadata is uploaded by this call."""
        return inventory.preview_inventory(self._device, catalog, include_metadata=include_metadata,
                                           app=app, conditions=conditions)

    def publish_inventory(self, preview):
        """Send only the reviewed display fields for the paired project."""
        return self._request("inventory", {"inventory": inventory.validate_inventory(preview)})

    def selected_questions(self):
        """Rebuild the selected templates for local review. Never execute a returned question."""
        payload = self._request("questions", {})
        if type(payload) is not dict or set(payload) != {"inventory", "selected"}:
            raise LocalError("questions_changed")
        return selected(payload["inventory"], payload["selected"])

    def declare_features(self, catalog, *, app_version, document_input=None, citations=None,
                         cache=None, permission_updates=None):
        """Declare what the app has. These flags never change a policy or run a test."""
        data = coverage.features(dict(
            app=app_version, profile=self.preview_inventory(catalog)["profile"],
            features=dict(F3=document_input, F4=citations, F5=cache, F6=permission_updates),
        ))
        return self._request("features", {"declaration": data})

    def preview_prior(self, report, *, source_project, source_target):
        """Read a historical RedRAG report offline. Check its old project and app identifiers."""
        return coverage.preview(self._device, report, source_project=source_project, source_target=source_target)

    def publish_prior(self, preview):
        """Share the reviewed counts only. No prior case becomes a new SDK result."""
        return self._request("prior", {"summary": coverage.summary(preview)})

    def preview(self, **request):
        """Inspect aliases/settings locally. No HTTP, model call or approval is made."""
        missing = [name for name in preflight(app_version=request.get("app_version"),
                   conditions=request.get("conditions"))["missing"] if name != "baseline"]
        try:
            missing.extend(f"read_state.{k}" for k in missing_state(request["read_state"]()))
        except Exception:
            missing.append("read_state")
        if missing:
            return dict(ready=False, missing=missing)
        try:
            sample = Capture(self._device, **request).sample
        except LocalError as exc:
            known = ("authenticated_identity_required", "invalid_alias", "control_marker_invalid",
                     "control_marker_not_unique", "invalid_test", "trusted_hooks_required",
                     "unknown_privacy_reference", "invalid_answer_privacy", "invalid_answer_review",
                     "review_source_changed", "wrong_reference_scope", "invalid_source_scope")
            return dict(ready=False, missing=[str(exc) if str(exc) in known else "test_settings"])
        except Exception:
            return dict(ready=False, missing=["request_or_login"])
        sources = sample["profile"]["sources"]
        return dict(ready=True, missing=[], test=sample["case"], app_version=sample["app"],
                    **({"privacy": sample["privacy"]} if "privacy" in sample else {}),
                    **({"review": sample["review"]} if "review" in sample else {}),
                    account=sample["account"], identity=sample["identity"],
                    sources=[row[1:] for row in sources],
                    control=(sample["control"] or {}).get("resource"))

    @contextmanager
    def trace(self, *, case, account, authenticated_identity, catalog, question, app_version,
              conditions, read_state, expected_answer=None, privacy=None, review=None):
        capture = Capture(self._device, case=case, account=account, authenticated_identity=authenticated_identity,
                          catalog=catalog, question=question, app_version=app_version, conditions=conditions,
                          read_state=read_state, expected_answer=expected_answer, privacy=privacy, review=review)
        with self._record(capture) as trace:
            yield trace

    @contextmanager
    def _record(self, capture, *, ticket=None):
        case, account = capture.sample["case"], capture.sample["account"]
        fields = {"sample": capture.sample}
        if ticket is not None:
            fields["ticket"] = ticket
        plan = self._request("begin", fields)
        if plan.get("blocked"):
            raise LocalError("검사 조건이 달라졌습니다. 웹에서 변경 항목을 확인하세요.")
        try:
            trace = capture.open(plan["scope"], plan["revision"])
        except (ValueError, KeyError):
            raise LocalError("초기 상태와 로그인 계정을 확인하고 웹에서 다시 준비하세요.") from None
        completed = False
        try:
            yield trace
            completed = True
        finally:
            try:
                packet = capture.finish(completed, plan["plan"])
                trace.result = self._request("finish", dict(case=case, account=account, packet=packet,
                                                            request=plan["scope"]["request_id"]))
            except Exception as exc:
                if completed:
                    if isinstance(exc, LocalError):
                        raise
                    raise LocalError("recording_failed") from None
