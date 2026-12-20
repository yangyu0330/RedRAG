"""Measure the paired web flow with real PostgreSQL and a synthetic, in-process RAG app.

Run from a checkout. Set REDRAG_TEST_DATABASE_URL to a disposable loopback
database named redrag_perf. This creates a new account and keeps its test data.
The HTTP client is in-process, so figures exclude TLS, WAN and browser paint.
"""

import argparse
from collections import Counter
import cProfile
from datetime import date
from functools import partial
import json
from math import ceil
import os
from pathlib import Path
import platform
import pstats
import sys
from time import perf_counter, process_time
from unittest.mock import patch

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd() / "src"), str(Path.cwd() / "tests"), str(Path.cwd())]
from redrag.core import contracts
from redrag.sdk import Catalog
from redrag.sdk.answer_review import DisclosureRule, Document, Field, LinkedReview, Manifest, Page, Part, ReferenceBook
from redrag.service.guided_store import GuidedStore
from test_guided_evidence import local_model
from test_guided_web import GuidedWebTests


def timing(samples):
    times = sorted(samples)
    return {"n": len(times), **{f"p{p}_ms": round(1000 * times[ceil(p * len(times) / 100) - 1], 3)
                                for p in (50, 95)}}


def sample(call, iterations):
    call()
    times = []
    cpu = []
    for _ in range(iterations):
        cpu_start = process_time()
        start = perf_counter()
        call()
        times.append(perf_counter() - start)
        cpu.append(process_time() - cpu_start)
    statements = 0
    original = psycopg.Connection.execute
    original_check = contracts._check_structure
    policies = 0

    def check(value, version, name):
        nonlocal policies
        if (version, name) == ("v2", "policy"):
            policies += 1
        return original_check(value, version, name)

    def count(*args, **kwargs):
        nonlocal statements
        statements += 1
        return original(*args, **kwargs)

    with patch.object(psycopg.Connection, "execute", count), patch.object(contracts, "_check_structure", check):
        call()
    return dict(timing(times), cpu=timing(cpu), execute_calls=statements, policy_validations=policies)


def add_review(case):
    """Exercise one signed structured review and disclosure check per pair."""
    answer = "배송비는 3,000원입니다. 반품 기한은 7 일입니다."

    def model(prompt, question):
        response = local_model(prompt, question)
        return httpx.Response(200, request=response.request, json={"choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": answer}}]})

    case.host.model = model
    case.host.question = "배송비와 반품 기한은?"
    case.host.rows[1]["text"] = "배송비: 3000원. 반품 기한: 7 일"
    book = case.enterContext(ReferenceBook(project=case.project, collection="terms", groups=("shop",)))
    day = date(2026, 1, 1)
    doc = Document("guide", "shop", (Part("v2", "fee", "sku", "fee", 3000, day, None),
                                     Part("v2", "days", "sku", "days", 7, day, None)))
    book.sync(Manifest(1, None, 1, 1, 1, 1, 2), [Page(1, (doc,))])
    case.host.review = {"staff": case.enterContext(LinkedReview(
        project=case.project, collection="terms", revision=1, subject="staff", tenant_id="team",
        entity="sku", effective=day, source_entity=lambda row: "sku" if row["version"] == "v2" else "legacy",
        book=book, fields=(Field("fee", "배송비", "KRW"), Field("days", "반품 기한", "calendar_days")),
        rules=(DisclosureRule("shop", "fee", "shareable"), DisclosureRule("shop", "days", "restricted"))))}
    return answer


def prepare(case, documents, review):
    case.register()
    case.pair()
    answer = add_review(case) if review else "7"
    case.host.catalog = Catalog(case.host.rows + [
        {"doc_id": f"z{n:03}", "version": "v1", "text": f"Reference {chr(0xAC00 + n)}."}
        for n in range(2, documents)
    ])
    path = case.preview("F1")

    def approve(number):
        values = case.fields(path)
        for i in range(2, documents):
            values[f"r0_{i}"] = "allow"
            values[f"r1_{i}"] = "deny" if number & (1 << (i-2)) else "allow"
        response = case.post(path + "/approve", **values)
        case.assertEqual(response.status_code, 303)
        return response.headers["location"].split("/")[-1]

    return answer, approve


