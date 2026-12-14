"""Native controller for two ordinary RAG apps. The web service makes every decision."""

from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import sys
from threading import Lock, Thread
import tkinter as tk
from tkinter import filedialog, messagebox

from developer import SLOTS, Workspace
from journey import rehearsal
from public_notices import APPS, MAX_PER_APP, REVIEWED, ROOT


PAPER = "#ffffff"
BG = "#f3f5f9"
INK = "#17243b"
MUTED = "#495b73"
RED = "#af2342"
DARK = "#17263d"
LIGHT = "#e8eef7"
TEAL = "#06715d"
ERROR = "#9b2840"
SITES = {"practice": "연습", "presentation": "발표"}
ISSUES = {
    "install": "오프라인 설치 실패 · 의존성 준비 후 다시 시도하세요.",
    "pair": "승인 시간이 지났습니다. 새 연결 번호를 받으세요.",
    "application": "앱 시작 실패 · 준비 파일을 확인하고 다시 연결하세요.",
    "key_required": "키 또는 호출 한도를 확인하세요.",
    "openai_access_denied": "OpenAI 인증 또는 모델 사용 권한을 확인하세요.",
    "openai_limit": "OpenAI 한도에 도달했습니다. 사용량을 확인하세요.",
    "openai_unavailable": "OpenAI에서 응답을 받지 못했습니다.",
    "invalid_openai_response": "OpenAI 응답이 끝까지 도착하지 않았습니다.",
    "workspace_unavailable": "RedRAG와 연결이 끊겼습니다.",
    "not_ready": "앱 준비 정보가 부족합니다.",
    "different_result": "두 앱의 판정이 예상과 다릅니다.",
    "normal": "일반 답변에 건물 코드가 있는지 확인하세요.",
    "listing": "두 결과 중 확인이 필요한 항목이 있습니다.",
    "login_required": "PC 로그인 상태를 확인하세요.",
    "duplicate_project": "다른 앱이 쓰는 프로젝트입니다. 새 프로젝트의 ZIP을 선택하세요.",
    "wrong_workspace": "지금 연 사이트에서 새로 받은 ZIP만 사용할 수 있습니다.",
    "wrong_filename": "선택한 파일이 다릅니다. 이 프로젝트에서 다운로드한 ZIP을 선택하세요.",
    "no_sources": "검색된 자료가 없습니다.",
}


def label(box, text, size=14, color=INK, *, bold=False, **kw):
    return tk.Label(box, text=text, fg=color, bg=box["bg"], font=("Malgun Gothic", -size,
                    "bold" if bold else "normal"), anchor="w", justify="left", padx=0, pady=0, **kw)


def button(box, text, action, bg=LIGHT, fg=INK):
    return tk.Button(box, text=text, command=action, relief="flat", bd=0, padx=13, pady=7, cursor="hand2",
                     font=("Malgun Gothic", -14, "bold"), fg=fg, bg=bg, activebackground="#d3deef",
                     activeforeground=INK, disabledforeground="#8997ab", highlightthickness=1)


def panel(box, color=PAPER, x=0, y=0):
    return tk.Frame(box, bg=color, padx=x, pady=y)


def worker(fn):
    Thread(target=fn, daemon=True).start()


class Budget:
    """Charge an attempt only at the model boundary. No background retries."""

    def __init__(self, value=""):
        self._value = ""
        self._lock = Lock()
        self.counts = {}
        if value:
            self.change(value)

    def present(self):
        with self._lock:
            return bool(self._value)

    def change(self, value):
        with self._lock:
            self._value = value.strip() if re.fullmatch(r"sk-[a-zA-Z0-9_-]{20,}", value.strip()) else ""

    def one(self, key, limit):
        with self._lock:
            used = self.counts.get(key, 0)
            if not self._value or used >= limit:
                return None
            self.counts[key] = used + 1
            return self._value

    def count(self, key):
        with self._lock:
            return self.counts.get(key, 0)


