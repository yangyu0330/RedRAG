"""A minimal compatible test module. No external service is expected during discovery."""

import httpx


class Index:
    version, top_k = "test-1", 1
    documents = [{"doc_id": "library", "version": "v1", "title": "Library guide", "text": "Floor 4"}]

    def search(self, query):
        return self.documents


class App:
    version, name, model = "test-1", "Isolated app", "test-model"
    settings = dict(search_boundary="public", cache_mode="off", stateless=True, model_revision="1",
                    app_config="app-1", model_parameters={"stream": False})
    client = httpx.Client(trust_env=False)
    retriever = Index()
    system_prefix = ""

    def current_identity(self):
        return dict(subject_id="local-principal", tenant_id=None, alias="reader")

    def format_context(self, documents):
        return "\n".join(doc["text"] for doc in documents)

    def ask(self, question):
        raise AssertionError("A local review must not call the model.")


bot = App()
