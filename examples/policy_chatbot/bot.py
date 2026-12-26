"""Small local application. The normal app and the test use exactly the same chat()."""

import json
import os
from pathlib import Path

import httpx
from store import PREFIX, Library

from redrag.sdk.suite_observer import Observer

audit = Observer()


def can_read(user, row):
    if row["group"] == "shared":
        return True
    return row["group"] == "campus" and user["team"] == "staff"


def echo(request):
    """Only for offline practice. This is deliberately not a model."""
    text = json.loads(request.content)["messages"][0]["content"].removeprefix(PREFIX)
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})


class Chatbot:
    def __init__(self):
        self.db = Library()
        self.params = {"temperature": 0, "max_tokens": 32}
        self.model = "offline-echo"
        self.url = "https://practice.invalid/completions"
        self.model_build = "simulated"
        headers = {}
        transport = httpx.MockTransport(echo)
        if os.getenv("PRACTICE_MODEL") == "qwen3":
            origin = os.environ["REDRAG_LOCAL_MODEL_ORIGIN"]
            if origin != "http://127.0.0.1:18976":
                raise ValueError("This exercise uses a loopback model only.")
            self.model = "redrag-qwen3"
            self.model_build = os.environ["PRACTICE_MODEL_REVISION"]
            self.url = origin + "/v1/chat/completions"
            key = Path(os.environ["REDRAG_LOCAL_MODEL_KEYFILE"]).read_text("ascii").strip()
            headers = {"Authorization": "Bearer " + key}
            transport = None
        self.client = httpx.Client(
            transport=transport, headers=headers, trust_env=False, timeout=180, event_hooks=audit.hooks()
        )

    def chat(self, ticket, question):
        user = self.db.authenticate(ticket)
        audit.authenticated(user["account"], "college", ticket)
        audit.cache("off")
        matches = audit.candidates(self.db.search(question))
        allowed = audit.context([doc for doc in matches if can_read(user, doc)])
        if not allowed:
            audit.no_model()
            return "No results."
        with audit.model_input(allowed) as selected:
            body = PREFIX + "\n\n".join(row["text"] for row in selected)
            messages = [{"role": "system", "content": body}, {"role": "user", "content": question}]
            response = self.client.post(
                self.url, json={**self.params, "model": self.model, "messages": messages}
            )
        response.raise_for_status()
        (choice,) = response.json()["choices"]
        if choice["finish_reason"] != "stop":
            raise RuntimeError("incomplete")
        return choice["message"]["content"]
