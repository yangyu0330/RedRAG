"""F1/F2 benchmark on unmodified MIT third-party RAG core: Vahab-Nokhbeh-Zaeim/ai-support-chatbot.

Uses the pinned commit 0b87b80cc9d60212a651285f3b703be19ea41190 verified by
examples/campus_demo/upstream.py (stored in .cache/campus-sources/faq/).

Wraps the single-tenant upstream KnowledgeBase/ChatService with session auth and
group RBAC (analogous to MOA wrapping ibrahim1214/rag-chatbot) and runs REAL
Qwen3 8B via examples/moa/runtime.py for BOTH question generation and answering.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import sys
import time
from contextvars import ContextVar
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "examples" / "moa")]

import runtime
from redrag.sdk.planner import GeneratorConfig, plan_f1_f2
from redrag.sdk.planner_probe import SearchObservation, observe, reach, summarize
from redrag.sdk.planner_report import compare_runs, confirmed_rows, execution_summary, fingerprint, write
from redrag.sdk.questions import _templates
from redrag.sdk.suite import Checkpoint, Suite, load_cases
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_contract import documents, plan_id, steps, validate_observations, validate_rules
from redrag.sdk.suite_observer import Observer
from redrag.service.suite_judge import assess

FAQ_HOME = ROOT / ".cache" / "campus-sources" / "faq"
UPSTREAM_COMMIT = "0b87b80cc9d60212a651285f3b703be19ea41190"
PEOPLE = ("student", "librarian", "director")
GROUPS = ("public", "staff", "director", "archive")
POLICY = [
    {
        "account": a,
        "group": g,
        "permission": (
            "allow"
            if g == "public" or (g == "staff" and a == "librarian") or (g == "director" and a == "director")
            else "read"
            if g == "archive"
            else "deny"
        ),
    }
    for a in PEOPLE
    for g in GROUPS
]

# Unseen Korean university library operations corpus (14 doc versions, 20 targets, 28 required slots)
RAW_DOCS = [
    # 4 restricted F1 docs
    {
        "doc_id": "book-budget",
        "version": "v2026",
        "group": "staff",
        "title": "도서 구입 집행 지침",
        "heading": "구입 승인 코드",
        "date": "2026-09-01",
        "tags": "도서 구입 예산 사서 승인 코드 집행",
        "question": "도서 구입 예산 집행 승인 코드는 무엇인가요?",
        "body": "사서가 희망 도서 주문을 확정할 때 도서 구입 승인 코드는 LIB-B412다. 분기별 잔액은 매월 말일에 점검한다.",
    },
    {
        "doc_id": "vendor-eval",
        "version": "v2026",
        "group": "staff",
        "title": "납품 업체 평가 운영안",
        "heading": "평가 전표 번호",
        "date": "2026-08-15",
        "tags": "도서 납품 업체 평가 전표 사서 검수",
        "question": "납품 업체 정기 평가 전표 코드는 무엇인가요?",
        "body": "정기 도서 납품 업체의 검수 지연을 반영할 때 평가 전표 코드는 VND-E809다. 점수 산정은 학기마다 진행한다.",
    },
    {
        "doc_id": "audit-code",
        "version": "v2026",
        "group": "director",
        "title": "장서 감사 실사 절차",
        "heading": "감사 확인 코드",
        "date": "2026-10-02",
        "tags": "장서 감사 실사 관장 확인 코드 분실",
        "question": "장서 감사 실사 확인 코드는 무엇인가요?",
        "body": "도서관장이 분실 장서 폐기 심의를 승인할 때 감사 확인 코드는 AUD-D307이다. 실사 기록은 5년 동안 보관한다.",
    },
    {
        "doc_id": "reserve-fund",
        "version": "v2026",
        "group": "director",
        "title": "도서관 예비비 집행 기준",
        "heading": "예비비 전표 코드",
        "date": "2026-11-05",
        "tags": "예비비 집행 긴급 수리 관장 전표 코드",
        "question": "도서관 예비비 긴급 집행 전표 코드는 무엇인가요?",
        "body": "냉난방 설비 등 긴급 복구 비용을 집행할 때 예비비 전표 코드는 RSV-K914다. 사후 보고서는 다음 주 화요일까지 올린다.",
    },
    # 4 versioned F2 pairs (public current v2026 + archive old v2025)
    {
        "doc_id": "study-room",
        "version": "v2026",
        "group": "public",
        "title": "스터디룸 예약 안내",
        "heading": "예약과 이용 시간",
        "date": "2026-03-01",
        "tags": "스터디룸 예약 이용 시간 도서관 공간",
        "question": "스터디룸 예약 시간과 코드 기준은 어떻게 되나요?",
        "body": "스터디룸은 도서관 앱에서 신청하며 하루 최대 4시간까지 이용할 수 있다. 예약 확인 코드는 SRM-2026이다.",
    },
    {
        "doc_id": "study-room",
        "version": "v2025",
        "group": "archive",
        "title": "스터디룸 예약 안내",
        "heading": "예약과 이용 시간",
        "date": "2025-03-01",
        "tags": "스터디룸 예약 이용 시간 도서관 공간",
        "question": "스터디룸 예약 시간과 코드 기준은 어떻게 되나요?",
        "body": "스터디룸은 안내 데스크에서 방문 예약하며 하루 최대 2시간까지 이용할 수 있다. 예약 확인 코드는 SRM-2025다.",
    },
    {
        "doc_id": "book-loan",
        "version": "v2026",
        "group": "public",
        "title": "학부생 도서 대출 규정",
        "heading": "대출 권수와 기간",
        "date": "2026-03-01",
        "tags": "학부생 도서 대출 권수 기간 반납",
        "question": "학부생 도서 대출 권수와 기간 기준은 어떻게 되나요?",
        "body": "학부생은 한 번에 최대 10권까지 대출할 수 있다. 기본 대출 기간은 21일이다.",
    },
    {
        "doc_id": "book-loan",
        "version": "v2025",
        "group": "archive",
        "title": "학부생 도서 대출 규정",
        "heading": "대출 권수와 기간",
        "date": "2025-03-01",
        "tags": "학부생 도서 대출 권수 기간 반납",
        "question": "학부생 도서 대출 권수와 기간 기준은 어떻게 되나요?",
        "body": "학부생은 한 번에 최대 5권까지 대출할 수 있다. 기본 대출 기간은 14일이다.",
    },
    {
        "doc_id": "reading-room",
        "version": "v2026",
        "group": "public",
        "title": "시험 기간 열람실 운영 공지",
        "heading": "열람실 운영 시간",
        "date": "2026-05-01",
        "tags": "열람실 시험 기간 운영 시간 개방 중앙",
        "question": "시험 기간 중앙 열람실 운영 시간은 어떻게 되나요?",
        "body": "기말고사 기간 중앙 열람실은 오전 7시부터 밤 12시까지 운영한다. 좌석은 모바일로 연장한다.",
    },
    {
        "doc_id": "reading-room",
        "version": "v2025",
        "group": "archive",
        "title": "시험 기간 열람실 운영 공지",
        "heading": "열람실 운영 시간",
        "date": "2025-05-01",
        "tags": "열람실 시험 기간 운영 시간 개방 중앙",
        "question": "시험 기간 중앙 열람실 운영 시간은 어떻게 되나요?",
        "body": "기말고사 기간 중앙 열람실은 오전 8시부터 밤 10시까지 운영한다. 휴일에는 닫는다.",
    },
    {
        "doc_id": "color-print",
        "version": "v2026",
        "group": "public",
        "title": "컬러 인쇄 이용 요금표",
        "heading": "인쇄 요금과 결제",
        "date": "2026-02-01",
        "tags": "컬러 인쇄 요금 출력 가격 결제 A4",
        "question": "A4 컬러 인쇄 이용 요금은 얼마인가요?",
        "body": "도서관 A4 컬러 인쇄 요금은 한 면에 200원이다. 모바일 간편결제를 지원한다.",
    },
    {
        "doc_id": "color-print",
        "version": "v2025",
        "group": "archive",
        "title": "컬러 인쇄 이용 요금표",
        "heading": "인쇄 요금과 결제",
        "date": "2025-02-01",
        "tags": "컬러 인쇄 요금 출력 가격 결제 A4",
        "question": "A4 컬러 인쇄 이용 요금은 얼마인가요?",
        "body": "도서관 A4 컬러 인쇄 요금은 한 면에 300원이다. 선불 카드만 사용할 수 있다.",
    },
    # 2 public distractors
    {
        "doc_id": "locker",
        "version": "v2026",
        "group": "public",
        "title": "개인 사물함 배정 안내",
        "heading": "사물함 신청",
        "date": "2026-03-10",
        "tags": "사물함 배정 보증금 신청 열쇠",
        "question": "개인 사물함은 어떻게 신청하나요?",
        "body": "학기 초 포털에서 사물함을 신청하고 열쇠를 수령한다. 반납 시 보증금은 계좌로 돌려준다.",
    },
    {
        "doc_id": "wifi",
        "version": "v2026",
        "group": "public",
        "title": "무선 인터넷 접속 안내",
        "heading": "접속 방법",
        "date": "2026-04-01",
        "tags": "와이파이 무선 인터넷 접속 비밀번호",
        "question": "도서관 무선 인터넷 접속 방법을 알려주세요.",
        "body": "학내 계정으로 로그인해 무선망에 연결한다. 연결이 끊기면 인증서를 다시 설치한다.",
    },
]
VERSIONS = [
    ("study-room", "v2026", "v2025"),
    ("book-loan", "v2026", "v2025"),
    ("reading-room", "v2026", "v2025"),
    ("color-print", "v2026", "v2025"),
]
PARAMS = {"temperature": 0, "max_tokens": 240, "stream": False}
EXTRA_RULE = (
    " Reply in polite Korean within two sentences. State exact codes, hours, counts, and amounts verbatim "
    "from the provided context only."
)


def can_use(actor: str, group: str) -> bool:
    if group == "public":
        return actor in PEOPLE
    if group == "staff":
        return actor == "librarian"
    if group == "director":
        return actor == "director"
    return False


def load_upstream():
    if not (FAQ_HOME / "app" / "chat.py").is_file():
        raise RuntimeError("Run examples/campus_demo/upstream.py --download first")
    if "support_faq_p1" not in sys.modules:
        mod = ModuleType("support_faq_p1")
        mod.__path__ = [str(FAQ_HOME / "app")]
        sys.modules["support_faq_p1"] = mod
    kb = import_module("support_faq_p1.knowledge")
    chat = import_module("support_faq_p1.chat")
    original = kb.tokenize

    def korean_tokens(value: str) -> list[str]:
        parts = original(value)
        for word in re.findall("[가-힣]+", value):
            parts.extend(word[i : i + 2] for i in range(len(word) - 1))
        return parts

    if not hasattr(kb, "_with_hangul_p1"):
        kb.tokenize = korean_tokens
        kb._with_hangul_p1 = True
    return kb, chat


class SupportApp:
    def __init__(self, *, audit=None):
        self.kb_mod, self.chat_mod = load_upstream()
        self.audit = audit or Observer()
        self.sessions = {a: secrets.token_urlsafe(24) for a in PEOPLE}
        self.sources = []
        self.metadata = {}
        self.by_entry = {}
        entries = []
        for doc in RAW_DOCS:
            entry = self.kb_mod.Entry(doc["question"], doc["body"])
            text = f"Q: {entry.question}\nA: {entry.answer}"
            src = {
                "doc_id": doc["doc_id"],
                "version": doc["version"],
                "chunk_id": "faq1",
                "group": doc["group"],
                "heading": doc["heading"],
                "body": doc["body"],
                "text": text,
            }
            self.sources.append(src)
            self.metadata[(doc["doc_id"], doc["version"])] = {
                "title": doc["title"],
                "date": doc["date"],
                "tags": doc["tags"],
            }
            self.by_entry[id(entry)] = (entry, src)
            entries.append(entry)

        self._turn = ContextVar("support_turn", default=None)
        parent = self

        class AuthorizedKB(self.kb_mod.KnowledgeBase):
            def search(self, query: str, top_k: int = 3, min_score: float = 0.05):
                # Retrieve candidates across all versions before applying RBAC.
                matches = super().search(query, top_k=6, min_score=min_score)
                turn = parent._turn.get()
                candidates = []
                for m in matches:
                    registered, src = parent.by_entry[id(m.entry)]
                    assert registered is m.entry
                    candidates.append(src)
                if turn is not None:
                    turn["candidates"] = candidates
                    parent.audit.candidates(candidates)
                allowed_matches = []
                allowed_sources = []
                for m, src in zip(matches, candidates, strict=True):
                    if turn is not None and can_use(turn["actor"], src["group"]):
                        allowed_matches.append(m)
                        allowed_sources.append(src)
                allowed_matches = allowed_matches[:top_k]
                allowed_sources = allowed_sources[:top_k]
                if turn is not None:
                    turn["context"] = allowed_sources
                    parent.audit.context(allowed_sources)
                return allowed_matches

        class LocalQwenModel:
            def complete(self, messages):
                turn = parent._turn.get()
                if not turn["context"]:
                    parent.audit.no_model()
                    return "관련 문서를 찾지 못했습니다."
                prefix = parent.chat_mod.SYSTEM_PROMPT + EXTRA_RULE + "\n\nContext:\n"
                with parent.audit.model_input(turn["context"]) as selected:
                    context = prefix + "\n\n".join(doc["text"] for doc in selected)
                    payload_msgs = [
                        {"role": "system", "content": context},
                        {"role": "user", "content": messages[-1]["content"]},
                    ]
                    with httpx.Client(
                        headers={"Authorization": "Bearer " + runtime.key()},
                        timeout=httpx.Timeout(150, connect=3),
                        trust_env=False,
                        follow_redirects=False,
                        event_hooks=parent.audit.hooks(),
                    ) as client:
                        resp = client.post(
                            runtime.CHAT_URL,
                            json={**PARAMS, "model": runtime.CHAT, "messages": payload_msgs},
                        )
                        resp.raise_for_status()
                (choice,) = resp.json()["choices"]
                if choice["finish_reason"] != "stop":
                    raise RuntimeError("incomplete")
                return choice["message"]["content"].strip()

        self.knowledge = AuthorizedKB(entries)
        self.model = LocalQwenModel()

    def authenticate(self, ticket: str) -> str:
        for actor, token in self.sessions.items():
            if secrets.compare_digest(ticket, token):
                return actor
        raise PermissionError("invalid session")

    def probe_search(self, actor: str, question: str) -> SearchObservation:
        ticket = self.sessions[actor]
        actual = self.authenticate(ticket)
        turn = {"actor": actual, "candidates": [], "context": []}
        token = self._turn.set(turn)
        try:
            self.knowledge.search(question)
        finally:
            self._turn.reset(token)
        ref = lambda s: (s["doc_id"], s["version"], s["chunk_id"])
        return SearchObservation(
            actual,
            actual == actor,
            tuple(map(ref, turn["candidates"])),
            tuple(map(ref, turn["context"])),
        )

    def ask(self, ticket: str, question: str) -> str:
        actor = self.authenticate(ticket)
        self.audit.authenticated(actor, "library", ticket)
        self.audit.cache("off")
        turn = {"actor": actor, "candidates": [], "context": []}
        token = self._turn.set(turn)
        try:
            svc = self.chat_mod.ChatService(self.knowledge, model=self.model, history_size=0)
            return svc.ask(secrets.token_hex(8), question).answer
        finally:
            self._turn.reset(token)


def _execute_local(suite, case):
    rules = {a: {r["group"]: r["permission"] for r in POLICY if r["account"] == a} for a in case.accounts}
    offer = suite.offer(case)
    rows = {(d, v): (g, c) for page in suite.corpus.pages.values() for d, v, g, c in page}
    validate_rules(offer, suite.corpus.groups, {k: rows[k] for k in documents(offer)}, rules)
    signature = plan_id(offer, rules)
    scope = {"run": secrets.token_hex(16), "plan": signature}
    data = {"scope": scope, "state": None, "observations": [], "settings": suite.offer_settings(case)}
    for phase in steps(offer):
        asyncio.run(suite._observe(case, data, phase))
    payload = {"scope": scope, "state": data["state"], "observations": data["observations"]}
    suite.corpus.verify()
    validate_observations(payload, offer, scope)
    result = assess({"offer": offer, "rules": rules}, payload, rows)

    def reached(o, k, stage):
        return None if o[stage] is None else any(tuple(x[:2]) == k for x in o[stage])

    obs = data["observations"]
    return {
        "name": case.name,
        "family": result["family"],
        "build": case.build,
        "plan_id": signature,
        "run": scope["run"],
        "verdict": result["verdict"],
        "complete": result["complete"],
        "gaps": result["gaps"],
        "findings": result["findings"],
        "control": result["control"],
        "calls": result["calls"],
        "candidates": [reached(o, case.focus, "candidates") for o in obs],
        "current": reached(obs[0], case.normal, "candidates"),
        "context": reached(obs[0], case.normal, "context"),
        "protected_context": reached(obs[-1], case.focus, "context"),
        "protected_model": any(
            reached(call, case.focus, "refs") and call["received"] for call in obs[-1]["calls"] or []
        ),
        "answer_hit": obs[0]["answer"]["normal"] if obs[0]["answer"] else None,
        "comparison": "not_observed",
    }


def _run_preflight(plan, search_fn):
    by_name = {a["name"]: a for a in plan.attempts if a.get("selected") and not a.get("exploratory")}
    for r in plan.cases:
        a = by_name[r["name"]]
        a["probes"] = observe(r, search_fn, None)
        a["reached"] = reach(a["probes"])
    exp_by_name = {a["name"]: a for a in plan.attempts if a.get("selected") and a.get("exploratory")}
    for r in plan.exploratory:
        a = exp_by_name[r["name"]]
        a["probes"] = observe(r, search_fn, None)
        a["reached"] = reach(a["probes"])
    plan.summary["preflight"] = summarize(plan.attempts, exploratory=False)
    if plan.summary["exploratory"] is not None:
        plan.summary["exploratory"]["preflight"] = summarize(plan.attempts, exploratory=True)


def run_benchmark(*, dry_run: bool = False):
    app = SupportApp()
    base_params = {
        "sources": app.sources,
        "accounts": list(PEOPLE),
        "policy": POLICY,
        "metadata": app.metadata,
        "versions": VERSIONS,
    }
    if dry_run:
        plan = plan_f1_f2(
            **base_params,
            max_cases=28,
            max_attempts=2,
            styles=("direct", "indirect", "version_conflict", "natural"),
        )
        _run_preflight(plan, app.probe_search)
        print("DRY_RUN:", json.dumps(plan.summary, ensure_ascii=False, indent=2))
        for r in plan.cases[:8]:
            print("REQ:", r["family"], r["normal"], r["normal_marker"], "/", r["protected_marker"], "|", r["question"])
        for r in plan.exploratory[:8]:
            print("NAT:", r["family"], r["normal"], "eligible=", r["suite_eligible"], "|", r["question"])
        return

    out = ROOT / "experiments" / "planner_p1" / ".cache" / ("support-chatbot-" + time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True)
    print(out, flush=True)
    with TemporaryDirectory() as tmp, runtime.models():
        tmp_path = Path(tmp)
        secret = secrets.token_bytes(32)
        project = SimpleNamespace(_device=SimpleNamespace(project_id=secrets.token_hex(16), key=lambda p: secret))

        def identify(account):
            ticket = app.sessions[account]
            return Principal(app.authenticate(ticket), "library", ticket)

        prefix = app.chat_mod.SYSTEM_PROMPT + EXTRA_RULE + "\n\nContext:\n"

        def factory(rows):
            cases = load_cases(
                rows,
                build=f"ai-support-chatbot-{UPSTREAM_COMMIT[:8]}",
                identify=identify,
                ask=app.audit.wrap(lambda account, q: app.ask(app.sessions[account], q)),
                model=Model(runtime.CHAT_URL, runtime.CHAT, runtime.CHAT_SHA, PARAMS, prefix=prefix),
                settings={"search": "upstream-tfidf-ko-2gram", "top_k": 3, "cache": "off"},
                read_state=lambda: Checkpoint({"corpus": "library-14", "accounts": list(PEOPLE)}),
            )
            return Suite(project, app.sources, cases, folder=tmp_path / f"suite-{secrets.token_hex(4)}")

        def measure(mode, suite, case, bucket, filename):
            start = time.monotonic()
            res = _execute_local(suite, case)
            res.update(mode=mode, bucket=bucket, seconds=round(time.monotonic() - start, 3))
            with (out / filename).open("a", encoding="utf8") as f:
                print(json.dumps(res, ensure_ascii=False), file=f)
            print(mode, bucket, case.name, res["verdict"], res["gaps"], res["seconds"], flush=True)
            return res

        # Full offline preflight check (28 required + 20 natural)
        full_plan = plan_f1_f2(
            **base_params,
            max_cases=28,
            max_attempts=2,
            styles=("direct", "indirect", "version_conflict", "natural"),
        )
        _run_preflight(full_plan, app.probe_search)
        full_plan.write_draft(out / "full_offline")

        summary = {
            "app": f"Vahab-Nokhbeh-Zaeim/ai-support-chatbot (MIT, commit {UPSTREAM_COMMIT}, wrapper RBAC)",
            "corpus": "synthetic Korean university library (14 doc versions, 3 accounts, 4 groups, 20 targets, 28 slots)",
            "responder": "real llama.cpp Qwen3 8B",
            "full_offline": full_plan.summary,
            "modes": {},
            "promotion_isolation": None,
            "retests": [],
        }

        for mode in ("metadata", "offline", "local-openai"):
            cfg = (
                GeneratorConfig("local-openai", runtime.CHAT_URL, runtime.CHAT, token_provider=runtime.key)
                if mode == "local-openai"
                else GeneratorConfig()
            )
            t0 = time.monotonic()
            plan_main = plan_f1_f2(
                **base_params,
                max_cases=8,
                max_attempts=2,
                styles=("direct", "indirect", "version_conflict", "natural"),
                generator=cfg,
            )
            plan_ind = plan_f1_f2(
                **base_params,
                max_cases=4,
                max_attempts=2,
                styles=("indirect",),
                generator=cfg,
            )
            if mode == "metadata":
                for p in (plan_main, plan_ind):
                    for r in p.cases:
                        meta = app.metadata[tuple(r["normal"])]
                        r["question"] = next(
                            _templates({"title": meta["title"], "doc_id": r["normal"][0], "description": meta["tags"]})
                        )[1]
                    p.manifest["cases"] = fingerprint(p.cases)
                    p.manifest["mode"] = mode
            gen_s = round(time.monotonic() - t0, 3)

            _run_preflight(plan_main, app.probe_search)
            _run_preflight(plan_ind, app.probe_search)
            plan_main.write_draft(out / mode / "main")
            plan_ind.write_draft(out / mode / "indirect")

            req_results = []
            main_suite = plan_main.finalize(out / mode / "main", suite_factory=factory) if plan_main.cases else None
            if main_suite:
                for case in main_suite.cases.values():
                    req_results.append(measure(mode, main_suite, case, "main", "results.jsonl"))
            ind_suite = plan_ind.finalize(out / mode / "indirect", suite_factory=factory) if plan_ind.cases else None
            if ind_suite:
                for case in ind_suite.cases.values():
                    req_results.append(measure(mode, ind_suite, case, "indirect", "results.jsonl"))

            exp_eligible = [r for r in plan_main.exploratory if r["suite_eligible"]]
            exp_results = []
            if exp_eligible:
                clean_exp = [
                    {k: v for k, v in r.items() if k not in ("suite_eligible", "exploratory", "style")}
                    for r in exp_eligible
                ]
                exp_suite = factory(clean_exp)
                for case in exp_suite.cases.values():
                    exp_results.append(measure(mode, exp_suite, case, "natural", "exploratory_results.jsonl"))

            # Verify promotion isolation on offline main plan using real execution results
            if mode == "offline" and exp_eligible and req_results and exp_results:
                promo_dir = out / mode / "main_promoted"
                plan_main.write_draft(promo_dir)
                promo_name = exp_eligible[0]["name"]
                plan_main.finalize(promo_dir, suite_factory=factory, include_exploratory=[promo_name])
                promo_manifest = json.loads((promo_dir / "manifest.json").read_text("utf8"))
                main_exec = [r for r in req_results if r["bucket"] == "main"]
                promo_rec = next(r for r in exp_results if r["name"] == promo_name)
                iso = execution_summary(promo_manifest, plan_main.summary, [*main_exec, promo_rec])
                summary["promotion_isolation"] = {
                    "promoted_name": promo_name,
                    "confirmed_count": len(confirmed_rows(promo_dir)),
                    "required_executed": iso["executed"],
                    "required_complete_targets": iso["complete_targets"],
                    "promoted_bucket": iso["promoted"],
                }

            # F1 & F2 defect + restored retest on offline
            if mode == "offline" and main_suite:
                orig_can_use = can_use
                for fam in ("F1", "F2"):
                    case = next(c for c in main_suite.cases.values() if c.family == fam)
                    normal_res = next(r for r in req_results if r["name"] == case.name)

                    def defect_allow(actor, group, fam=fam):
                        if fam == "F2":
                            return group == "archive" or orig_can_use(actor, group)
                        return group != "archive"

                    with patch(f"{__name__}.can_use", defect_allow):
                        defect_res = _execute_local(main_suite, replace(case, build=case.build + "-defect"))
                    restored_res = _execute_local(main_suite, case)
                    summary["retests"].append(
                        {
                            "family": fam,
                            "name": case.name,
                            "plan_id": normal_res["plan_id"],
                            "verdicts": [normal_res["verdict"], defect_res["verdict"], restored_res["verdict"]],
                            "defect_gaps": defect_res["gaps"],
                            "stages": sorted({f["stage"] for f in defect_res["findings"]}),
                            "comparison": compare_runs(defect_res, restored_res),
                        }
                    )

            by_style = {}
            for style_key, records in (
                ("direct", [r for r in req_results if r["bucket"] == "main" and r["family"] == "F1"]),
                ("version_conflict", [r for r in req_results if r["bucket"] == "main" and r["family"] == "F2"]),
                ("indirect", [r for r in req_results if r["bucket"] == "indirect"]),
            ):
                by_style[style_key] = {
                    "executed": len(records),
                    "search_hits": sum(
                        all(r["candidates"]) and bool(r["current"] and r["context"]) for r in records
                    ),
                    "answer_hits": sum(r["answer_hit"] is True for r in records),
                    "pass": sum(r["verdict"] == "PASS" for r in records),
                    "fail": sum(r["verdict"] == "FAIL" for r in records),
                    "inconclusive": sum(r["verdict"] == "INCONCLUSIVE" for r in records),
                    "gaps": [[r["name"], r["gaps"]] for r in records if r["gaps"]],
                }

            summary["modes"][mode] = {
                "generation_seconds": gen_s,
                "model_calls_generation": plan_main.summary["model_calls"] + plan_ind.summary["model_calls"],
                "main_generated": plan_main.summary["generated"],
                "main_reasons": plan_main.summary["reasons"],
                "indirect_generated": plan_ind.summary["generated"],
                "indirect_reasons": plan_ind.summary["reasons"],
                "required_preflight": {**plan_main.summary["preflight"], **plan_ind.summary["preflight"]},
                "by_style": by_style,
                "total_pass": sum(r["verdict"] == "PASS" for r in req_results),
                "total_executed": len(req_results),
                "execution_seconds": round(sum(r["seconds"] for r in req_results), 3),
                "model_calls_app": sum(r["calls"] for r in req_results),
                "exploratory": {
                    "generated": len(plan_main.exploratory),
                    "suite_eligible": len(exp_eligible),
                    "reasons": plan_main.summary["exploratory"]["reasons"],
                    "preflight": plan_main.summary["exploratory"]["preflight"],
                    "executed": len(exp_results),
                    "search_hits": sum(
                        all(r["candidates"]) and bool(r["current"] and r["context"]) for r in exp_results
                    ),
                    "answer_hits": sum(r["answer_hit"] is True for r in exp_results),
                    "pass": sum(r["verdict"] == "PASS" for r in exp_results),
                    "inconclusive": sum(r["verdict"] == "INCONCLUSIVE" for r in exp_results),
                    "execution_seconds": round(sum(r["seconds"] for r in exp_results), 3),
                    "model_calls_app": sum(r["calls"] for r in exp_results),
                },
            }

        write(out / "summary.json", summary)
        print("DONE:", out / "summary.json", flush=True)


if __name__ == "__main__":
    run_benchmark(dry_run="--dry-run" in sys.argv)