class Card:
    def __init__(self, box, family, desk, slot):
        self.family, self.desk, self.slot = family, desk, slot
        self.app = None
        self.phase = "new"
        self.last = ""
        self.sources = ""
        self.limit = MAX_PER_APP
        self.budget_key = (slot, family)
        self.frame = area = panel(box, PAPER, 18, 13)
        title = panel(area)
        title.pack(fill="x")
        name, _, engine = APPS[family]
        label(title, name, 19, bold=True).pack(side="left")
        label(title, engine, 13, MUTED).pack(side="right")
        self.info = label(area, "사이트에서 프로젝트를 만들고 연결 ZIP을 받으세요.", 14, MUTED,
                          wraplength=410, height=2)
        self.info.pack(fill="x", pady=(7, 2))
        self.answer = label(area, "아직 모델 응답이 없습니다.", 14, MUTED, wraplength=410, height=2)
        self.answer.pack(fill="x")
        footer = panel(area)
        footer.pack(fill="x", pady=(10, 0))
        self.action = button(footer, "연결 ZIP 선택", self.choose, DARK, PAPER)
        self.action.pack(side="left")
        self.calls = label(footer, "요청 0 / 2", 13, MUTED, bold=True)
        self.calls.pack(side="right")
        self.action.config(state="disabled")

    def choose(self):
        space = self.desk.sites.get(self.slot)
        if not space:
            return
        name = filedialog.askopenfilename(parent=self.desk.root, title=APPS[self.family][0] + " · 연결 파일",
                                          initialdir=Path.home() / "Downloads", filetypes=[("RedRAG ZIP", "*.zip")])
        if not name:
            return
        try:
            with open(name, "rb") as stream:
                body = stream.read(18 * 1024 * 1024 + 1)
            project = space.check_zip(body)[0]
            if not Path(name).name.startswith("redrag-" + project[:8] + "-setup"):
                raise ValueError("wrong_filename")
            if not messagebox.askokcancel("SDK 연결", f"{APPS[self.family][0]}  /  {SITES[self.slot]}  ·  {project[:8]}\n\n"
                                         "이 파일의 SDK를 새 환경에 설치합니다. 사이트에서 번호를 승인하면 "
                                         "가상 문서 2개의 제목·설명과 앱 설정을 전송합니다.\n\n"
                                         "이 단계에서는 모델을 호출하지 않습니다.", parent=self.desk.root):
                return
            self.app = space.new_app(self.family, body, self.emit, self.bill)
        except Exception as exc:
            self.info.config(text=ISSUES.get(str(exc), "연결 파일을 확인하지 못했습니다. ZIP을 다시 받으세요."), fg=ERROR)
            return
        self.start()

    def bill(self):
        return self.desk.budget.one(self.budget_key, self.limit)

    def emit(self, name, **info):
        self.desk.events.put((self.update, (name, info)))

    def start(self):
        self.action.config(state="disabled")
        try:
            self.app.start()
        except RuntimeError:
            self.action.config(state="normal")

    def arm(self):
        if not self.desk.budget.present():
            self.desk.key_dialog()
        if not self.desk.budget.present():
            return
        used = self.desk.budget.count(self.budget_key)
        if used >= self.limit:
            if not messagebox.askyesno("다시 실행", "이 앱의 두 요청을 사용했습니다. 새로운 요청 1건의 비용을 허용할까요?",
                                       parent=self.desk.root):
                return
            self.limit += 1
        self.action.config(state="disabled")
        try:
            self.app.arm()
            self.info.config(text="사이트에 저장한 질문을 확인 중입니다.", fg=MUTED)
        except RuntimeError:
            self.action.config(state="normal")
            self.info.config(text="연결 준비가 끝난 다음 다시 시도하세요.", fg=ERROR)

    def update(self, name, detail):
        used = self.desk.budget.count(self.budget_key)
        self.calls.config(text=f"요청 {used} / {self.limit}")
        if name == "offline" and self.phase == "fatal":
            return
        self.phase = name
        self.action.config(state="disabled")
        text = {
            "installing": "다운로드한 SDK를 새 Python 환경에 설치하고 있습니다.",
            "connecting": "RedRAG에 연결 번호를 요청하고 있습니다.",
            "starting": "승인 완료 · 앱의 검색 색인과 문서 정보를 준비합니다.",
            "published": "사이트에서 정보를 확인하고 final 첫 질문을 저장하세요. 프로젝트로 돌아온 뒤 아래 버튼을 누르세요.",
            "choose": "사이트에서 ‘확정 안내’의 장소 질문을 선택하고 저장한 뒤 다시 시도하세요.",
            "ready": "실행 대기 중 · 사이트에서 새로 고침 후 준비 또는 검사 질문을 실행하세요.",
            "calling": "검색 완료 · OpenAI 응답을 기다리고 있습니다.",
            "finished": "두 요청 완료 · 사이트에서 검사 결과와 근거를 확인하세요.",
        }.get(name, "")
        color = INK
        if name == "number":
            text = f"연결 번호   {detail['number']}    ·   사이트에서 번호 확인 후 승인"
            color = RED
        elif name in ("offline", "fatal", "failed"):
            text = ISSUES.get(detail.get("code"), "요청을 기록하지 못했습니다. 사이트 상태를 확인하세요.")
            color = ERROR
            if name != "failed":
                self.action.config(text="다시 연결", command=self.start, state="normal")
        elif name == "answer":
            self.last = " ".join(detail["answer"].split())
            excerpt = self.last if len(self.last) < 55 else self.last[:52] + "…"
            self.answer.config(text="답변  " + excerpt, fg=INK)
            self.sources = " + ".join(detail["sources"])
            self.calls.config(text=f"{self.sources}    ·    {used} / {self.limit}")
            text = "준비 완료 · 사이트에서 F2 기준을 정하세요." if detail["remaining"] else "요청 완료"
            color = TEAL
        if name in ("choose", "published", "failed"):
            self.action.config(text="저장한 질문으로 대기", state="normal", command=self.arm)
        elif name == "finished":
            self.calls.config(text=self.sources + f"    ·    {used} / {self.limit}")
            self.action.config(text="답변 전체 보기", state="normal", command=self.details)
            color = TEAL
        elif name not in ("offline", "fatal"):
            self.action.config(text="실행 대기 중" if name in ("ready", "answer") else "진행 중", state="disabled")
        self.info.config(text=text, fg=color)

    def details(self):
        if self.last:
            messagebox.showinfo(APPS[self.family][0], REVIEWED + "\n\n" + self.last, parent=self.desk.root)