def seed(case, documents, runs, independent, review):
    answer, approve = prepare(case, documents, review)
    baseline = approve(0)
    guided = GuidedStore(case.store)
    expected = {}
    elapsed = []
    for index in range(runs):
        start = perf_counter()
        build = "v1" if independent else f"v{index + 1}"
        fixed = bool(index % 2)
        if not index:
            run = baseline
        elif independent:
            run = approve(index)
        else:
            run = guided.recheck(case.name, case.project, baseline, build, "document-selection")
        for actor in ("staff", "visitor"):
            case.assertEqual(case.submit("F1", actor, build, fixed=fixed, answer=answer)["run"], run)
        elapsed.append(perf_counter() - start)
        if not index and not independent:
            guided.select_reference(case.name, case.project, baseline)
        state = "not_requested" if independent or not index else ("not_observed" if fixed else "violations_observed")
        expected[run] = (int(not fixed), state)
    return guided, expected, elapsed


def concurrent_history(case, base, home, iterations, readers, expected):
    """Read one authenticated page over TLS from several simultaneous clients."""
    import ssl
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=home / "workspace-ca.pem")
    gate = Barrier(readers, timeout=30)
    cookies = dict(case.web.cookies)
    links = [f'{case.base}/runs/{run}' for run in list(reversed(expected))[:30]]

    def reader(_):
        with httpx.Client(base_url=base, verify=context, cookies=cookies, trust_env=False, timeout=30) as client:
            def fetch():
                start = perf_counter()
                response = client.get(case.base)
                end = perf_counter()
                case.assertEqual(response.status_code, 200)
                body = response.text
                case.assertTrue(all(link in body for link in links))
                return start, end

            fetch()
            gate.wait()
            return [fetch() for _ in range(iterations)]

    with ThreadPoolExecutor(max_workers=readers) as pool:
        calls = [t for batch in pool.map(reader, range(readers)) for t in batch]
    elapsed = max(end for _, end in calls) - min(start for start, _ in calls)
    return dict(readers=readers, requests_per_second=round(len(calls)/elapsed, 2),
                **timing([end - start for start, end in calls]))


def browser_history(case, iterations, expected, readers):
    """Optional local TLS and rendering measurements in a fresh, isolated Chromium."""
    from tempfile import TemporaryDirectory
    from playwright.sync_api import sync_playwright
    from deploy.loopback import certificates
    from tests.acceptance.sdk_https_flow import temporary_service

    with TemporaryDirectory() as folder, temporary_service(Path(folder)) as (client, _), sync_playwright() as pw:
        base = str(client.base_url).rstrip("/")
        case.assertRegex(base, r"^https://127\.0\.0\.1:[0-9]+$")
        *_, pin = certificates(Path(folder))
        browser = pw.chromium.launch(headless=True, args=["--ignore-certificate-errors-spki-list=" + pin])
        try:
            context = browser.new_context(locale="ko-KR")
            context.add_cookies([dict(name=c.name, value=c.value, url=base, secure=c.secure, httpOnly=True)
                                 for c in case.web.cookies.jar])
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda _: errors.append("script"))
            page.on("response", lambda response: errors.append(response.status) if response.status >= 400 else None)
            result = {"chromium": browser.version}
            for width in (1320, 390):
                page.set_viewport_size({"width": width, "height": 900})
                first_byte = []
                paint = []
                for i in range(iterations + 1):
                    response = page.goto(base + case.base, wait_until="load")
                    case.assertEqual(response.status, 200)
                    links = page.locator('section.linked-plan table a[href*="/runs/"]')
                    case.assertEqual(links.count(), min(len(expected), 30))
                    case.assertTrue(links.first.get_attribute("href").endswith(next(reversed(expected))))
                    page.wait_for_function("() => performance.getEntriesByName('first-contentful-paint').length > 0")
                    metrics = page.evaluate("""() => [
                        performance.getEntriesByType("navigation")[0].responseStart,
                        performance.getEntriesByName("first-contentful-paint")[0].startTime,
                        document.documentElement.scrollWidth - document.documentElement.clientWidth
                    ]""")
                    case.assertEqual(metrics[2], 0)
                    if i:
                        first_byte.append(metrics[0] / 1000)
                        paint.append(metrics[1] / 1000)
                result[str(width)] = dict(ttfb=timing(first_byte), fcp=timing(paint))
            if len(expected) > 30:
                page.get_by_text("이전 기록 더 보기", exact=True).click()
                page.wait_for_url(base + case.base + "?page=1")
                case.assertEqual(links.count(), min(len(expected) - 30, 30))
            case.assertFalse(errors)
        finally:
            browser.close()
        if readers:
            result["concurrent_https"] = concurrent_history(case, base, Path(folder), iterations, readers, expected)
        return result


