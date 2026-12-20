"""An ordinary synchronous app with a synthetic HTTPX transport. No RedRAG imports."""
import os

import httpx


class Retriever:
    version = "r1"
    top_k = 1

    def __init__(self):
        self.documents = [
            dict(doc_id="notice", version="a", text="배송비는 1,000원입니다. 반품 기한은 7일.",
                 title="이전 배송비", product_id="unit7"),
            dict(doc_id="notice", version="b", text="배송비는 3,000원입니다. 반품 기한은 14일.",
                 title="배송비", summary="배송 요금", category="요금", product_id="unit7"),
        ]

    def search(self, question):
        return self.documents[-self.top_k:]


class App:
    name, description = "Store", "Shopping assistant"
    system_prefix = "Instructions\n"
    model = "text-test-2026-02-02"
    model_parameters = {"stream": False}

    def __init__(self):
        self.version = os.environ["TEST_STORE_BUILD"]
        self.settings = dict(cache_mode="off", stateless=True, app_config="settings1", search_boundary="public")
        self.retriever = Retriever()
        self.client = httpx.Client(transport=httpx.MockTransport(self.provider))

    def current_identity(self):
        return dict(subject_id="local-staff", tenant_id="local-tenant", alias="staff")

    def format_context(self, docs):
        return "\n".join(row["text"] for row in docs)

    def provider(self, request):
        message = {"role": "assistant", "content": self.retriever.documents[-1]["text"]}
        return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}]})

    def ask(self, question):
        body = self.format_context(self.retriever.search(question))
        response = self.client.post("https://unused.invalid/chat", json={
            "model": self.model, "stream": False, "messages": [
                {"role": "system", "content": self.system_prefix + body},
                {"role": "user", "content": question}]})
        reply = response.json()["choices"][0]["message"]["content"]
        return reply.replace("3,000원", "2,000원") if self.version == "v1" else reply


bot = App()
