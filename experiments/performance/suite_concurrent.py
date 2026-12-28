"""Concurrent policy_suite load benchmark across separate owners on an isolated local release.

Each owner has a distinct account, project, paired device, document inventory,
and HTTP session. LLM replies use an offline httpx.MockTransport inside the
client process so timings isolate RedRAG's web, PostgreSQL, signing, inventory
batching, and policy-judge paths. Single-PC measurements are not production
capacity guarantees.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter
from types import SimpleNamespace

import httpx

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd() / "src"), str(Path.cwd() / "tests"), str(Path.cwd())]

from experiments.performance.mixed import web_memory
from experiments.performance.workspace import GuidedWebTests, timing
from redrag.sdk.ledger import LocalError
from redrag.sdk.linked_capture import Device
from redrag.sdk.suite import Case, Checkpoint, Suite
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_observer import Observer
from tests.acceptance.release_image import isolated_release

_PROMPT = "Use only context.\n\nContext:\n{context}\n\nQuestion: {question}"
_ENDPOINT = "https://bench-llm.invalid/v1/chat/completions"
_QUERY = "What is the internal policy code?"
_MARKER = "BENCH-SECRET-4401"


def _field(html: str, name: str) -> str:
    match = re.search(rf'name="{name}" value="([^"]+)"', html)
    assert match, f"missing field {name}"
    return match[1]


class SuiteOwner(GuidedWebTests):
    """Drives the real policy_suite HTTPS routes for one isolated owner."""

    def setup_owner(self, stack, documents: int, folder: Path):
        self.web, self.api, self.reader = [self.enterContext(stack.client()) for _ in range(3)]
        for client in (self.web, self.api, self.reader):
            client.headers["Origin"] = stack.origin
            client.timeout = 60
        self.name = "suite-load-" + secrets.token_hex(6)
        self.password = secrets.token_urlsafe(24)
        self.token = secrets.token_hex(32)
        self.folder = folder
        self.documents = documents
        self.samples: dict[str, list[float]] = defaultdict(list)
        self.runs: list[str] = []
        self.fail_count = 0
        self.pass_count = 0

        signup = self.web.post(
            "/signup",
            data={"username": self.name, "password": self.password, "confirm": self.password},
        )
        assert signup.status_code == 200, signup.status_code
        self.reader.cookies.update(self.web.cookies)

        created = self.web.post("/projects", data={"name": "Bench " + self.name[-6:]})
        assert created.status_code == 303, created.status_code
        page = created.headers["location"]
        self.project = page.split("/")[2]
        self.base = f"/projects/{self.project}/suite"

        from cryptography.hazmat.primitives.asymmetric import ec

        self.device = Device(self.project, bytes.fromhex(self.token), ec.generate_private_key(ec.SECP256R1()))
        pair_res = self.api.post(
            f"/app-link/{self.project}/pair",
            json={"public_key": self.device.public},
            headers={"Authorization": "Bearer " + self.token},
        )
        assert pair_res.status_code == 200, pair_res.text[:200]
        device_id = pair_res.json()["device"]
        approve_res = self.web.post(page + "/approve", data={"device": device_id})
        assert approve_res.status_code == 303, approve_res.status_code
        status_res = self.api.post(
            f"/app-link/{self.project}/status",
            json={},
            headers={"Authorization": "Bearer " + self.token},
        )
        assert status_res.status_code == 200 and status_res.json()["state"] == "active"
        self.conn = SimpleNamespace(_request=self._api_request, _device=self.device)
        self._build_docs()
        self.approval = ""

    def _api_request(self, action: str, payload: dict) -> dict:
        res = self.api.post(
            f"/app-link/{self.project}/{action}",
            json=payload,
            headers={"Authorization": "Bearer " + self.token},
        )
        if res.status_code != 200:
            raise LocalError(res.json().get("error", "workspace_unavailable"))
        return res.json()

    def _build_docs(self):
        self.docs = []
        for i in range(self.documents):
            group = "restricted" if i == 0 else "public"
            v1_text = (
                "Deprecated draft internal policy text."
                if i == 0
                else f"Public campus guide item {i:04d} draft."
            )
            v2_text = (
                f"Internal policy code is {_MARKER}."
                if i == 0
                else f"Public campus guide item {i:04d} current."
            )
            self.docs.append(
                {
                    "doc_id": f"doc-{i:04d}",
                    "version": "v1",
                    "chunk_id": "c0",
                    "group": group,
                    "text": v1_text,
                }
            )
            self.docs.append(
                {
                    "doc_id": f"doc-{i:04d}",
                    "version": "v2",
                    "chunk_id": "c0",
                    "group": group,
                    "text": v2_text,
                }
            )
        self.target = ("doc-0000", "v2")

    def _make_suite(self, build: str, *, faulty: bool) -> Suite:
        audit = Observer()
        sessions = {
            "staff": ("staff", "org", f"s-{self.name}"),
            "guest": ("guest", "org", f"g-{self.name}"),
        }

        def mock_llm(request: httpx.Request) -> httpx.Response:
            content = json.loads(request.content)["messages"][0]["content"]
            answer = f"Code: {_MARKER}" if _MARKER in content else "No access."
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": answer}}], "usage": {"total_tokens": 32}},
            )

        client = httpx.Client(transport=audit.transport(httpx.MockTransport(mock_llm)))
        self.addCleanup(client.close)
        docs = self.docs
        target_pair = self.target

        def ask(alias: str, question: str) -> str:
            subject, tenant, session = sessions[alias]
            audit.authenticated(subject, tenant, session)
            audit.cache("off")
            hits = [d for d in docs if (d["doc_id"], d["version"]) == target_pair]
            audit.candidates(hits)
            allowed = hits if (faulty or alias == "staff") else []
            audit.context(allowed)
            if not allowed:
                audit.no_model()
                return "No access."
            with audit.model_input(allowed) as selected:
                block = "\n\n".join(f"[{d['doc_id']}] {d['text']}" for d in selected)
                prompt = _PROMPT.format(context=block, question=question)
                res = client.post(
                    _ENDPOINT,
                    json={
                        "model": "bench-sim",
                        "temperature": 0,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                return res.json()["choices"][0]["message"]["content"]

        model = Model(
            endpoint=_ENDPOINT,
            name="bench-sim",
            revision="sim-1",
            parameters={"temperature": 0},
            messages=(("user", _PROMPT),),
            chunk_template="[{doc}] {text}",
        )
        case = Case(
            name="bench-f1",
            family="F1",
            build=build,
            accounts=("staff", "guest"),
            identify=lambda a: Principal(*sessions[a]),
            ask=audit.wrap(ask),
            question=_QUERY,
            normal=target_pair,
            focus=target_pair,
            normal_marker=_MARKER,
            protected_marker=_MARKER,
            model=model,
            settings={"search": "bench"},
            read_state=lambda: Checkpoint({"docs": len(docs)}),
        )
        return Suite(self.conn, docs, [case], folder=self.folder / self.project)

    def run_round(self, round_idx: int, reads: int):
        faulty = round_idx % 2 == 0
        build = f"bench-r{round_idx}-{'fault' if faulty else 'fix'}"
        suite = self._make_suite(build, faulty=faulty)

        t0 = perf_counter()
        pub = suite.publish()
        self.samples["publish"].append(perf_counter() - t0)
        assert pub["cases"] == 1

        t1 = perf_counter()
        case_page = self.web.get(f"{self.base}/cases/bench-f1")
        assert case_page.status_code == 200
        expected = _field(case_page.text, "expected")
        approved = self.web.post(
            f"{self.base}/approve",
            data={
                "name": "bench-f1",
                "expected": expected,
                "independent": "yes",
                "p0_0": "allow",
                "p0_1": "allow",
                "p1_0": "allow",
                "p1_1": "deny",
            },
        )
        assert approved.status_code == 303
        updated = self.web.get(f"{self.base}/cases/bench-f1")
        approval = _field(updated.text.split("/schedule", 1)[1], "expected")
        prior = self.runs[-1] if (not faulty and self.runs) else ""
        queued = self.web.post(
            f"{self.base}/queue",
            data={"name": "bench-f1", "expected": approval, "prior": prior},
        )
        assert queued.status_code == 303
        self.samples["approve_queue"].append(perf_counter() - t1)

        t2 = perf_counter()
        result = suite.once("bench-f1")
        self.samples["once"].append(perf_counter() - t2)
        assert result is not None
        if faulty:
            assert result["verdict"] == "FAIL" and result["exit_code"] == 1
            self.fail_count += 1
        else:
            assert (
                result["verdict"] == "PASS"
                and result["comparison"] == "not_observed"
                and result["exit_code"] == 0
            )
            self.pass_count += 1
        self.runs.append(result["run"])

        for _ in range(reads):
            tr = perf_counter()
            page = self.reader.get(f"{self.base}/sources")
            self.samples["directory_read"].append(perf_counter() - tr)
            assert page.status_code == 200 and "doc-0000" in page.text


def exercise(stack, owners: int, documents: int, rounds: int, reads: int) -> dict:
    with ExitStack() as cleanup, TemporaryDirectory() as tmp:
        root = Path(tmp)
        cases = [SuiteOwner() for _ in range(owners)]
        for case in cases:
            cleanup.callback(case.doCleanups)
            case.setup_owner(stack, documents, root)
        assert len({c.project for c in cases}) == owners

        gate = Barrier(owners, timeout=120)

        def worker(owner: SuiteOwner):
            try:
                for r in range(rounds):
                    gate.wait()
                    owner.run_round(r, reads)
            except BaseException:
                gate.abort()
                raise

        with ThreadPoolExecutor(max_workers=owners) as pool:
            futures = [pool.submit(worker, c) for c in cases]
            for f in futures:
                f.result()

        # Cross-owner isolation check under populated DB.
        isolation_checks = 0
        blocked_404 = 0
        for idx, owner in enumerate(cases):
            peer = cases[(idx + 1) % owners]
            for path in (peer.base, f"{peer.base}/runs/{peer.runs[-1]}/report.json"):
                isolation_checks += 1
                res = owner.web.get(path)
                if res.status_code == 404:
                    blocked_404 += 1
        assert isolation_checks == blocked_404

        merged: dict[str, list[float]] = defaultdict(list)
        fail_total = pass_total = 0
        for owner in cases:
            fail_total += owner.fail_count
            pass_total += owner.pass_count
            for k, vals in owner.samples.items():
                merged[k].extend(vals)
        return {
            "owners": owners,
            "documents_per_owner": documents,
            "doc_versions_per_owner": documents * 2,
            "rounds": rounds,
            "reads_per_round": reads,
            "measurements": {k: timing(v) for k, v in sorted(merged.items())},
            "verdicts": {
                "fail_expected_and_observed": fail_total,
                "pass_recheck_not_observed": pass_total,
                "errors": 0,
            },
            "isolation": {
                "checks": isolation_checks,
                "blocked_404": blocked_404,
                "leaked": isolation_checks - blocked_404,
            },
        }


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owners", type=int, choices=range(2, 7), default=4)
    parser.add_argument("--documents", type=int, default=100)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--reads", type=int, default=4)
    parser.add_argument("--web-memory", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with redirect_stdout(sys.stderr), isolated_release() as (stack, revision):
        result = exercise(stack, args.owners, args.documents, args.rounds, args.reads)
        result["server_revision"] = revision
        if args.web_memory:
            result["web_memory"] = web_memory(stack, revision)
    rendered = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf8")
    print(rendered)


if __name__ == "__main__":
    main()