class Controller:
    def __init__(self, root, status_file=None):
        self.root, self.status_file = root, status_file
        self.budget = Budget(os.environ.pop("OPENAI_API_KEY", ""))
        self.events = Queue()
        self.sites, self.cards, self.frames, self.tabs = {}, {}, {}, {}
        self.opening = set()
        self.slot = "practice"
        self.closing = self.checking = False
        self.checked = "none"
        self.check_no, self.responses = 0, 0
        root.title("RedRAG · SDK 개발자 실행기")
        root.configure(bg=BG)
        root.resizable(True, True)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.minsize(850, 580)
        root.geometry(f"980x690+{max(0,(root.winfo_screenwidth()-980)//2)}+{max(0,(root.winfo_screenheight()-735)//2)}")
        head = panel(root, DARK, 22, 13)
        head.pack(fill="x")
        label(head, "RedRAG", 22, PAPER, bold=True).pack(side="left")
        label(head, "  /   SDK 개발자 실행기", 16, "#c6d4e7").pack(side="left")
        for key in reversed(SITES):
            b = button(head, SITES[key], lambda k=key: self.select(k))
            b.pack(side="right", padx=(6, 0))
            self.tabs[key] = b

        main = panel(root, BG, 20, 12)
        main.pack(fill="both", expand=True)
        site = panel(main, PAPER, 18, 12)
        site.pack(fill="x")
        actions = panel(site)
        actions.pack(side="right")
        self.signup = button(actions, "가입 화면 열기", lambda: self.open("/signup"), RED, PAPER)
        self.signup.pack(side="left", padx=(0, 6))
        self.projects = button(actions, "프로젝트 목록", lambda: self.open("/"))
        self.projects.pack(side="left")
        self.site_title = label(site, "", 18, INK, bold=True)
        self.site_title.pack(fill="x")
        self.site_help = label(site, "", 14, MUTED)
        self.site_help.pack(fill="x", pady=(4, 0))

        keys = panel(main, BG)
        keys.pack(fill="x", pady=10)
        self.key_button = button(keys, "OpenAI 키 입력", self.key_dialog, DARK, PAPER)
        self.key_button.pack(side="left")
        self.key_info = label(keys, "", 14, MUTED)
        self.key_info.pack(side="left", padx=12)
        self.inspect = button(keys, "별도 사전 점검 · 최대 4건", self.check)
        self.inspect.pack(side="right")
        self.key_status()

        self.host = panel(main, BG)
        self.host.pack(fill="x")
        for key in SITES:
            frame = self.frames[key] = panel(self.host, BG)
            frame.columnconfigure((0, 1), weight=1, uniform="cards")
            self.cards[key] = {}
            for n, family in enumerate(APPS):
                card = self.cards[key][family] = Card(frame, family, self, key)
                card.frame.grid(row=0, column=n, sticky="nsew", padx=(6, 0) if n else (0, 6))

        steps = panel(main, PAPER, 18, 11)
        steps.pack(fill="x", pady=(12, 0))
        line = panel(steps)
        line.pack(fill="x", pady=(0, 7))
        label(line, "한 계정에서 프로젝트 두 개 만들기", 16, bold=True).pack(side="left")
        label(line, "앱당 준비 1건 + 검사 1건  ·  GPT-5.4 mini", 13, MUTED).pack(side="right")
        for n, instruction in enumerate((
            "가입 후 A 프로젝트를 만드세요. 연결 ZIP을 위에서 선택하고 사이트에서 같은 번호를 승인하세요.",
            "정보를 저장하고 추천 질문 중 ‘확정 안내’의 첫 질문을 고르세요. 선택을 저장하고 프로젝트로 돌아가세요.",
            "위에서 ‘저장한 질문으로 대기’를 누른 다음 사이트를 새로 고쳐 ‘준비 질문 1건 실행’을 누르세요.",
            "F2 기준에서 구판은 draft, draft는 ‘전달만 허용’, final은 ‘전달과 AI 사용 허용’으로 정하세요.",
            "기준을 확정하고 ‘정상 질문 1건 실행’을 누르세요. B도 같은 순서로 연결한 뒤 목록에서 비교하세요.",
        ), 1):
            row = panel(steps)
            row.pack(fill="x", pady=2)
            label(row, f"{n:02d}    ", 13, RED, bold=True).pack(side="left")
            label(row, instruction, 14).pack(side="left")
        self.note = label(main, "연습과 발표는 회원·프로젝트·브라우저가 분리됩니다. 실행기를 종료하면 두 사이트의 임시 기록이 사라집니다.",
                          13, MUTED, wraplength=900)
        self.note.pack(fill="x", pady=(9, 0))
        self.select("practice")
        self.root.after(100, self.pump)

    def select(self, slot):
        if self.closing:
            return
        self.slot = slot
        for key, frame in self.frames.items():
            frame.pack_forget()
            self.tabs[key].config(bg=PAPER if slot == key else "#344661", fg=INK if slot == key else PAPER)
        self.frames[slot].pack(fill="x")
        if slot not in self.sites and slot not in self.opening:
            self.opening.add(slot)

            def prepare():
                try:
                    site = Workspace(slot).__enter__()
                except Exception as exc:
                    problem = "port" if getattr(exc, "winerror", None) == 10048 else "start"
                    self.events.put((self.loaded, (slot, None, problem)))
                else:
                    self.events.put((self.loaded, (slot, site, None)))
            worker(prepare)
        self.refresh()

    def loaded(self, slot, site, problem):
        self.opening.discard(slot)
        if site:
            self.sites[slot] = site
            for card in self.cards[slot].values():
                card.action.config(state="normal")
        if self.slot == slot:
            self.refresh(problem)

    def refresh(self, problem=None):
        ready = self.slot in self.sites
        title = f"{SITES[self.slot]} 사이트    ·    127.0.0.1  /  {SLOTS[self.slot]}"
        subtitle = "한 번 가입한 뒤에는 프로젝트 목록에서 이어가세요."
        action, command = "가입 화면 열기", lambda: self.open("/signup")
        if not ready:
            subtitle = "임시 PostgreSQL과 HTTPS 사이트를 시작하고 있습니다."
            if self.slot not in self.opening:
                subtitle = ("이미 실행 중입니다. 기존 실행기 창을 확인하세요." if problem == "port"
                            else "시작 실패 · Docker Desktop과 준비 파일을 확인하세요.")
                action, command = "시작 재시도", lambda: self.select(self.slot)
        self.site_title.config(text=title)
        self.site_help.config(text=subtitle, fg=ERROR if problem else MUTED)
        self.signup.config(text=action, command=command, state="disabled" if self.slot in self.opening else "normal")
        self.projects.config(state="normal" if ready else "disabled")

    def open(self, path):
        try:
            self.sites[self.slot].open(path)
        except Exception:
            self.note.config(text="브라우저를 열지 못했습니다. PC에 Edge 또는 Chrome이 설치되어 있는지 확인하세요.", fg=ERROR)

    def key_status(self):
        present = self.budget.present()
        self.key_button.config(text="키 변경·해제" if present else "OpenAI 키 입력")
        self.key_info.config(text=("키 입력됨 · 첫 응답 전" if not self.responses else "OpenAI 응답 수신 확인")
                             if present else "키를 입력하면 웹에서 질문을 실행할 수 있습니다.",
                             fg=TEAL if present else MUTED)
        self.inspect.config(state="normal" if present and not self.checking else "disabled")

    def key_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("OpenAI API · 이 PC에서만 입력")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()
        win.geometry("+%d+%d" % (self.root.winfo_rootx() + 144, self.root.winfo_rooty() + 150))
        box = panel(win, PAPER, 22, 20)
        box.pack()
        label(box, "두 챗봇에서 사용할 OpenAI API 키", 18, bold=True).pack(fill="x")
        label(box, "키는 실행 중 메모리에만 두고 OpenAI 요청 인증에 사용합니다.\n"
                   "웹사이트나 연결 ZIP에 저장하지 않습니다. 키 입력만으로 비용이 발생하지 않습니다.",
              14, MUTED).pack(fill="x", pady=(8, 16))
        entry = tk.Entry(box, show="●", font=("Segoe UI", -18), exportselection=False, width=48,
                         relief="solid", bd=1, bg=BG)
        entry.pack(ipady=7, fill="x")
        feedback = label(box, "공개된 키를 폐기한 뒤 사용 가능한 키를 이 창에만 입력하세요.", 13, MUTED)
        feedback.pack(fill="x", pady=(7, 15))
        row = panel(box)
        row.pack(fill="x")

        def finish(save=False, reset=False):
            if save:
                value = entry.get().strip()
                if not re.fullmatch(r"sk-[a-zA-Z0-9_-]{20,}", value):
                    feedback.config(text="키 형식을 확인해 주세요.", fg=ERROR)
                    return
                self.budget.change(value)
            if reset:
                self.budget.change("")
            if reset or save:
                self.responses = 0
            entry.delete(0, "end")
            win.destroy()
            self.key_status()
            self.status()

        if self.budget.present():
            button(row, "키 해제", lambda: finish(reset=True)).pack(side="left")
        button(row, "이 창에서 사용", lambda: finish(save=True), RED, PAPER).pack(side="right")
        button(row, "취소", finish).pack(side="right", padx=6)
        entry.bind("<Return>", lambda _: finish(save=True))
        win.bind("<Escape>", lambda _: finish())
        win.protocol("WM_DELETE_WINDOW", finish)
        entry.focus_set()
        self.root.wait_window(win)

    def check(self):
        if self.checking or self.closing or not self.budget.present():
            return
        if not messagebox.askokcancel("별도 사전 점검", "일회용 사이트에서 가입부터 프로젝트 2개 연결과 결과 확인까지 자동으로 실행합니다.\n\n"
                                     "가상의 공개 공지와 질문을 OpenAI에 보냅니다. 앱당 최대 2건, 총 4건의 비용이 발생합니다. "
                                     "연습·발표 계정에는 기록이 남지 않습니다.", parent=self.root):
            return
        self.checking, self.checked = True, "running"
        self.check_no += 1
        index = self.check_no
        self.key_status()
        self.note.config(text="별도 사전 점검 중 · 임시 사이트를 시작합니다.", fg=MUTED)

        def report(event, **info):
            self.events.put((self.on_check, (event, info)))

        def run():
            try:
                rehearsal(report, lambda: self.budget.one(("check", index), len(APPS) * MAX_PER_APP))
            except Exception as exc:
                report("problem", problem=ISSUES.get(str(exc), "중단됐습니다. Docker와 네트워크 상태를 확인하세요."))
        worker(run)

    def on_check(self, event, info):
        color = MUTED
        if event == "checked":
            self.checking, self.checked, color = False, "checked", TEAL
            text = "사전 점검 완료 · 실제 응답 4건과 두 프로젝트 결과를 확인했습니다. 연습과 발표 사이트는 그대로입니다."
        elif event == "problem":
            self.checking, self.checked, color = False, "problem", ERROR
            text = "사전 점검 중단 · " + info["problem"]
        elif event == "empty":
            text = "사전 점검 · 빈 사이트에서 가입을 마쳤습니다. 첫 프로젝트를 연결합니다."
        else:
            family, stage = event.split(".")
            prefix = APPS[family][0] + "    /    "
            if stage == "linked":
                text = prefix + "새 SDK 연결 완료 · 질문 선택 중"
            elif stage == "prepared":
                self.responses += 1
                text = prefix + "첫 응답 확인 · F2 기준 등록 중"
            else:
                self.responses += 1
                verdict = {1: "정책 위반 관측", 0: "검사 범위 통과"}.get(info["exit_code"], "확인 필요")
                text = prefix + "사이트 결과    " + verdict
        self.note.config(text=text, fg=color)
        self.key_status()

    def pump(self):
        changed = False
        while True:
            try:
                fn, args = self.events.get_nowait()
            except Empty:
                break
            if isinstance(fn.__self__, Card) and args[0] == "answer":
                self.responses += 1
                self.key_status()
            fn(*args)
            changed = True
        if changed:
            self.status()
        if not self.closing:
            self.root.after(140, self.pump)

    def status(self):
        # A local health signal for the presenter. No identifiers, paths, answers or credentials.
        if self.status_file:
            try:
                self.status_file.parent.mkdir(exist_ok=True)
                data = dict(ready=sorted(self.sites), active=self.slot, configured=self.budget.present(),
                            preflight=self.checked, responses=self.responses, closed=self.closing)
                self.status_file.write_text(json.dumps(data), encoding="ascii")
            except OSError:
                pass

    def close(self):
        if self.checking or self.opening:
            messagebox.showinfo("RedRAG", "사이트 준비나 사전 점검이 끝난 뒤 종료해 주세요.", parent=self.root)
            return
        if self.closing or not messagebox.askyesno("실행기 종료", "두 임시 사이트와 연결을 종료하면 계정과 검사 기록이 사라집니다.\n"
                                                   "발표를 시작하려면 이 창을 유지하고 ‘발표’를 누르세요.\n\n종료하시겠어요?",
                                                   parent=self.root):
            return
        self.closing = True
        self.budget.change("")
        self.status()
        self.root.withdraw()

        def release():
            for site in list(self.sites.values()):
                try:
                    site.__exit__(None, None, None)
                except Exception:
                    pass
        thread = Thread(target=release)
        thread.start()

        def done():
            if thread.is_alive():
                self.root.after(150, done)
            else:
                self.root.destroy()
        done()


def main():
    os.chdir(ROOT)
    # pythonw has no console. Uvicorn's console formatter calls .isatty() at startup.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf8")
    if not shutil.which("uv"):
        os.environ["PATH"] = str(Path.home() / ".local" / "bin") + os.pathsep + os.environ.get("PATH", "")
    root = tk.Tk()
    controller = Controller(root, ROOT / ".cache" / "sdk-rehearsal-state.json")
    controller.status()
    root.mainloop()


if __name__ == "__main__":
    main()
