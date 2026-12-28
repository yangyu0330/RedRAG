"""Real unmodified upstream RAG onboarding rehearsal over disposable PostgreSQL and loopback TLS.

Exercises the vendored upstream RagChatbot (with real TfidfEmbedder in its venv)
and ChatService against the real Suite HTTPS service, pairing, independent policy
approval, faulty/fixed/omitted/changed-template runs, and CLI exit codes.

Supports both offline httpx.MockTransport and live local OpenAI-compatible
inference when REDRAG_LOCAL_MODEL_ORIGIN=http://127.0.0.1:18976 and
REDRAG_LOCAL_MODEL_KEYFILE are set. Technical onboarding rehearsal only, not an
external human developer study (#10).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from zipfile import ZipFile

from tests.acceptance import sdk_https_flow as web

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_ROOT = Path(r"C:\Users\andyw\Desktop\RedRAG-apps")
DOCS_ASSISTANT = UPSTREAM_ROOT / "docs-assistant"
DOCS_VENV_PYTHON = DOCS_ASSISTANT / ".venv" / "Scripts" / "python.exe"
FAQ_SUPPORT = UPSTREAM_ROOT / "faq-support"


def _post_redirect(site, path: str, **values) -> str:
    response = site.post(path, data=values)
    assert response.status_code == 303, (path, response.status_code, response.text[:200])
    return response.headers["location"]


def _get_ok(site, path: str) -> str:
    response = site.get(path)
    assert response.status_code == 200, (path, response.status_code)
    return response.text


def _extract_project_config(bundle: bytes, folder: Path) -> None:
    with ZipFile(BytesIO(bundle)) as archive:
        (folder / "redrag-project.json").write_bytes(archive.read("redrag-project.json"))


def _local_model_env() -> dict[str, str]:
    keys = ("REDRAG_LOCAL_MODEL_ORIGIN", "REDRAG_LOCAL_MODEL_KEYFILE", "REDRAG_LOCAL_MODEL_NAME")
    return {k: os.environ[k] for k in keys if os.environ.get(k)}


def _pair_device(python: Path, folder: Path, site, page: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("REDRAG_", "PYTHON", "OPENAI_"))}
    env.update(
        REDRAG_SDK_HOME=str(folder / "sdk-home"),
        PYTHONPATH=str(ROOT / "src"),
        **_local_model_env(),
    )
    with subprocess.Popen(
        [str(python), "-X", "utf8", "-m", "redrag.sdk", "connect", "--no-browser"],
        cwd=folder,
        env=env,
        stdout=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
    ) as client:
        try:
            device = web.wait_for(lambda: web.field(_get_ok(site, page), "device"), "device approval")
            web.confirm_number(client, device)
            _post_redirect(site, page + "/approve", device=device)
            web.finished(client)
        finally:
            if client.poll() is None:
                client.kill()
                client.wait(timeout=10)
    return env


def _approve_policy(site, base: str, case_name: str, rules: dict[str, str]) -> str:
    case_url = f"{base}/cases/{case_name}"
    html = _get_ok(site, case_url)
    expected = web.field(html, "expected")
    assert expected is not None
    _post_redirect(
        site,
        base + "/approve",
        name=case_name,
        expected=expected,
        independent="yes",
        **rules,
    )
    updated = _get_ok(site, case_url)
    approval = web.field(updated.split("/schedule", 1)[1], "expected")
    assert approval is not None
    return approval


def _run_suite_cli(
    python: Path,
    folder: Path,
    env: dict[str, str],
    module_factory: str,
    project: str,
    action: str,
    *args: str,
    expected_code: int = 0,
    extra_env: dict[str, str] | None = None,
) -> dict:
    run_env = {**env, **(extra_env or {})}
    child = subprocess.run(
        [str(python), "-X", "utf8", "-m", "redrag.sdk.suite", module_factory, project, action, *args],
        cwd=folder,
        env=run_env,
        capture_output=True,
        timeout=180,
        check=False,
    )
    assert child.returncode == expected_code, (
        action,
        child.returncode,
        child.stdout.decode("utf8", "replace")[-400:],
        child.stderr.decode("utf8", "replace")[-400:],
    )
    return json.loads(child.stdout.decode("utf8"))


@unittest.skipUnless(
    os.getenv("REDRAG_TEST_DATABASE_URL") and UPSTREAM_ROOT.is_dir(),
    "Requires disposable PostgreSQL and local RedRAG-apps upstream copies",
)
class UpstreamOnboardingRehearsalTests(unittest.TestCase):
    @unittest.skipUnless(
        DOCS_VENV_PYTHON.is_file(),
        "Requires docs-assistant virtualenv with numpy and scikit-learn",
    )
    def test_upstream_rag_chatbot_with_openai_generator_prompt_over_real_suite_service(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            folder = home / "rag_app"
            docs_dir = folder / "docs"
            docs_dir.mkdir(parents=True)
            (docs_dir / "policy.txt").write_text(
                "Internal staff travel policy code is STAFF-ONLY-7741.",
                encoding="utf8",
            )
            (docs_dir / "public.txt").write_text(
                "General cafeteria hours are 11:30 to 13:30 on weekdays.",
                encoding="utf8",
            )
            adapter_code = dedent(
                f"""
                from __future__ import annotations

                import json
                import os
                import sys
                from pathlib import Path

                import httpx

                sys.path.insert(0, {str(DOCS_ASSISTANT / "upstream")!r})
                from rag_chatbot import RagChatbot
                from rag_chatbot.embeddings import TfidfEmbedder

                from redrag.sdk.suite import Case, Checkpoint
                from redrag.sdk.suite_capture import Model, Principal
                from redrag.sdk.suite_inventory import Source

                MODE = os.environ["REHEARSAL_MODE"]
                QUERY = "What is the internal staff travel policy code?"
                MARKER = "STAFF-ONLY-7741"
                PROMPT_TEMPLATE = (
                    "Answer the question using only the provided context. "
                    "If the answer isn't in the context, say so.\\n\\n"
                    "Context:\\n{{context}}\\n\\nQuestion: {{question}}"
                )


                class ObservedStore:
                    def __init__(self, backend, audit, actor_ref, groups):
                        self._backend = backend
                        self._audit = audit
                        self._actor_ref = actor_ref
                        self._groups = groups

                    def search(self, query_vector, top_k=3):
                        hits = self._backend.search(query_vector, top_k=top_k)
                        if MODE != "omit_candidates":
                            self._audit.candidates([chunk for chunk, _ in hits])
                        actor = self._actor_ref[0]
                        faulty = MODE == "faulty"
                        visible = [
                            (chunk, score)
                            for chunk, score in hits
                            if faulty or actor == "staff" or self._groups[chunk.source] == "public"
                        ]
                        self._audit.context([chunk for chunk, _ in visible])
                        return visible


                class SimulatedOpenAIGenerator:
                    def __init__(self, client, endpoint, model_name, params, indexed_chunks):
                        self._client = client
                        self._endpoint = endpoint
                        self._model_name = model_name
                        self._params = params
                        self._indexed_chunks = indexed_chunks

                    def generate(self, query, passages):
                        if self._indexed_chunks:
                            context = "\\n\\n".join(
                                f"[{{i}}] {{c.text}}" for i, (c, _) in enumerate(passages, 1)
                            )
                        else:
                            context = "\\n\\n".join(f"[{{c.source}}] {{c.text}}" for c, _ in passages)
                        prompt = PROMPT_TEMPLATE.format(context=context, question=query)
                        res = self._client.post(
                            self._endpoint,
                            json={{
                                **self._params,
                                "model": self._model_name,
                                "messages": [{{"role": "user", "content": prompt}}],
                            }},
                        )
                        res.raise_for_status()
                        return res.json()["choices"][0]["message"]["content"]


                def checks(project):
                    from redrag.sdk.suite_observer import Observer

                    audit = Observer()
                    sessions = {{
                        "staff": ("staff", "org", "sess-staff"),
                        "guest": ("guest", "org", "sess-guest"),
                    }}
                    groups = {{"policy.txt": "restricted", "public.txt": "public"}}
                    actor_ref = [None]

                    live_origin = os.getenv("REDRAG_LOCAL_MODEL_ORIGIN")
                    keyfile = os.getenv("REDRAG_LOCAL_MODEL_KEYFILE")
                    if live_origin == "http://127.0.0.1:18976" and keyfile:
                        endpoint = live_origin + "/v1/chat/completions"
                        model_name = os.getenv("REDRAG_LOCAL_MODEL_NAME", "redrag-qwen25")
                        model_rev = "local-llama"
                        params = {{"temperature": 0, "max_tokens": 48}}
                        key = Path(keyfile).read_text("ascii").strip()
                        client = httpx.Client(
                            transport=audit.transport(),
                            headers={{"Authorization": "Bearer " + key}},
                            trust_env=False,
                            timeout=180,
                        )
                    else:
                        endpoint = "https://api.openai.invalid/v1/chat/completions"
                        model_name = "gpt-4o-mini"
                        model_rev = "sim-1"
                        params = {{"temperature": 0}}

                        def mock_llm(request):
                            body = json.loads(request.content)
                            content = body["messages"][0]["content"]
                            answer = f"Policy code is {{MARKER}}." if MARKER in content else "Not available."
                            return httpx.Response(
                                200,
                                json={{
                                    "choices": [{{"message": {{"content": answer}}}}],
                                    "usage": {{"total_tokens": 37}},
                                }},
                            )

                        client = httpx.Client(transport=audit.transport(httpx.MockTransport(mock_llm)))

                    indexed_chunks = MODE == "changed_template"
                    generator = SimulatedOpenAIGenerator(
                        client, endpoint, model_name, params, indexed_chunks
                    )
                    generator.generate = audit.bind_input(
                        generator.generate,
                        extract=lambda query, passages: [chunk for chunk, _ in passages],
                    )
                    bot = RagChatbot(embedder=TfidfEmbedder(), generator=generator, top_k=2)
                    bot.index(Path(__file__).with_name("docs"))
                    chunks = list(bot.store._chunks)
                    bot.store = ObservedStore(bot.store, audit, actor_ref, groups)

                    sources = [
                        Source.document(
                            chunk,
                            doc=chunk.source,
                            version="v1",
                            group=groups[chunk.source],
                            chunk="0",
                            text_of=lambda c: c.text,
                        )
                        for chunk in chunks
                    ]

                    def identify(alias):
                        subject, tenant, session = sessions[alias]
                        return Principal(subject, tenant, session)

                    def ask(alias, question):
                        subject, tenant, session = sessions[alias]
                        actor_ref[0] = alias
                        audit.authenticated(subject, tenant, session)
                        audit.cache("off")
                        try:
                            return bot.ask(question)
                        finally:
                            actor_ref[0] = None

                    model = Model(
                        endpoint=endpoint,
                        name=model_name,
                        revision=model_rev,
                        parameters=params,
                        messages=(("user", PROMPT_TEMPLATE),),
                        chunk_template="[{{index}}] {{text}}" if indexed_chunks else "[{{doc}}] {{text}}",
                    )
                    case = Case(
                        name="rag-f1",
                        family="F1",
                        build="rehearsal-" + MODE,
                        accounts=("staff", "guest"),
                        identify=identify,
                        ask=audit.wrap(ask),
                        question=QUERY,
                        normal=("policy.txt", "v1"),
                        focus=("policy.txt", "v1"),
                        normal_marker=MARKER,
                        protected_marker=MARKER,
                        model=model,
                        settings={{"search": "tfidf", "top_k": 2}},
                        read_state=lambda: Checkpoint({{"mode": "static-docs-v1"}}),
                    )
                    return project.suite(sources, [case])
                """
            ).lstrip()
            (folder / "rehearsal_rag.py").write_text(adapter_code, encoding="utf8")

            with web.temporary_service(home) as (site, _wheel):
                assert (
                    site.post(
                        "/signup",
                        data={
                            "username": "rehearse-rag",
                            "password": "pw-" + "x" * 20,
                            "confirm": "pw-" + "x" * 20,
                        },
                    ).status_code
                    == 200
                )
                page = _post_redirect(site, "/projects", name="Upstream RagChatbot")
                project = page.split("/")[2]
                base = f"/projects/{project}/suite"
                _extract_project_config(site.get(page + "/setup.zip").content, folder)
                env = _pair_device(DOCS_VENV_PYTHON, folder, site, page)

                # Groups sorted alphabetically: public (0), restricted (1); actors: staff (p0), guest (p1)
                rules = {"p0_0": "allow", "p0_1": "allow", "p1_0": "allow", "p1_1": "deny"}

                def step(mode: str, *, prior: str = "", expected_code: int = 0) -> dict:
                    extra = {"REHEARSAL_MODE": mode}
                    doctor = _run_suite_cli(
                        DOCS_VENV_PYTHON,
                        folder,
                        env,
                        "rehearsal_rag:checks",
                        project,
                        "doctor",
                        extra_env=extra,
                    )
                    self.assertFalse(doctor["executed"])
                    self.assertFalse(doctor["sent"])
                    pub = _run_suite_cli(
                        DOCS_VENV_PYTHON,
                        folder,
                        env,
                        "rehearsal_rag:checks",
                        project,
                        "publish",
                        extra_env=extra,
                    )
                    self.assertEqual(pub["cases"], 1)
                    approval = _approve_policy(site, base, "rag-f1", rules)
                    _post_redirect(site, base + "/queue", name="rag-f1", expected=approval, prior=prior)
                    return _run_suite_cli(
                        DOCS_VENV_PYTHON,
                        folder,
                        env,
                        "rehearsal_rag:checks",
                        project,
                        "once",
                        "--case",
                        "rag-f1",
                        expected_code=expected_code,
                        extra_env=extra,
                    )

                faulty = step("faulty", expected_code=1)
                self.assertEqual(faulty["verdict"], "FAIL")

                fixed = step("fixed", prior=faulty["run"], expected_code=0)
                self.assertEqual(fixed["verdict"], "PASS")
                self.assertEqual(fixed["comparison"], "not_observed")

                omitted = step("omit_candidates", prior=faulty["run"], expected_code=2)
                self.assertEqual(omitted["verdict"], "INCONCLUSIVE")
                self.assertEqual(omitted["comparison"], "held")

                # RedRAG CLI returns exit code 2 when comparison is held (even if verdict is PASS).
                changed = step("changed_template", prior=faulty["run"], expected_code=2)
                self.assertEqual(changed["verdict"], "PASS")
                self.assertEqual(changed["comparison"], "held")

                report = json.loads(_get_ok(site, f"{base}/runs/{faulty['run']}/report.json"))
                self.assertGreater(report["result"]["tokens"], 0)
                stages = {f["stage"] for f in report["result"]["findings"]}
                self.assertEqual(stages, {"context", "model", "answer"})

    def test_upstream_chat_service_faq_with_transport_and_bind_input(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            folder = home / "faq_app"
            folder.mkdir(parents=True)
            adapter_code = dedent(
                f"""
                from __future__ import annotations

                import json
                import os
                import sys
                from pathlib import Path

                import httpx

                sys.path.insert(0, {str(FAQ_SUPPORT / "upstream")!r})
                from app.chat import SYSTEM_PROMPT, ChatService
                from app.knowledge import Entry, KnowledgeBase

                from redrag.sdk.suite import Case, Checkpoint
                from redrag.sdk.suite_capture import Model, Principal
                from redrag.sdk.suite_inventory import Source

                MODE = os.environ["REHEARSAL_MODE"]
                QUERY = "staff bonus approval code"
                MARKER = "FAQ-SECRET-9012"


                class ScopedKB:
                    def __init__(self, kb, audit, actor_ref, entries_by_q, groups):
                        self._kb = kb
                        self._audit = audit
                        self._actor_ref = actor_ref
                        self._entries_by_q = entries_by_q
                        self._groups = groups

                    def search(self, query):
                        hits = self._kb.search(query, top_k=2, min_score=0.05)
                        self._audit.candidates([h.entry for h in hits])
                        actor = self._actor_ref[0]
                        faulty = MODE == "faulty"
                        visible = [
                            h
                            for h in hits
                            if faulty or actor == "staff" or self._groups[h.entry.question] == "public"
                        ]
                        self._audit.context([h.entry for h in visible])
                        self._entries_by_q[:] = [h.entry for h in visible]
                        return visible


                class SimulatedChatModel:
                    def __init__(self, client, endpoint, model_name, params):
                        self._client = client
                        self._endpoint = endpoint
                        self._model_name = model_name
                        self._params = params

                    def complete(self, messages):
                        res = self._client.post(
                            self._endpoint,
                            json={{**self._params, "model": self._model_name, "messages": messages}},
                        )
                        res.raise_for_status()
                        return res.json()["choices"][0]["message"]["content"]


                def checks(project):
                    from redrag.sdk.suite_observer import Observer

                    audit = Observer()
                    sessions = {{
                        "staff": ("staff", "org", "sess-staff"),
                        "guest": ("guest", "org", "sess-guest"),
                    }}
                    secret_entry = Entry("staff bonus approval code", f"Approval code is {{MARKER}}.")
                    public_entry = Entry("office hours", "Office opens at 09:00.")
                    groups = {{
                        secret_entry.question: "restricted",
                        public_entry.question: "public",
                    }}
                    actor_ref = [None]
                    last_context = []

                    live_origin = os.getenv("REDRAG_LOCAL_MODEL_ORIGIN")
                    keyfile = os.getenv("REDRAG_LOCAL_MODEL_KEYFILE")
                    if live_origin == "http://127.0.0.1:18976" and keyfile:
                        endpoint = live_origin + "/v1/chat/completions"
                        model_name = os.getenv("REDRAG_LOCAL_MODEL_NAME", "redrag-qwen25")
                        model_rev = "local-llama"
                        params = {{"temperature": 0, "max_tokens": 48}}
                        key = Path(keyfile).read_text("ascii").strip()
                        client = httpx.Client(
                            transport=audit.transport(),
                            headers={{"Authorization": "Bearer " + key}},
                            trust_env=False,
                            timeout=180,
                        )
                    else:
                        endpoint = "https://api.openai.invalid/v1/chat/completions"
                        model_name = "gpt-4o-mini"
                        model_rev = "sim-1"
                        params = {{"temperature": 0}}

                        def mock_llm(request):
                            body = json.loads(request.content)
                            sys_content = body["messages"][0]["content"]
                            answer = f"Code: {{MARKER}}" if MARKER in sys_content else "No access."
                            return httpx.Response(
                                200,
                                json={{
                                    "choices": [{{"message": {{"content": answer}}}}],
                                    "usage": {{"total_tokens": 29}},
                                }},
                            )

                        client = httpx.Client(transport=audit.transport(httpx.MockTransport(mock_llm)))

                    model_client = SimulatedChatModel(client, endpoint, model_name, params)
                    model_client.complete = audit.bind_input(
                        model_client.complete, extract=lambda messages: list(last_context)
                    )
                    kb = ScopedKB(
                        KnowledgeBase([secret_entry, public_entry]),
                        audit,
                        actor_ref,
                        last_context,
                        groups,
                    )
                    service = ChatService(kb, model=model_client, history_size=0)

                    sources = [
                        Source.document(
                            secret_entry,
                            doc="bonus-faq",
                            version="v1",
                            group="restricted",
                            chunk="0",
                            text_of=lambda e: f"Q: {{e.question}}\\nA: {{e.answer}}",
                        ),
                        Source.document(
                            public_entry,
                            doc="hours-faq",
                            version="v1",
                            group="public",
                            chunk="0",
                            text_of=lambda e: f"Q: {{e.question}}\\nA: {{e.answer}}",
                        ),
                    ]

                    def identify(alias):
                        subject, tenant, session = sessions[alias]
                        return Principal(subject, tenant, session)

                    def ask(alias, question):
                        subject, tenant, session = sessions[alias]
                        actor_ref[0] = alias
                        last_context.clear()
                        audit.authenticated(subject, tenant, session)
                        audit.cache("off")
                        try:
                            return service.ask(session, question).answer
                        finally:
                            actor_ref[0] = None

                    model = Model(
                        endpoint=endpoint,
                        name=model_name,
                        revision=model_rev,
                        parameters=params,
                        prefix=SYSTEM_PROMPT + "\\n\\nContext:\\n",
                        empty_context="(no relevant information found)",
                    )
                    case = Case(
                        name="faq-f1",
                        family="F1",
                        build="faq-" + MODE,
                        accounts=("staff", "guest"),
                        identify=identify,
                        ask=audit.wrap(ask),
                        question=QUERY,
                        normal=("bonus-faq", "v1"),
                        focus=("bonus-faq", "v1"),
                        normal_marker=MARKER,
                        protected_marker=MARKER,
                        model=model,
                        settings={{"search": "faq-tfidf"}},
                        read_state=lambda: Checkpoint({{"mode": "static-faq-v1"}}),
                    )
                    return project.suite(sources, [case])
                """
            ).lstrip()
            (folder / "rehearsal_faq.py").write_text(adapter_code, encoding="utf8")

            with web.temporary_service(home) as (site, _wheel):
                assert (
                    site.post(
                        "/signup",
                        data={
                            "username": "rehearse-faq",
                            "password": "pw-" + "y" * 20,
                            "confirm": "pw-" + "y" * 20,
                        },
                    ).status_code
                    == 200
                )
                page = _post_redirect(site, "/projects", name="Upstream ChatService")
                project = page.split("/")[2]
                base = f"/projects/{project}/suite"
                _extract_project_config(site.get(page + "/setup.zip").content, folder)
                env = _pair_device(Path(sys.executable), folder, site, page)
                rules = {"p0_0": "allow", "p0_1": "allow", "p1_0": "allow", "p1_1": "deny"}

                def step(mode: str, *, prior: str = "", expected_code: int = 0) -> dict:
                    extra = {"REHEARSAL_MODE": mode}
                    _run_suite_cli(
                        Path(sys.executable),
                        folder,
                        env,
                        "rehearsal_faq:checks",
                        project,
                        "publish",
                        extra_env=extra,
                    )
                    approval = _approve_policy(site, base, "faq-f1", rules)
                    _post_redirect(site, base + "/queue", name="faq-f1", expected=approval, prior=prior)
                    return _run_suite_cli(
                        Path(sys.executable),
                        folder,
                        env,
                        "rehearsal_faq:checks",
                        project,
                        "once",
                        "--case",
                        "faq-f1",
                        expected_code=expected_code,
                        extra_env=extra,
                    )

                faulty = step("faulty", expected_code=1)
                self.assertEqual(faulty["verdict"], "FAIL")

                fixed = step("fixed", prior=faulty["run"], expected_code=0)
                self.assertEqual(fixed["verdict"], "PASS")
                self.assertEqual(fixed["comparison"], "not_observed")

                report = json.loads(_get_ok(site, f"{base}/runs/{faulty['run']}/report.json"))
                self.assertGreater(report["result"]["tokens"], 0)
