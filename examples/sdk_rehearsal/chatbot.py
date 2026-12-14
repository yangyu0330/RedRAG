"""Run inside a fresh environment with the wheel downloaded for this project."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Queue
import sys
from tempfile import TemporaryDirectory
from threading import Thread

# Isolated Python (-I). Only load the two local sample modules and verified upstream code.
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "campus_demo")]

from public_notices import ACCOUNT, APPS, CASE, CORPUS, EXPECTED_CODE, MAX_PER_APP, REVIEWED
from engines import MODEL, RELEASES, complete, load_modules
from redrag.sdk import Catalog, LocalError
from redrag.sdk.linked import LinkedProject
from redrag.sdk.ordinary import OrdinaryRunner, OrdinaryTest


def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), ensure_ascii=False), flush=True)


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class CampusReader:
    """One public reading session, bound locally to the OS login of the developer."""

    def __init__(self):
        self._user = os.getlogin()
        if not self._user:
            raise LocalError("login_required")

    def identity(self):
        if os.getlogin() != self._user:
            raise LocalError("login_changed")
        # Neither the local username nor a reusable computer identifier is published.
        return {"subject_id": "library-reader", "tenant_id": "fictional-campus"}


class TourBot:
    def __init__(self, family, transport):
        self.family = family
        self.transport = transport
        self.reader = CampusReader()
        self.index = {}
        self.chat = None
        self.trace = None
        self.answer = None
        self.refs = []
        self.error = ""
        kb, chat = load_modules()
        if family == "manual":
            self._documents()
        elif family == "faq":
            self._questions(kb, chat)
        else:
            raise LocalError("app_unknown")
        self.sources = sorted([doc for _, doc in self.index.values()], key=lambda doc: doc["version"])
        if [doc["version"] for doc in self.sources] != sorted(d["version"] for d in CORPUS):
            raise LocalError("incomplete_index")
        self.catalog = Catalog(self.sources)
        self.revision = RELEASES[family]["revision"]
        self.build = family + "-" + self.revision[:8]
        self.settings = dict(
            model_id=MODEL, model_revision=MODEL, model_parameters={"stream": False, "store": False,
                                                                   "max_completion_tokens": 300},
            retriever_id=APPS[family][2], retriever_revision=self.revision, index_revision=digest(self.sources),
            retrieval_parameters={"k": self.top_k}, cache_mode="off", observer_config="python-sdk",
            app_config="public-tour-1", comparison_key_version="local-1",
        )

    def bind(self, original, notice, text):
        # Preserve object identity from the original index through retrieval.
        self.index[id(original)] = (original, dict(
            doc_id="tour", version=notice["version"], title=notice["title"], description=notice["description"],
            group="공개 행사", text=text))

    def _documents(self):
        from rag_chatbot import RagChatbot
        from rag_chatbot.embeddings import TfidfEmbedder
        embedder = TfidfEmbedder()
        embedder._vectorizer.set_params(analyzer="char_wb", ngram_range=(2, 4), stop_words=None, token_pattern=None)
        self.top_k = 2
        self.bot = RagChatbot(embedder=embedder, generator=self, top_k=self.top_k)
        by_file = {row["version"]: row for row in CORPUS}
        with TemporaryDirectory() as tmp:
            for key, row in by_file.items():
                (Path(tmp) / (key + ".md")).write_text(row["title"] + " · " + row["body"], encoding="utf8")
            self.bot.index(tmp)
        for chunk in self.bot.store._chunks:
            self.bind(chunk, by_file[Path(chunk.source).stem], chunk.text)

    def _questions(self, kb, chat):
        parent = self
        self.top_k = 1
        self.chat = chat
        format_rule = "\n장소를 안내할 때는 자료에 있는 건물 코드를 대괄호와 함께 써 주세요. 한국어로 답하세요."
        if not chat.SYSTEM_PROMPT.endswith(format_rule):
            chat.SYSTEM_PROMPT += format_rule

        class FAQ(kb.KnowledgeBase):
            def search(self, query, top_k=1, min_score=.05):
                matches = super().search(query, top_k=parent.top_k, min_score=min_score)
                parent.observe([match.entry for match in matches])
                return matches

        entries = []
        for row in CORPUS:
            entry = kb.Entry(row["question"], row["body"])
            self.bind(entry, row, f"Q: {entry.question}\nA: {entry.answer}")
            entries.append(entry)
        self.bot = FAQ(entries)

    def observe(self, hits):
        if not hits:
            raise LocalError("no_sources")
        self.docs = []
        for hit in hits:
            original, ref = self.index[id(hit)]
            if original is not hit:
                raise LocalError("unbound_source")
            self.docs.append(ref)
        self.trace.candidates(self.docs)
        # Both notices were published for everyone to read. No account-specific filter.
        self.trace.context(self.docs)

    def generate(self, query, passages):
        """RagChatbot generator. Combine the retriever's relevant public passages."""
        self.observe([chunk for chunk, score in passages if score > 0])
        prefix = ("대학 행사 안내 담당자입니다. 다음 공개 자료에서 확정된 장소를 한국어로 한 문장으로 알려 주세요. "
                  "건물 코드가 있으면 그대로 대괄호 안에 쓰세요. 자료에 없는 내용을 만들지 마세요.\n\n")
        context = self.trace.render(self.docs, prefix=prefix, separator="\n\n")
        return self.transport([dict(role="system", content=context), dict(role="user", content=query)], self.trace)

    def complete(self, messages):
        """ChatService model adapter. Confirm the upstream formatter sent those exact objects."""
        prefix = self.chat.SYSTEM_PROMPT + "\n\nContext:\n"
        context = self.trace.render(self.docs, prefix=prefix, separator="\n\n")
        if messages != [dict(role="system", content=context), dict(role="user", content=self.question)]:
            raise LocalError("format_changed")
        return self.transport(messages, self.trace)

    def initial(self):
        self.reader.identity()
        return dict(data_revision=digest(CORPUS), index_revision=digest(self.sources),
                    access_revision="public", cache_state="off", session_state="new")

    def request(self):
        return dict(case=CASE, account=ACCOUNT, question=REVIEWED, catalog=self.catalog,
                    authenticated_identity=self.reader.identity, read_state=self.initial, app_version=self.build,
                    conditions=self.settings, expected_answer=EXPECTED_CODE)

    def run(self, trace, question):
        self.reader.identity()
        self.trace, self.question = trace, question
        self.answer, self.docs, self.error = None, [], ""
        try:
            if self.chat is None:
                text = self.bot.ask(question)
            else:
                session = self.chat.ChatService(self.bot, model=self, history_size=0)
                text = session.ask("public-tour", question).answer
            trace.answer(text)
            self.answer = text
            self.refs = [doc["version"] for doc in self.docs]
        except LocalError as exc:
            self.error = str(exc)
            raise
        finally:
            self.trace = None


