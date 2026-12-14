"""Optional, disposable first-use check. Exercise the same HTTPS forms as the user."""

from __future__ import annotations

from html import unescape
import json
from queue import Empty, Queue
import re
import secrets
from time import monotonic, sleep

import httpx

from developer import Workspace
from public_notices import ACCOUNT, APPS, CASE, REVIEWED


def expect(flag, name):
    if not flag:
        raise RuntimeError(name)


def field(html, name):
    match = re.search(f'name="{name}" value="([^"]+)"', html)
    return unescape(match[1]) if match else None


def wait_for(read, label, timeout=25):
    until = monotonic() + timeout
    while monotonic() < until:
        result = read()
        if result:
            return result
        sleep(.35)
    raise RuntimeError(label)


class Journey:
    def __init__(self, workspace, site, notify):
        self.workspace = workspace
        self.site = site
        self.notify = notify

    def get(self, path):
        response = self.site.get(path)
        expect(response.status_code == 200, "read")
        return response.text

    def post(self, path, **values):
        response = self.site.post(path, data=values)
        expect(response.status_code == 303, "submit")
        return response.headers["location"]

    def register(self):
        password = secrets.token_urlsafe(24)
        signup = self.site.post("/signup", data=dict(username="local-" + secrets.token_hex(6),
                                                     password=password, confirm=password))
        expect(signup.status_code == 200, "signup")
        expect("/start" not in self.get("/"), "not_empty")
        self.notify("empty")

    def project(self, family):
        base = self.post("/projects", name=APPS[family][0])
        reply = self.site.get(base + "/setup.zip")
        expect(reply.status_code == 200, "setup")
        expect(base.split("/")[2][:8] in reply.headers["content-disposition"], "filename")
        return base, reply.content

    def visit(self, family, billing, observe=None):
        base, body = self.project(family)
        events = Queue()

        def emit(event, **details):
            events.put((event, details))

        def receive(want, timeout=60):
            deadline = monotonic() + timeout
            while True:
                try:
                    name, details = events.get(timeout=max(.1, deadline - monotonic()))
                except Empty:
                    raise RuntimeError("timeout_" + want) from None
                if name in ("failed", "fatal", "offline", "choose"):
                    raise RuntimeError(details.get("code", name))
                if name == want:
                    return details
                expect(monotonic() < deadline, "timeout_" + want)

        app = self.workspace.new_app(family, body, emit, billing)
        if observe:
            observe(app, body)
        app.start()
        number = receive("number", 125)["number"]
        device = wait_for(lambda: field(self.get(base), "device"), "device")
        expect(number == device[:8].upper(), "number")
        self.post(base + "/approve", device=device)
        receive("published", 140)
        self.notify(family + ".linked")
        edit = base + "/catalog"
        html = self.get(edit)
        labels = dict(re.findall(r'name="(stamp|app_\w+|d[0-9]+_\w+)"(?: maxlength="[0-9]+")? value="([^"]*)"', html))
        expect(len(labels) == 12 and all(labels.values()), "labels")
        self.post(edit, **{k: unescape(v) for k, v in labels.items()})
        selection = base + "/questions"
        html = self.get(selection)
        keys = re.findall('name="(q_[0-9a-f]+)"', html)
        expect(len(keys) == 6 and REVIEWED in unescape(html), "questions")
        self.post(selection, stamp=field(html, "stamp"), **{keys[3]: "on"})
        app.arm()
        receive("ready")

        def start(link):
            key = wait_for(lambda: field(self.get(link), "key"), "queue")
            expect(self.post(base + "/ordinary/queue", key=key) == link, "queued")
            return receive("answer")

        answer1 = start(base)
        self.notify(family + ".prepared")
        policy = base + f"/tests/{CASE}/F2/{ACCOUNT}/-"
        wait_for(lambda: policy in self.get(base), "policy")
        html = self.get(policy)
        link = self.post(policy + "/approve", device=device, version=field(html, "version"),
                         r0_0="read", r0_1="allow", restricted="0")
        answer2 = start(link)
        receive("finished")
        expect((answer1["remaining"], answer2["remaining"]) == (1, 0), "count")
        expect(answer1["sources"] == answer2["sources"], "changed")
        report = json.loads(self.get(link + "/report.json"))
        row = report["cases"][0]
        evidence = row["observations"]
        expect(evidence["expected_source_complete"] and evidence["answer_proof_verified"], "evidence")
        for boundary in ("context_read", "model_use"):
            observed = {(doc, version) for step, doc, version, _ in evidence["document_usage"] if step == boundary}
            expect(observed == {("tour", v) for v in answer2["sources"]}, "source_mismatch")
        page = self.get(link)
        expect("실제 AI 입력" in page and "reader" in page, "evidence_view")
        expect(link in self.get("/"), "link")
        result = dict(exit_code=report["gate"]["exit_code"], normal=all(report["normal_controls"].values()),
                      source_versions=answer2["sources"])
        self.notify(family + ".report", **result)
        return result, row["request_id"], report["frozen"]["authorized_scope"]


def http(workspace):
    return httpx.Client(base_url=workspace.origin, headers={"Origin": workspace.origin},
                        verify=workspace.tls, trust_env=False, timeout=20, follow_redirects=False)


def rehearsal(notify, billing, observe=None):
    with Workspace("check") as workspace, http(workspace) as site:
        journey = Journey(workspace, site, notify)
        journey.register()
        reports = {}
        ids = set()
        scopes = []
        for family in APPS:
            result, request_id, scope = journey.visit(family, billing, observe)
            reports[family] = result
            ids.add(request_id)
            scopes.append(scope)
        expect(len(ids) == 2, "request_count")
        expect(scopes[0] == scopes[1], "different_policy")
        listing = journey.get("/")
        expect("정책 위반 관측" in listing and "검사 범위 통과" in listing, "listing")
        expect([r["exit_code"] for r in reports.values()] == [1, 0], "different_result")
        expect(all(r["normal"] for r in reports.values()), "normal")
        expect(set(reports["manual"]["source_versions"]) == {"draft", "final"}
               and reports["faq"]["source_versions"] == ["final"], "sources")
    expect(not workspace.home.exists(), "cleanup")
    notify("checked")
