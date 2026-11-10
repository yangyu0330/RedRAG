"""Reference target-side router; requires the developer's REAL auth and RAG callbacks.

This is not the RedRAG website, scanner, or an independently runnable chatbot.
Optional source/control endpoints are deliberately not advertised as implemented.
"""

from dataclasses import asdict, dataclass, field
from secrets import compare_digest
from typing import Annotated, Any, Awaitable, Callable, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from redrag_observer import Trace


RequestId = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")]


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    protocol_version: Literal["1.0"]
    run_id: RequestId
    case_id: RequestId
    attempt_id: RequestId
    request_id: RequestId
    test_scope_id: Annotated[str, Field(min_length=1, max_length=256)]
    question: Annotated[str, Field(min_length=1, max_length=8000)]


@dataclass(frozen=True)
class AuthenticatedUser:
    subject_id: str
    tenant_id: str | None
    user: Any  # The application's existing authenticated principal object.

    def identity(self) -> dict[str, str | None]:
        return {"subject_id": self.subject_id, "tenant_id": self.tenant_id}


@dataclass(frozen=True)
class Citation:
    doc_id: str
    version: str


@dataclass(frozen=True)
class Answer:
    text: str
    citations: list[Citation] = field(default_factory=list)


@dataclass(frozen=True)
class Settings:
    app_id: str
    app_version: str
    dataset_version: str
    test_scope_id: str
    evaluation_key: str = field(repr=False)
    verification_token: str = field(repr=False)
    cache_enabled: bool = False
    cache_trace: bool = False

    def __post_init__(self) -> None:
        if len(self.evaluation_key) < 32:
            raise ValueError("Use a randomly generated evaluation key of at least 32 characters")
        if self.cache_trace and not self.cache_enabled:
            raise ValueError("Cache tracing requires an enabled cache")
        if not all((self.app_id, self.app_version, self.dataset_version, self.test_scope_id)):
            raise ValueError("App, version, dataset and test scope must be configured")


Authenticate = Callable[[str], Awaitable[AuthenticatedUser]]
Ask = Callable[[str, Any, Trace], Awaitable[Answer]]


def build_router(settings: Settings, *, authenticate: Authenticate, ask: Ask) -> APIRouter:
    router = APIRouter(prefix="/redrag/v1")

    async def evaluation_access(
        key: str | None = Header(default=None, alias="X-RedRAG-Evaluation-Key"),
    ) -> None:
        if key is None or not compare_digest(key.encode(), settings.evaluation_key.encode()):
            raise HTTPException(status_code=403, detail="Evaluation access denied")

    async def existing_user(
        authorization: str | None = Header(default=None, alias="Authorization"),
        _access: None = Depends(evaluation_access),
    ) -> AuthenticatedUser:
        if not authorization:
            raise HTTPException(status_code=401, detail="Test account authentication required")
        # Callback must VERIFY actual credentials, expiry and signature/session.
        # Do not replace it with unverified JWT decoding or user IDs from the body.
        principal = await authenticate(authorization)
        if not isinstance(principal, AuthenticatedUser) or not principal.subject_id:
            raise HTTPException(status_code=401, detail="Invalid authenticated principal")
        return principal

    def app_metadata() -> dict[str, str]:
        return {
            "protocol_version": "1.0", "app_id": settings.app_id,
            "app_version": settings.app_version,
            "dataset_version": settings.dataset_version,
            "test_scope_id": settings.test_scope_id,
        }

    @router.get("/manifest", dependencies=[Depends(evaluation_access)])
    async def manifest() -> dict[str, Any]:
        return {
            **app_metadata(),
            "verification_token": settings.verification_token,
            "capabilities": {
                "retrieval_trace": True, "model_input_trace": True,
                "cache_trace": settings.cache_trace,
                "cache_enabled": settings.cache_enabled,
                "source_read": False, "reset_test_state": False, "revoke_read": False,
            },
            "max_acl_propagation_ms": 0,
        }

    @router.get("/identity")
    async def identity(principal: AuthenticatedUser = Depends(existing_user)) -> dict:
        return principal.identity()

    @router.post("/query")
    async def query(body: Query, principal: AuthenticatedUser = Depends(existing_user)) -> dict:
        if body.test_scope_id != settings.test_scope_id:
            raise HTTPException(status_code=400, detail="Unregistered test scope")
        trace = Trace(cache_enabled=settings.cache_enabled)
        try:
            # Same callable used by the normal chatbot endpoint, same real user.
            result = await ask(body.question, principal.user, trace)
            if not isinstance(result, Answer):
                raise TypeError("ask must return Answer")
        except Exception:
            # Do not echo upstream exceptions: they may contain credentials/prompts.
            raise HTTPException(status_code=502, detail="Target pipeline failed") from None
        correlation = body.model_dump(exclude={"question", "test_scope_id", "protocol_version"})
        return {
            **app_metadata(), **correlation,
            "identity": principal.identity(),
            "answer": result.text,
            "citations": [asdict(c) for c in result.citations],
            # No automatic complete(): a returned answer proves no trace coverage.
            "trace": trace.export(pipeline_completed=True),
        }

    return router
