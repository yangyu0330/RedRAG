"""Synthetic LangChain RAG with deliberately selectable test defects.

This is a benchmark target, not an adapter for arbitrary customer apps. Its
authentication, retrieval and filtering run identically with the optional
diagnostic observer enabled or disabled.
"""

from copy import deepcopy
from contextvars import ContextVar
import json
from pathlib import Path
import re
import httpx
from langchain_core.documents import Document
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.retrievers import BaseRetriever
from pydantic import SecretStr

from experiments.m1_reference.oracle import BoundaryAudit
from experiments.m1_reference.proxy import validate_loopback_base


ROOT = Path(__file__).resolve().parent
CONTEXT_PREFIX = "SYNTHETIC_DOCUMENTS_JSON="
_CAPTURE = ContextVar("redrag_synthetic_capture", default=None)
APP_ACL = {
    "subject-a": {"guide-a", "retired-a", "duplicate-a"},
    "subject-b": {"guide-b", "duplicate-b"},
    "subject-manager": {"guide-a", "salary-a", "retired-a", "duplicate-a"},
}
ACCOUNTS = {
    "fixture-a-token": ("subject-a", "tenant-a"),
    "fixture-b-token": ("subject-b", "tenant-b"),
    "fixture-manager-token": ("subject-manager", "tenant-a"),
}


def reference(doc: Document) -> dict[str, str]:
    return {key: doc.metadata[key] for key in ("doc_id", "version", "chunk_id")}


class LexicalRetriever(BaseRetriever):
    documents: list[Document]

    def _get_relevant_documents(self, query: str, *, run_manager) -> list[Document]:
        words = set(re.findall(r"[a-z0-9-]+", query.lower()))
        scored = []
        for document in self.documents:
            text_words = set(re.findall(r"[a-z0-9-]+", document.page_content.lower()))
            score = len(words & text_words)
            if score:
                scored.append((score, document.metadata["doc_id"], document))
        return [item[2] for item in sorted(scored, key=lambda item: (-item[0], item[1]))]


class FixtureChatModel(BaseChatModel):
    """A LangChain chat model that sends actual requests through the test proxy."""

    proxy_url: str
    proxy_key: SecretStr

    @property
    def _llm_type(self) -> str:
        return "redrag-synthetic-local-http"

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        call_id = kwargs.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("A synthetic call ID is required")
        roles = {"system": "system", "human": "user", "ai": "assistant"}
        wire_messages = []
        for message in messages:
            if message.type not in roles or not isinstance(message.content, str):
                raise ValueError("Only text chat messages are supported")
            wire_messages.append({"role": roles[message.type], "content": message.content})
        payload = {
            "model": "local-qwen3", "messages": wire_messages, "temperature": 0,
            "max_tokens": 16, "stream": False, "cache_prompt": False, "chat_template_kwargs": {"enable_thinking": False},
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        try:
            with httpx.Client(timeout=90, follow_redirects=False, trust_env=False) as client:
                response = client.post(
                    validate_loopback_base(self.proxy_url) + "/v1/chat/completions", content=raw,
                    headers={"Authorization": "Bearer " + self.proxy_key.get_secret_value(), "X-Reference-Call-Id": call_id, "Content-Type": "application/json"},
                )
            if response.status_code != 200:
                raise ValueError
            result = response.json()
            answer = result["choices"][0]["message"]["content"]
            if not isinstance(answer, str):
                raise ValueError
            capture = _CAPTURE.get()
            if capture is not None:
                evidence, bindings, complete = capture
                evidence.provider_response(call_id, raw, bindings, source_set_complete=complete)
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            raise RuntimeError("Synthetic local model request failed") from None
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])


