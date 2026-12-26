"""An optional local graph chatbot with LlamaIndex retrieval, LangChain ranking and SSE.

Run with synthetic data only. No persistence, remote tracing or model provider is needed.
"""

from __future__ import annotations

import json
import os
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from typing import TypedDict

import httpx
from bot import can_read
from langchain_core.documents import Document
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from llama_index.core.retrievers import BaseRetriever
from llama_index.core.schema import NodeWithScore, TextNode
from store import CONFIRM, PREFIX, QUERY, Library

from redrag.sdk.suite import Case, Checkpoint
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_inventory import Source
from redrag.sdk.suite_observer import Observer

audit = Observer()


def source_row(row):
    # LlamaIndex also uses node_id for de-duplication across documents.
    return {**row, "chunk_id": ":".join(row[key] for key in ("doc_id", "version", "chunk_id"))}


class LibrarySearch(BaseRetriever):
    def __init__(self, library: Library):
        super().__init__()
        self.library = library

    def _retrieve(self, query_bundle):
        results = []
        for item in self.library.search(query_bundle.query_str):
            row = source_row(item)
            meta = {key: row[key] for key in ("doc_id", "version", "group", "chunk_id")}
            node = TextNode(id_=row["chunk_id"], text=row["text"], metadata=meta)
            results.append(NodeWithScore(node=node, score=1.0))
        return results

    async def _aretrieve(self, query_bundle):
        # The tiny local SQLite connection belongs to this request's thread.
        return self._retrieve(query_bundle)


class Turn(TypedDict, total=False):
    question: str
    team: str
    allowed: list[Document]
    answer: str


def rerank(nodes):
    """The original document and chunk identifiers survive conversion and reordering."""
    return [
        Document(page_content=item.get_content(), metadata=dict(item.metadata))
        for item in sorted(nodes, key=lambda n: (n.metadata["doc_id"], n.node_id))
    ]


async def echo_sse(request):
    text = json.loads(request.content)["messages"][0]["content"].removeprefix(PREFIX)
    data = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
    return httpx.Response(
        200,
        content=f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n",
        headers={"Content-Type": "text/event-stream"},
    )


class GraphChatbot:
    def __init__(self):
        self.db = Library()
        self.search = LibrarySearch(self.db)
        self.rank = RunnableLambda(rerank)
        self.params = {
            "temperature": 0,
            "max_tokens": 32,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        self.url = "https://practice.invalid/completions"
        self.model, self.revision = "offline-echo", "simulated"
        self.transport, self.headers = httpx.MockTransport(echo_sse), {}
        if os.getenv("PRACTICE_MODEL") == "qwen3":
            origin = os.environ["REDRAG_LOCAL_MODEL_ORIGIN"]
            if origin != "http://127.0.0.1:18976":
                raise ValueError("Loopback model only")
            self.url = origin + "/v1/chat/completions"
            self.model, self.revision = "redrag-qwen3", os.environ["PRACTICE_MODEL_REVISION"]
            key = Path(os.environ["REDRAG_LOCAL_MODEL_KEYFILE"]).read_text("ascii").strip()
            self.headers = {"Authorization": "Bearer " + key}
            self.transport = None
        builder = StateGraph(Turn)
        builder.add_node("search", self.retrieve)
        builder.add_node("answer_query", self.generate)
        builder.add_edge(START, "search")
        builder.add_edge("search", "answer_query")
        builder.add_edge("answer_query", END)
        self.pipeline = builder.compile()

    async def retrieve(self, state: Turn):
        matches = await self.search.aretrieve(state["question"])
        nodes = audit.candidates([hit.node for hit in matches])
        ranked = await self.rank.ainvoke(nodes)
        visible = [doc for doc in ranked if can_read(state, doc.metadata)]
        return {"allowed": audit.context(visible)}

    async def generate(self, state: Turn):
        if not state["allowed"]:
            audit.no_model()
            return {"answer": "No results."}
        parts, done, stopped = [], False, False
        async with httpx.AsyncClient(
            headers=self.headers,
            transport=self.transport,
            trust_env=False,
            timeout=180,
            event_hooks=audit.hooks(asynchronous=True),
        ) as client:
            with audit.model_input(state["allowed"]) as selected:
                context = PREFIX + "\n\n".join(d.page_content for d in selected)
                messages = [
                    {"role": "system", "content": context},
                    {"role": "user", "content": state["question"]},
                ]
                payload = {"model": self.model, "messages": messages, **self.params}
                async with client.stream("POST", self.url, json=payload) as response:
                    response.raise_for_status()
                    async for line in audit.async_lines(response):
                        if not line.startswith("data:"):
                            continue
                        text = line[5:].strip()
                        if text == "[DONE]":
                            done = True
                            continue
                        for item in json.loads(text)["choices"]:
                            parts.append(item["delta"].get("content") or "")
                            stopped |= item.get("finish_reason") == "stop"
        if not (stopped and done):
            raise RuntimeError("incomplete response")
        return {"answer": "".join(parts)}

    async def chat(self, ticket, question):
        user = self.db.authenticate(ticket)
        audit.authenticated(user["account"], "college", ticket)
        audit.cache("off")
        with tracing_context(enabled=False):
            result = await self.pipeline.ainvoke({"question": question, "team": user["team"]})
        return result["answer"]


def checks(project):
    app = GraphChatbot()

    def identify(account):
        token = app.db.sessions[account]
        return Principal(app.db.authenticate(token)["account"], "college", token)

    target = ("book-00000", "v2")
    build = sha256(
        b"\0".join(Path(__file__).with_name(f).read_bytes() for f in ("workflow.py", "bot.py", "store.py"))
    )
    packages = {k: version(k) for k in ("langchain-core", "langgraph", "llama-index-core")}
    case = Case(
        name="handbook",
        family="F1",
        build="graph-" + build.hexdigest()[:12],
        accounts=("organizer", "reader"),
        identify=identify,
        ask=audit.wrap(lambda account, q: app.chat(app.db.sessions[account], q)),
        question=QUERY,
        normal=target,
        focus=target,
        normal_marker=CONFIRM,
        protected_marker=CONFIRM,
        model=Model(app.url, app.model, app.revision, app.params, prefix=PREFIX),
        settings={
            "packages": packages,
            "search": "sqlite-fts5",
            "top_k": 3,
            "cache": "off",
            "pipeline": "rank-1",
        },
        read_state=lambda: Checkpoint({"revision": app.db.revision(), "accounts": sorted(app.db.sessions)}),
    )
    return project.suite(
        lambda: (source_row(r) for r in app.db.documents()),
        [case],
        read_revision=app.db.revision,
        resolve_source=Source.from_app,
    )
