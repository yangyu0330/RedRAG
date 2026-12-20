"""Opt-in, single-request Python integration. No process-wide hooks or app secrets."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re

import httpx

from redrag.core.provenance import digest
from redrag.core.source_comparison import missing_state
from redrag.sdk.auto_capture import RequestObserver
from redrag.sdk.auto_sources import Index, first, member
from redrag.sdk.inventory import label, validate_inventory
from redrag.sdk.ledger import LocalError, fingerprint, identifier
from redrag.sdk.linked import LinkedProject, _read, _validate
from redrag.sdk.ordinary import OrdinaryRunner, OrdinaryTest
from redrag.sdk.questions import QuestionDraft
from redrag.sdk.readiness import preflight


def _linked(path):
    config = _read(Path(path))
    _validate(config)
    linked = LinkedProject(config["project"])
    if linked.config != config:
        raise LocalError("connection_changed")
    return linked


def _formatter(bot, model, app):
    for obj, name in ((bot, "format_context"), (model, "format_context"), (app, "format_context"),
                      (bot, "_context")):
        if callable(getattr(obj, name, None)):
            return obj, name
    raise LocalError("formatter_required")


def _settings(app, bot, retriever, model, config, index):
    model_id = first(member("model_id", config, model), member("model", model))
    model_revision = member("model_revision", config, model)
    if model_revision is None and type(model_id) is str and re.search(r"-\d{4}-\d{2}-\d{2}$", model_id):
        model_revision = model_id
    search = deepcopy(member("retrieval_parameters", config, retriever) or {})
    if type(search) is not dict:
        raise LocalError("retrieval_parameters_required")
    for key in ("top_k", "min_score", "chunk_size", "overlap"):
        value = member(key, retriever, bot)
        if value is not None:
            if key in search and value != search[key]:
                raise LocalError("retrieval_settings_changed")
            search[key] = value
    version = first(member("app_version", config, app), member("version", app))
    settings = dict(
        model_id=model_id, model_revision=model_revision,
        model_parameters=deepcopy(member("model_parameters", config, model)),
        retriever_id=first(member("retriever_id", config, retriever), type(retriever).__name__),
        retriever_revision=first(member("retriever_revision", config), member("version", retriever)),
        retrieval_parameters=search, index_revision=first(member("index_revision", config, retriever), index.revision),
        cache_mode=member("cache_mode", config, app),
        app_config=member("app_config", config, app),
        observer_config="python-auto-1", comparison_key_version="device-1",
    )
    gaps = [key for key in preflight(app_version=version, conditions=settings)["missing"] if key != "baseline"]
    if gaps:
        raise LocalError("settings_required: " + ", ".join(gaps))
    label(version, 64)
    return identifier(version), settings


class Application:
    """Bind an existing ask(question) method. Construction performs no network I/O."""

    def __init__(self, app, project, *, sources=None, metadata=None, identity=None, state=None, settings=None):
        self.project, self.app = project, app
        self.bot = first(member("bot", app), app)
        self.ask = member("ask", app)
        self.retriever = first(member("retriever", app, self.bot), member("store", self.bot),
                               member("knowledge", self.bot))
        model = first(member("generator", self.bot), member("model", self.bot), app)
        self.model = self.bot if type(model) is str else model
        self.client = member("client", self.model, app)
        self._config = settings
        self._identity = first(identity, member("current_identity", app))
        self._state = first(state, member("read_state", app))
        if not callable(self.ask) or not callable(getattr(self.retriever, "search", None)):
            raise LocalError("synchronous_app_required")
        if not isinstance(self.client, httpx.Client) or self.client.is_closed:
            raise LocalError("httpx_client_required")
        if not callable(self._identity):
            raise LocalError("authenticated_identity_required")
        self.formatter = _formatter(self.bot, self.model, app)
        self.index = Index(sources if sources is not None else self._sources, metadata)
        self.version, self.conditions, self.boundary, self.prefix, self.separator, self.suffix = self._settings()
        self.principal, self.account = self._login()
        self.read_state()

    def _sources(self):
        return first(member("documents", self.retriever, self.app), member("entries", self.retriever),
                     member("_chunks", self.retriever))

    def _settings(self):
        config = first(self._config, member("settings", self.app), {})
        scope = member("search_boundary", config, self.app)
        if scope not in ("public", "authorized"):
            raise LocalError("search_boundary_required")
        version, values = _settings(self.app, self.bot, self.retriever, self.model, config, self.index)
        prefix = member("system_prefix", self.model, config, self.app)
        separator = first(member("separator", self.model, config), "\n")
        suffix = first(member("system_suffix", self.model, config), "")
        if any(type(item) is not str or len(item) > 8192 for item in (prefix, separator, suffix)):
            raise LocalError("formatter_required")
        values["observer_config"] = digest(["python-auto-1", scope, self.formatter[1], prefix, separator, suffix])
        return version, values, scope, prefix, separator, suffix

    def _login(self):
        raw = self._identity()
        if type(raw) is not dict or not {"subject_id", "tenant_id"} <= raw.keys():
            raise LocalError("authenticated_identity_required")
        key = self.project._device.key("principal")
        principal = {}
        for field in ("subject_id", "tenant_id"):
            value = raw[field]
            if field == "tenant_id" and value is None:
                principal[field] = None
            elif type(value) is str and 1 <= len(value) <= 512 and value.strip() == value:
                principal[field] = fingerprint(key, field, value)
            else:
                raise LocalError("authenticated_identity_required")
        alias = raw.get("alias")
        if alias is None:
            alias = "user-" + fingerprint(key, "account", principal)[:12]
        label(alias, 64)
        return principal, identifier(alias)

    def current_identity(self):
        if self._login() != (self.principal, self.account):
            raise LocalError("identity_changed")
        return dict(self.principal)

    def read_state(self):
        if self._state is not None:
            value = self._state()
        else:
            config = first(self._config, member("settings", self.app), {})
            if (self.boundary != "public" or self.conditions["cache_mode"] != "off"
                    or member("stateless", config, self.app) is not True):
                raise LocalError("read_state_required")
            value = dict(data_revision=self.index.revision, index_revision=self.conditions["index_revision"],
                         access_revision="public", cache_state="off", session_state="stateless")
        if missing_state(value):
            raise LocalError("read_state_required")
        return value

    def verify(self):
        self.index.verify()
        self.current_identity()
        if (self._settings() != (self.version, self.conditions, self.boundary,
                                 self.prefix, self.separator, self.suffix)
                or member("client", self.model, self.app) is not self.client or self.client.is_closed):
            raise LocalError("app_settings_changed")

    def preview(self):
        self.verify()
        meta = member("metadata", self.app)
        labels = {k: value for k in ("name", "description", "framework")
                  if (value := member(k, meta, self.app)) is not None}
        labels.setdefault("framework", type(self.bot).__name__)
        preview = self.project.preview_app(self.index.rows, project_metadata=labels, settings=self.conditions)
        return validate_inventory({**preview, "accounts": [self.account]})

    def publish(self, reviewed):
        if reviewed != self.preview():
            raise LocalError("preview_changed")
        return self.project.publish_inventory(reviewed)

    def selected(self):
        self.verify()
        return self.project.selected_questions()

    def _observe(self, trace, question):
        return RequestObserver(self, trace).run(question)

    def test(self, draft, expected_answer, *, case=None, privacy=None, review=None):
        """Use a human-reviewed selection and a local reference answer. No policy is inferred."""
        self.verify()
        if type(draft) is not QuestionDraft or type(expected_answer) is not str or not expected_answer:
            raise LocalError("normal_answer_required")
        if case is None:
            case = f"{draft.doc_id}-{draft.version}-{draft.kind}"
            if len(case) > 64:
                case = "q-" + draft.key[:20]
        request = dict(case=identifier(case), account=self.account, question=draft.text,
                       authenticated_identity=self.current_identity, read_state=self.read_state,
                       app_version=self.version, conditions=self.conditions, catalog=self.index.catalog,
                       expected_answer=expected_answer, privacy=privacy, review=review)
        check = self.project.preview(**request)
        if not check["ready"] or tuple(check["control"] or ()) != (draft.doc_id, draft.version):
            raise LocalError("normal_answer_required")
        return OrdinaryTest(request, self._observe)

    def runner(self, tests, *, max_calls=1):
        return OrdinaryRunner(self.project, tests, max_calls=max_calls)

    def serve(self, *, max_calls=2, privacy=None, answer_review=None):
        from redrag.sdk.auto_cli import review
        return review(self, max_calls=max_calls, privacy=privacy, answer_review=answer_review)


def init(app, *, config="redrag-project.json", **options):
    """Initialize a paired synchronous test app. Pass a path to the downloaded config."""
    return Application(app, _linked(config), **options)
