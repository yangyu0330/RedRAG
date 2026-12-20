"""Concurrent histories and signed rechecks for separate owners on an isolated local release.

The web server and PostgreSQL run in Docker. Each owner has a unique project,
session and device. The synthetic SDK client runs in this checkout and uses an
HTTP mock in place of an LLM. There is deliberately no configurable target.
"""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
import json
from pathlib import Path
import re
import secrets
import sys
from threading import Barrier
from time import perf_counter

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd() / "src"), str(Path.cwd() / "tests"), str(Path.cwd())]

from experiments.performance.workspace import GuidedWebTests, prepare, timing
from test_guided_evidence import NormalApp
from deploy import release
from tests.acceptance.release_image import isolated_release


class Owner(GuidedWebTests):
    """Use the ordinary public endpoints for every action, including setup and comparison."""

    def connect(self, stack):
        self.web, self.client, self.reader = [self.enterContext(stack.client()) for _ in range(3)]
        for client in (self.web, self.client, self.reader):
            client.headers["Origin"] = stack.origin
            client.timeout = 60
        self.name = "load-" + secrets.token_hex(6)
        self.password = secrets.token_urlsafe(24)
        self.token = secrets.token_hex(32)
        self.host = NormalApp()
        self.runs = []
        self.samples = defaultdict(list)
        self.history = []

    def post(self, path, **fields):
        return self.web.post(path, data=fields)

    def send(self, action, **fields):
        return self.client.post(f"/app-link/{self.project}/{action}", json=fields,
                                headers={"Authorization": "Bearer " + self.token})

    def enroll(self, documents):
        self.answer, approve = prepare(self, documents, True)
        self.reader.cookies.update(self.web.cookies)
        self.baseline = f"{self.base}/runs/{approve(0)}"
        self.complete(self.baseline, "v1", False)
        self.assertEqual(self.post(self.baseline + "/select").status_code, 303)

    def seed(self):
        for _ in range(self.prefill - 1):
            self.write()
        self.read()
        self.assertEqual(self.history[-1], list(reversed(self.runs[-30:])))
        self.samples.clear()
        self.history.clear()

    def complete(self, link, build, fixed):
        for account in ("staff", "visitor"):
            record = self.submit("F1", account, build, fixed=fixed, answer=self.answer)
            self.assertEqual(record["run"], link.rsplit("/", 1)[1])
        self.runs.append(link)

    def write(self):
        build = f"v{len(self.runs) + 1}"
        fixed = bool(len(self.runs) % 2)
        start = perf_counter()
        response = self.post(self.baseline + "/recheck", build=build, note="document-selection")
        self.assertEqual(response.status_code, 303)
        link = response.headers["location"]
        self.assertTrue(link.startswith(self.base + "/runs/"))
        self.assertNotIn(link, self.runs)
        self.complete(link, build, fixed)
        submitted = perf_counter()
        self.samples["create_and_submit"].append(submitted - start)
        result = self.web.get(link + "/report.json")
        received = perf_counter()
        self.assertEqual(result.status_code, 200)
        report = result.json()
        self.assertEqual(report["gate"]["exit_code"], int(not fixed))
        self.assertEqual(report["comparison"]["state"], "not_observed" if fixed else "violations_observed")
        self.samples["report"].append(received - submitted)
        self.samples["through_report"].append(received - start)

    def read(self):
        start = perf_counter()
        response = self.reader.get(self.base)
        end = perf_counter()
        self.assertEqual(response.status_code, 200)
        page = response.text
        listing = page.split("<h2>검사 기록</h2>", 1)[1].split("</section>", 1)[0]
        links = re.findall(r'href="([^"]+/runs/[^"]+)"', listing)
        self.assertTrue(all(link.startswith(self.base + "/runs/") for link in links))
        self.history.append(links)
        self.samples["history"].append(end - start)

    def check_history(self, rounds, reads):
        # Each round starts only after the previous write returned its report.
        # A page can include the new head or omit it while it is being created.
        # It must never omit a completed write from a previous round.
        self.assertEqual(len(self.runs), self.prefill + rounds)
        self.assertEqual(len(self.history), rounds * reads)
        for index, links in enumerate(self.history):
            count = self.prefill + index // reads
            pages = [list(reversed(self.runs[max(0, i - 30):i])) for i in (count, count + 1)]
            self.assertIn(links, pages)

    def exercise(self, gate, rounds, reads, writing):
        try:
            for _ in range(rounds):
                gate.wait()
                if writing:
                    self.write()
                else:
                    for _ in range(reads):
                        self.read()
        except BaseException:
            gate.abort()
            raise


