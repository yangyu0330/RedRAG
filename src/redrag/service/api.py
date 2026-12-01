"""Restricted pilot API. TLS termination and a real executor are separate."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import json
import logging

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from redrag.service.preference_retries import claim_preference_retry, receive_preference_retry, request_preference_retry
from redrag.service.state_readbacks import attempt_recovery_history, list_readbacks, receive_readback, request_readback
from redrag.service.store import Store, StoreError
from redrag.service.ci_access import CIAccess
from redrag.core.reporting import junit


_bearer = HTTPBearer(auto_error=False)
_STATUS = {
    "unauthorized": 401, "not_found": 404, "nonce_used": 409,
    "attempt_closed": 409, "invalid_state": 409, "policy_revision_conflict": 409,
    "queue_full": 429, "invalid_evidence": 400, "invalid_policy": 400,
    "invalid_configuration": 400, "invalid_budget": 400, "invalid_manifest": 400,
    "state_check_required": 409, "budget_exceeded": 409,
    'ci_launch_unsupported':409,'ci_operation_conflict':409,'ci_launch_budget_exceeded':409,'ci_execution_pending':409,
}


def _reply(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(jsonable_encoder(data), status_code=status, headers={"Cache-Control": "no-store"})


async def _call(fn, *args, **kwargs):
    try:
        return await run_in_threadpool(fn, *args, **kwargs), None
    except StoreError as exc:
        code = exc.code if exc.code in _STATUS else "service_error"
        return None, _reply({"error": code}, _STATUS.get(code, 500))
    except Exception:
        return None, _reply({"error": "service_error"}, 500)


async def _json_body(request: Request, limit: int):
    """Read a bounded object, rejecting duplicate keys without echoing input."""
    try:
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > limit):
            return None
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > limit:
                return None
            chunks.extend(chunk)
        def unique(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise ValueError
                obj[key] = value
            return obj
        def invalid_constant(_value):
            raise ValueError
        value = json.loads(bytes(chunks), object_pairs_hook=unique, parse_constant=invalid_constant)
        return value if type(value) is dict else None
    except (ValueError, UnicodeError, RecursionError):
        return None


def create_api(store: Store, *, retention_interval_seconds: float = 3600, ingress=None, draining=None) -> FastAPI:
    if type(retention_interval_seconds) not in (int, float) or not 0.05 <= retention_interval_seconds <= 86400:
        raise ValueError("Invalid retention interval")

    @asynccontextmanager
    async def lifespan(_app):
        async def retention_loop():
            while True:
                try:
                    count = await run_in_threadpool(store.purge_expired)
                except Exception:
                    logging.getLogger(__name__).warning("Retention sweep failed")
                    count = 0
                await asyncio.sleep(0.05 if count == 100 else retention_interval_seconds)

        task = asyncio.create_task(retention_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware('http')
    async def deployment_gate(request:Request,call_next):
        if ingress is not None and not ingress.accepts(request):return _reply({'error':'invalid_ingress'},400)
        if draining is not None and draining() and request.method not in {'GET','HEAD'}:return _reply({'error':'service_draining'},503)
        try:return await call_next(request)
        except Exception:return _reply({'error':'service_error'},500)

    async def authorize(project_id: str, auth: HTTPAuthorizationCredentials | None):
        if auth is None or auth.scheme.lower() != "bearer":
            return _reply({"error": "unauthorized"}, 401)
        project, failure = await _call(store.owner_project, auth.credentials)
        if failure is not None:
            return failure
        if not hmac.compare_digest(project.encode("utf-8"), project_id.encode("utf-8")):
            return _reply({"error": "not_found"}, 404)
        return None

    @app.get("/health")
    async def health():
        return _reply({"status": "alive"})

    @app.get('/v1/ci/projects/{project_id}/{kind}/{record_id}/report')
    async def ci_report(project_id: str,kind: str,record_id: str,auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        if auth is None or auth.scheme.lower()!='bearer':return _reply({'error':'unauthorized'},401)
        result,failure=await _call(CIAccess(store).report,auth.credentials,project_id,kind,record_id)
        return failure or _reply(result)

    @app.get('/v1/ci/projects/{project_id}/{kind}/{record_id}/junit')
    async def ci_junit(project_id: str,kind: str,record_id: str,auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        if auth is None or auth.scheme.lower()!='bearer':return _reply({'error':'unauthorized'},401)
        result,failure=await _call(CIAccess(store).report,auth.credentials,project_id,kind,record_id)
        return failure or Response(junit(result),media_type='application/xml',headers={'Cache-Control':'no-store'})

    @app.post('/v1/ci/projects/{project_id}/{kind}/{record_id}/launch')
    async def ci_launch(project_id: str,kind: str,record_id: str,request: Request,auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        if auth is None or auth.scheme.lower()!='bearer':return _reply({'error':'unauthorized'},401)
        payload=await _json_body(request,2048)
        if payload is None or set(payload)!={'app_version','operation_key'}:return _reply({'error':'invalid_configuration'},400)
        current,failure=await _call(CIAccess(store).launch,auth.credentials,project_id,kind,record_id,**payload)
        return failure or _reply({'record_id':current,'mode':'new_target_execution'},201)

    @app.post("/v1/projects/{project_id}/targets/{target_id}/policies")
    async def register_policy(project_id: str, target_id: str, request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        payload = await _json_body(request, 1024 * 1024)
        if payload is None:
            return _reply({"error": "invalid_policy"}, 400)
        digest, failure = await _call(store.put_policy, project_id, target_id, payload)
        return failure or _reply({"fingerprint": digest}, 201)

    @app.post("/v1/projects/{project_id}/runs")
    async def create_run(project_id: str, request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        payload = await _json_body(request, 8192)
        keys = {"target_id", "policy_id", "policy_revision", "cases", "call_limit", "run_seconds"}
        if payload is None or set(payload) != keys:
            return _reply({"error": "invalid_configuration"}, 400)
        run_id, failure = await _call(store.enqueue, project_id, payload["target_id"], payload["policy_id"], payload["policy_revision"], cases=payload["cases"], call_limit=payload["call_limit"], run_seconds=payload["run_seconds"])
        return failure or _reply({"run_id": run_id, "status": "queued"}, 202)

    @app.get("/v1/projects/{project_id}/runs/{run_id}")
    async def get_run(project_id: str, run_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        run, failure = await _call(store.get_run, project_id, run_id)
        return failure or _reply(run)

    @app.get("/v1/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/evidence")
    async def get_evidence(project_id: str, run_id: str, attempt_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        evidence, failure = await _call(store.get_attempt_evidence, project_id, run_id, attempt_id)
        return failure or _reply(evidence)

    @app.get("/v1/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/state-readbacks")
    async def get_readback_history(project_id: str, run_id: str, attempt_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        history, failure = await _call(list_readbacks, store, project_id, run_id, attempt_id)
        return failure or _reply({"readbacks": history})

    @app.post("/v1/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/state-readbacks")
    async def start_state_readback(project_id: str, run_id: str, attempt_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        readback, failure = await _call(request_readback, store, project_id, run_id, attempt_id)
        return failure or _reply(readback, 202)

    @app.post("/v1/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/preference-retry")
    async def request_display_retry(project_id: str, run_id: str, attempt_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        retry_id, failure = await _call(request_preference_retry, store, project_id, run_id, attempt_id)
        return failure or _reply({"retry_id": retry_id}, 202)

    @app.get("/v1/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/preference-retry")
    async def get_display_retry(project_id: str, run_id: str, attempt_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        history, failure = await _call(attempt_recovery_history, store, project_id, run_id, attempt_id)
        return failure or _reply({"retry": history["preference_retry"]})

    @app.get("/v1/projects/{project_id}/runs/{run_id}/control")
    async def get_control(project_id: str, run_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        challenge, failure = await _call(store.get_control_challenge, project_id, run_id)
        return failure or _reply(challenge)

    @app.post("/v1/projects/{project_id}/runs/{run_id}/control-ready")
    async def control_ready(project_id: str, run_id: str, request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        payload = await _json_body(request, 1024)
        if payload is None or set(payload) != {"challenge_id"}:
            return _reply({"error": "invalid_configuration"}, 400)
        _, failure = await _call(store.signal_control_ready, project_id, run_id, payload["challenge_id"])
        return failure or _reply({"status": "ready_to_verify"})

    @app.post("/v1/projects/{project_id}/runs/{run_id}/cancel")
    async def cancel_run(project_id: str, run_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        status, failure = await _call(store.cancel, project_id, run_id)
        return failure or _reply({"status": status})

    @app.post("/v1/projects/{project_id}/runs/{run_id}/retry")
    async def retry_run(project_id: str, run_id: str, request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        payload = await _json_body(request, 1024)
        if payload is None or set(payload) != {"case_id"}:
            return _reply({"error": "invalid_configuration"}, 400)
        retry_id, failure = await _call(store.request_retry, project_id, run_id, payload["case_id"])
        return failure or _reply({"retry_id": retry_id, "status": "queued"}, 202)

    @app.delete("/v1/projects/{project_id}/runs/{run_id}/artifacts")
    async def delete_run_artifacts(project_id: str, run_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        failure = await authorize(project_id, auth)
        if failure is not None:
            return failure
        _, failure = await _call(store.purge_run_artifacts, project_id, run_id)
        return failure or _reply({"status": "artifacts_deleted"})

    @app.post("/v1/evidence")
    async def collect(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        if auth is None or auth.scheme.lower() != "bearer":
            return _reply({"error": "unauthorized"}, 401)
        _, failure = await _call(store.evidence_target, auth.credentials)
        if failure is not None:
            return failure
        payload = await _json_body(request, 64 * 1024)
        if payload is None:
            return _reply({"error": "invalid_evidence"}, 400)
        _, failure = await _call(store.receive_evidence, auth.credentials, payload)
        return failure or _reply({"status": "accepted"}, 202)

    @app.post("/v1/state-readbacks")
    async def collect_state_readback(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        if auth is None or auth.scheme.lower() != "bearer":
            return _reply({"error": "unauthorized"}, 401)
        payload = await _json_body(request, 2048)
        if payload is None:
            return _reply({"error": "invalid_evidence"}, 400)
        _, failure = await _call(receive_readback, store, auth.credentials, payload)
        return failure or _reply({"status": "accepted"}, 202)

    @app.post("/v1/preference-retries/{retry_id}/claim")
    async def claim_display_retry(retry_id: str, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        if auth is None or auth.scheme.lower() != "bearer":
            return _reply({"error": "unauthorized"}, 401)
        ticket, failure = await _call(claim_preference_retry, store, auth.credentials, retry_id)
        return failure or _reply(ticket)

    @app.post("/v1/preference-retries")
    async def collect_display_retry(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(_bearer)):
        if auth is None or auth.scheme.lower() != "bearer":
            return _reply({"error": "unauthorized"}, 401)
        payload = await _json_body(request, 2048)
        if payload is None:
            return _reply({"error": "invalid_evidence"}, 400)
        _, failure = await _call(receive_preference_retry, store, auth.credentials, payload)
        return failure or _reply({"status": "accepted"}, 202)

    return app