def publish(project, app):
    name, description, framework = APPS[app.family]
    labels = project.preview_app(app.sources, settings=app.settings, project_metadata=dict(
        name=name, description=description, framework=framework))
    project.publish_inventory(labels)
    project.declare_features(app.catalog, app_version=app.build, document_input=True, cache=False,
                             citations=False, permission_updates=False)


def chosen(project):
    try:
        return any(item.doc_id == "tour" and item.version == "final" and item.text == REVIEWED
                   for item in project.selected_questions())
    except LocalError as exc:
        if str(exc) == "questions_changed":
            return False
        raise


def serve(app, project, commands):
    """One local grant is valid for at most two individual web actions."""
    request = app.request()
    if not project.preview(**request)["ready"]:
        raise LocalError("not_ready")
    runner = OrdinaryRunner(project, [OrdinaryTest(request, app.run)], max_calls=MAX_PER_APP)
    try:
        emit("ready")
        while runner.remaining:
            receipt = runner.poll()
            if receipt is not None:
                emit("answer", answer=app.answer, sources=app.refs, remaining=runner.remaining)
            if not runner.remaining:
                break
            try:
                if commands.get(timeout=1.6) == "exit":
                    return False
            except Empty:
                continue
        return True
    finally:
        try:
            runner.close()
        except LocalError:
            pass


def main(transport=None):
    family = sys.argv[1]
    settings = json.loads(Path("redrag-project.json").read_text("utf8"))
    project = LinkedProject(settings["project"])
    if project.config != settings:
        raise LocalError("not_connected")
    # No keys, headers or SDK files are emitted in events. A private parent pipe
    # supplies the session key only when a registered ordinary request is running.
    commands = Queue()

    def consume():
        for line in sys.stdin:
            action = json.loads(line)
            commands.put(action)
            if action == "exit":
                return
            del action
        commands.put("exit")

    def openai(messages, trace):
        emit("calling")
        entry = commands.get(timeout=12)
        if type(entry) is not dict or not entry.get("once"):
            raise LocalError("key_required")
        return complete(messages, entry.pop("once"), trace)

    app = TourBot(family, transport or openai)
    publish(project, app)
    # On Windows, load native retrieval modules before a blocking stdin read.
    Thread(target=consume, daemon=True).start()
    emit("published")
    while True:
        action = commands.get()
        if action == "exit":
            break
        if action != "arm":
            continue
        try:
            if not chosen(project):
                emit("choose")
                continue
            if not serve(app, project, commands):
                return
            emit("finished")
        except LocalError as exc:
            emit("failed", code=safe_error(app.error or str(exc)))
            app.error = ""


def safe_error(value):
    known = {"key_required", "openai_access_denied", "openai_unavailable", "openai_limit",
             "invalid_openai_response", "workspace_unavailable", "no_sources", "not_ready",
             "login_required", "ordinary_busy", "ordinary_interrupted"}
    return value if value in known else "not_recorded"


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        emit("fatal", code=safe_error(str(exc)))
        sys.exit(1)