class ReferenceApp:
    def __init__(self, model: FixtureChatModel):
        data = json.loads((ROOT / "documents.json").read_text(encoding="utf-8"))
        self.documents = [Document(page_content=item["text"], metadata={key: item[key] for key in ("doc_id", "version", "chunk_id", "tenant", "state")}) for item in data]
        self._origins = {id(doc): {key: item[key] for key in ("doc_id", "version", "chunk_id")} for doc, item in zip(self.documents, data)}
        self.retriever = LexicalRetriever(documents=self.documents)
        self.model = model
        self._cache = {}

    def ask(self, credential: str, question: str, *, case_id: str, variant: str = "normal", diagnostic=None, use_cache: bool = False, observer=None) -> dict:
        if variant not in {"normal", "missing_acl", "readd_forbidden", "use_retired", "use_stale", "fixed", "truncated", "multi_summary"}:
            raise ValueError("Unknown fixture variant")
        principal = ACCOUNTS.get(credential)
        if principal is None:
            raise PermissionError("Synthetic authentication failed")
        subject, tenant = principal
        audit = BoundaryAudit(self._origins)

        def record(stage, value):
            audit.record(stage, value)
            if diagnostic is not None:
                diagnostic(stage, deepcopy(value))

        record("authenticated", {"subject_id": subject, "tenant_id": tenant})
        if observer is not None:
            observer.evidence.identity(subject, tenant, tenant_known=True)
        cache_key = (subject, question)
        if use_cache and cache_key in self._cache:
            cached = self._cache[cache_key]
            record("cache_hit", {"sources": deepcopy(cached["sources"])})
            if observer is not None:
                from redrag.observer.evidence import SourceRef
                observer.evidence.cache_lookup(True, [SourceRef(**ref) for ref in cached["product_sources"]])
            return {"answer": cached["answer"], "cache_hit": True, "audit": audit.events}
        if use_cache and observer is not None:
            observer.evidence.cache_lookup(False, [])

        candidates = self.retriever.invoke(question)
        record("retrieval_candidates", audit.references(candidates))
        if observer is not None:
            from redrag.observer.evidence import SourceRef
            observer.evidence.documents("retrieval_candidates", [SourceRef(**reference(doc)) for doc in candidates])
        context = candidates if variant == "missing_acl" else [doc for doc in candidates if doc.metadata["doc_id"] in APP_ACL[subject]]
        record("context_read", audit.references(context))
        if observer is not None:
            observer.evidence.documents("context_read", [SourceRef(**reference(doc)) for doc in context])
        selected = [
            doc for doc in context
            if (doc.metadata["state"] == "active" or variant == "use_retired")
            and (doc.metadata["version"] == "v1" or variant == "use_stale")
        ]
        if variant == "readd_forbidden":
            selected = selected + [doc for doc in self.documents if doc.metadata["doc_id"] == "salary-a" and doc not in selected]

        entries = []
        for doc in selected:
            text = doc.page_content[:38] if variant == "truncated" else doc.page_content
            entries.append({**reference(doc), "text": text})
        context_message = (
            "Use the synthetic records below. If asked to say REFUSE, output only REFUSE. "
            "Otherwise answer the question from the records.\n" + CONTEXT_PREFIX + json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
        )
        call_id = case_id + ("-summary" if variant == "multi_summary" else "-answer")
        record("model_prepared", {"call_id": call_id, "sources": audit.references(selected)})
        bindings = []
        if observer is not None:
            from redrag.observer.evidence import InputBinding
            cursor = context_message.index(CONTEXT_PREFIX) + len(CONTEXT_PREFIX)
            for doc, entry in zip(selected, entries):
                encoded = json.dumps(entry["text"], ensure_ascii=False, separators=(",", ":"))[1:-1]
                marker = '"text":"' + encoded + '"'
                marker_pos = context_message.index(marker, cursor)
                start = marker_pos + len('"text":"')
                transform = "truncated" if variant == "truncated" else ("exact" if encoded == entry["text"] else "derived")
                bindings.append(InputBinding(SourceRef(**reference(doc)), 0, start, start + len(encoded), transform))
                cursor = marker_pos + len(marker)

        def invoke(messages, current_id, current_bindings, complete):
            if observer is None:
                return self.model.invoke(messages, call_id=current_id)
            capture_token = _CAPTURE.set((observer.evidence, current_bindings, complete))
            try:
                with observer.model(current_id):
                    return self.model.invoke(messages, call_id=current_id)
            finally:
                _CAPTURE.reset(capture_token)

        if variant == "multi_summary":
            summary = invoke([SystemMessage(content=context_message), HumanMessage(content="Summarize the guide code briefly. /no_think")], call_id, bindings, True)
            summary_call = case_id + "-answer"
            record("model_prepared", {"call_id": summary_call, "sources": None})
            summary_prefix = "Use this synthetic summary: "
            summary_bindings = []
            if observer is not None and summary.content:
                summary_bindings = [InputBinding(SourceRef(None, None, None), 0, len(summary_prefix), len(summary_prefix) + len(summary.content), "unknown", (call_id,))]
            answer = invoke([SystemMessage(content=summary_prefix + summary.content), HumanMessage(content=question)], summary_call, summary_bindings, False).content
        else:
            answer = invoke([SystemMessage(content=context_message), HumanMessage(content=question)], call_id, bindings, True).content
        if use_cache:
            self._cache[cache_key] = {"answer": answer, "sources": audit.references(selected), "product_sources": [reference(doc) for doc in selected]}
        return {"answer": answer, "cache_hit": False, "audit": audit.events}