def measure(case, documents, runs, iterations, profile, independent, review, browser, readers):
    guided, expected, writes = seed(case, documents, runs, independent, review)
    snapshot = partial(guided.snapshot, case.name, case.project)
    current = snapshot()
    case.assertEqual(current["more"], runs > 30)
    case.assertEqual([r["run_id"] for r in current["runs"]], list(reversed(expected))[:30])
    for row in current["runs"]:
        case.assertEqual((row["exit"], row["comparison"]), expected[row["run_id"]])
        if review:
            case.assertEqual(row["answer_review"]["compared"], 1)
            case.assertEqual(row["answer_review"]["restricted"], 1)
    with case.store._connect() as db:
        sizes = db.execute("""SELECT count(*) AS runs, sum(pg_column_size(frozen) + pg_column_size(attempts))
                              AS stored_bytes FROM redrag.guided_runs WHERE project_id=%s""",
                           (case.project,)).fetchone()
        pg = db.info.server_version
    case.assertEqual(sizes["runs"], runs)

    def history():
        response = case.web.get(case.base)
        case.assertEqual(response.status_code, 200)
        return len(response.content)

    if profile:
        profiler = cProfile.Profile()
        profiler.runcall(snapshot)
        pstats.Stats(profiler, stream=sys.stderr).strip_dirs().sort_stats("cumulative").print_stats(30)
    result = dict(python=platform.python_version(), postgres=pg, documents=documents,
                  independent=independent, review=review, **sizes,
                  page_states=Counter(r["comparison"] for r in current["runs"]),
                  response_bytes=history(), seed_pairs=timing(writes),
                  snapshot=sample(snapshot, iterations), history=sample(history, iterations),
                  projects=sample(partial(guided.projects, case.name), iterations))
    if browser:
        result["browser"] = browser_history(case, iterations, expected, readers)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=int, default=32)
    parser.add_argument("--runs", type=int, default=31)
    parser.add_argument("--iterations", type=int, default=30)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--browser", action="store_true", help="Also time Chromium over local HTTPS (requires Playwright)")
    parser.add_argument("--readers", type=int, default=0, help="Optional concurrent clients on that local HTTPS site")
    parser.add_argument("--review", action="store_true", help="Add a signed answer review to each normal request")
    parser.add_argument("--independent", action="store_true", help="Use distinct approved access policies")
    args = parser.parse_args()
    config = conninfo_to_dict(os.environ.get("REDRAG_TEST_DATABASE_URL", ""))
    if (config.get("host") not in ("127.0.0.1", "::1") or config.get("dbname") != "redrag_perf"
            or "hostaddr" in config or "service" in config):
        parser.error("Use a disposable loopback database named redrag_perf")
    if not (2 <= args.documents <= 128 and 1 <= args.runs <= 200 and 1 <= args.iterations <= 1000):
        parser.error("Use 2–128 documents, 1–200 runs and 1–1000 iterations")
    if args.independent and args.runs > 2 ** (args.documents - 2):
        parser.error("Increase --documents to allow a different policy per run")
    if args.readers and (not args.browser or not 1 <= args.readers <= 8):
        parser.error("Use --browser and 1–8 readers for concurrent HTTPS measurements")
    case = GuidedWebTests()
    try:
        case.setUp()
        print(json.dumps(measure(case, **vars(args)), indent=2))
    finally:
        case.doCleanups()


if __name__ == "__main__":
    main()