def exercise(stack, owners, documents, prefill, rounds, reads):
    with ExitStack() as cleanup, ThreadPoolExecutor(max_workers=2 * owners) as pool:
        cases = [Owner() for _ in range(owners)]
        for case in cases:
            cleanup.callback(case.doCleanups)
            case.prefill = prefill
            case.connect(stack)
            # Signup deliberately bounds simultaneous password hashing. This
            # benchmark starts with already enrolled owners and active devices.
            case.enroll(documents)
        list(pool.map(Owner.seed, cases))
        assert len({case.project for case in cases}) == owners
        assert len({case.device for case in cases}) == owners
        gate = Barrier(2 * owners, timeout=120)
        jobs = [pool.submit(case.exercise, gate, rounds, reads, writing)
                for case in cases for writing in (False, True)]
        for job in jobs:
            job.result()
        total = defaultdict(list)
        for case in cases:
            case.check_history(rounds, reads)
            for key, values in case.samples.items():
                total[key].extend(values)
            case.read()
            case.assertEqual(case.history[-1], list(reversed(case.runs[-30:])))
            # Verify all measured results again after traffic has settled, using
            # web JSON, device JSON and JUnit to detect lost or mismatched writes.
            for index, link in enumerate(case.runs[prefill:], prefill):
                fixed = bool(index % 2)
                case.report(link, int(not fixed), "not_observed" if fixed else "violations_observed")
        assert len(total["history"]) == owners * rounds * reads
        assert len(total["through_report"]) == owners * rounds
        return {key: timing(values) for key, values in sorted(total.items())}


def web_memory(stack, revision):
    """Read aggregate cgroup v2 figures only from this test's web container."""
    name = stack.check_profile() + "-web"

    def read(filename):
        return release.command("docker", "exec", name, "cat", "/sys/fs/cgroup/" + filename).decode().strip()

    peak = int(read("memory.peak"))
    events = {key: int(value) for key, value in (row.split() for row in read("memory.events").splitlines())}
    maximum = read("memory.max")
    restarts, killed = release.command(
        "docker", "inspect", "--format", "{{.RestartCount}} {{.State.OOMKilled}}", name).decode().split()
    if int(restarts) or killed != "false" or events["oom_kill"] or not stack.running(revision) or not stack.healthy():
        raise RuntimeError("Web process did not complete the workload cleanly")
    return dict(limit_bytes=None if maximum == "max" else int(maximum), peak_bytes=peak, events=events,
                restarts=int(restarts), oom_killed=False, healthy=True)


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owners", type=int, choices=range(2, 7), default=4)
    parser.add_argument("--documents", type=int, choices=(8, 32, 128), default=32)
    parser.add_argument("--prefill", type=int, default=31)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--reads", type=int, default=4)
    parser.add_argument("--web-memory", action="store_true", help="Check web container peak and restarts on cgroup v2")
    args = parser.parse_args()
    if not (2 <= args.prefill <= 60 and 1 <= args.rounds <= 30 and 1 <= args.reads <= 10):
        parser.error("Use 2–60 initial runs, 1–30 rounds and 1–10 reads per round")
    check_memory = vars(args).pop("web_memory")
    with redirect_stdout(sys.stderr), isolated_release() as (stack, revision):
        measures = exercise(stack, **vars(args))
        result = dict(server_revision=revision, **vars(args), measurements=measures)
        if check_memory:
            result["web_memory"] = web_memory(stack, revision)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
