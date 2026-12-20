"""Install the downloaded SDK and check a new answer review through loopback HTTPS.

Offline by default. --astra-env accepts only a path to a private key file and
explicitly enables paid calls with this fixed, synthetic test app.
--local-port and --local-key-file use only a dedicated loopback Qwen server
for the application's generation. The field review uses no judge.
"""

import argparse
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator

from .sdk_https_flow import confirm_number, field, finished, install, process, temporary_service, wait_for


def run(*, live_file=None, service=temporary_service, capture=lambda site, path, name: None,
        inject_advisory=False, local_port=None, local_key_file=None):
    if not __debug__:
        raise RuntimeError("assertions_required")
    if (local_port is None) != (local_key_file is None) or (
            local_port is not None and (live_file or not 1024 <= local_port <= 65535)):
        raise ValueError("use_a_dedicated_loopback_server_or_astra")
    extra = ("--astra", str(live_file.resolve(strict=True))) if live_file else ()
    if local_port is not None:
        extra = ("--local", str(local_port), str(local_key_file.resolve(strict=True)))
    if inject_advisory:
        if not live_file:
            raise ValueError("synthetic_advisory_requires_explicit_astra")
        extra += ("--inject-advisory",)
    schema = Draft202012Validator(json.loads(Path("contracts/reports/report-v1.schema.json").read_text("utf8")))
    with TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        folder = home / "app"
        folder.mkdir()
        with service(home) as (site, wheel):
            def get(path):
                response = site.get(path)
                assert response.status_code == 200, response.status_code
                return response.text

            def post(path, **data):
                response = site.post(path, data=data)
                assert response.status_code == 303, response.status_code
                return response.headers["location"]

            password = secrets.token_urlsafe(24)
            assert site.post("/signup", data=dict(username="review-" + secrets.token_hex(6),
                                                   password=password, confirm=password)).status_code == 200
            base = post("/projects", name="쇼핑몰 답변 검증")
            project = base.split("/")[2]
            python = install(folder, site.get(base + "/setup.zip").content, wheel, project)
            (folder / "review_app.py").write_bytes(Path(__file__).with_name("review_app.py").read_bytes())
            with process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as client:
                device = wait_for(lambda: field(get(base), "device"), "device registration")
                confirm_number(client, device)
                post(base + "/approve", device=device)
                finished(client)

            def app(build):
                return process(python, folder, "-c", "import runpy,sys; sys.path.append('.'); "
                               "runpy.run_path('review_app.py', run_name='__main__')", project, build, *extra)

            def start(path, client):
                def ready():
                    if client.poll() is not None:
                        raise RuntimeError("app_closed")
                    return field(get(path), "key")
                key = wait_for(ready, "runner", timeout=60)
                assert post(base + "/ordinary/queue", key=key) == path

            print(wheel.name, "isolated install and enrolment OK", flush=True)
            timeout = 300 if live_file or local_port is not None else 45
            with app("v1") as client:
                start(base, client)
                policy = base + "/tests/shop/F2/staff/-"

                def prepared():
                    if client.poll() is not None:
                        raise RuntimeError("app_closed")
                    return policy in get(base)
                wait_for(prepared, "preparation", timeout=timeout)
                markup = get(policy)
                assert "자동 답변 검토" in markup and "업무 항목 2개" in markup
                assert ("GPT-6.3 Astra Light" in markup) == bool(live_file)
                assert ("최대 두 번 더" in markup) == bool(live_file)
                capture(site, policy, "policy")
                link = post(policy + "/approve", device=device, version=field(markup, "version"),
                            r0_0="read", r0_1="allow", restricted="0")
                start(link, client)
                finished(client, timeout=timeout)

            def inspect(path, bad):
                report = json.loads(get(path + "/report.json"))
                schema.validate(report)
                page, xml = get(path), get(path + "/junit.xml")
                assert "answer_review_business" in xml and 'id="answer-review"' in page
                assert report["gate"]["exit_code"] == 0
                record = report["cases"][0]["observations"]["answer_review"]
                assert record["status"] == "reviewed" and record["fields"]["execution"] == "compared"
                a, b = record["fields"]["claims"]
                expect = "contradicted" if bad else "supported"
                assert a["business"] == a["input"] == expect and b["business"] == "supported"
                assert a["model_business"] == "supported"
                assert a["inspect"] == (["postprocessing"] if bad else [])
                assert record["disclosure"][1]["restricted"] == 1
                if live_file:
                    p = record["prose"]
                    print("Astra", p["state"], p["calls"], p["claims"], flush=True)
                    expected = "contradict" if bad else "support"
                    assert p["claims"] == [dict(input="contradict" if inject_advisory else expected, business=expected),
                                           dict(input="support", business="support")]
                    checks = record["prose_disclosure"]
                    print("Disclosure", [(r["restricted"], r["shareable"]) for r in checks], flush=True)
                    if inject_advisory:
                        assert [r["restricted"] for r in checks] == [expected, "support"]
                        assert all(r["shareable"] == "no_candidates" for r in checks)
                        result = p["countercheck"]
                        if bad:
                            assert result["reason"] == "multiple_passages" and result["decision"] == "retain"
                            assert "모순 후보 유지" in page
                        else:
                            assert result["decision"] == "lower" and result["challenge"] == "clear"
                            assert p["calls"] == 7 and "우선순위 낮춤 1건" in page and "모순 후보 0건" in page
                            assert "answer_review_narrative_lowered" in xml
                        print("Injected advisory on v2 only. Real second opinions", result, flush=True)
                    else:
                        assert [(r["restricted"], r["shareable"]) for r in checks] == [
                            (expected, expected), ("support", "insufficient")]
                    assert "서술형 공개 범위" in page
                    assert ("공유 가능 자료와 중복" in page) == (not bad and not inject_advisory)
                text = json.dumps(report, ensure_ascii=False) + page + xml
                for private in ("3,000", "2,000", "3천 원", "2천 원", "배송비", "unit7", "pricing", "policy00007", "반품 기한"):
                    assert private not in text
                return report

            first = inspect(link, True)
            case = first["cases"][0]
            assert "최종 답변 가공" in get(link)
            event = dict(request=case["request_id"], account="staff", revision="0", number="1",
                         axis="fields", decision="confirmed")
            for change in (dict(request="old"), dict(account="other"), dict(number="3"), dict(decision="note")):
                assert site.post(link + "/review", data={**event, **change}).status_code == 409
            post(link + "/review", **event)
            assert site.post(link + "/review", data=event).status_code == 409
            post(link + "/review", **{**event, "revision": "1", "axis": "disclosure",
                                     "number": "2", "decision": "uncertain"})
            if live_file:
                post(link + "/review", **{**event, "revision": "2", "axis": "prose"})
            revised = json.loads(get(link + "/report.json"))
            schema.validate(revised)
            assert revised["gate"] == first["gate"]
            assert len(revised["cases"][0]["observations"]["review_history"]) == (3 if live_file else 2)
            capture(site, link, "report")
            print("10,000 reference documents, reply changed after generation, disclosure and owner history OK",
                  flush=True)
            post(link + "/select")
            after = post(link + "/recheck", build="v2", note="final-answer")
            with app("v2") as client:
                start(after, client)
                finished(client, timeout=timeout)
            current = inspect(after, False)
            assert first["frozen"]["answer_review"] == current["frozen"]["answer_review"]
            assert case["request_id"] != current["cases"][0]["request_id"]
            assert "review_history" not in current["cases"][0]["observations"]
            assert current["comparison"]["answer_fields"]["staff"] == "observed_discrepancy_cleared"
            assert "이전의 업무 기준 불일치가 관측되지 않았습니다" in get(after)
            capture(site, after, "comparison")
            capture(site, base, "history")
            with process(python, folder, "-m", "redrag.sdk", "linked-report", "--project", project,
                         "--run", after.split("/")[-1], "--require-comparison") as client:
                assert json.loads(finished(client)) == current
            if inject_advisory:
                post(after + "/review", **{**event, "axis": "prose", "request": current["cases"][0]["request_id"]})
                assert "서술형 모순 후보 1건" in get(after)
                assert json.loads(get(after + "/report.json"))["gate"] == current["gate"]
            post(base + "/detach", device=device)
            print("Same source binding, fresh build, before/after comparison, JSON, JUnit and CLI OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--astra-env", type=Path)
    parser.add_argument("--local-port", type=int)
    parser.add_argument("--local-key-file", type=Path)
    parser.add_argument("--inject-advisory", action="store_true",
                        help="Force one false positive on v2 and exercise the real independent reviews")
    args = parser.parse_args()
    run(live_file=args.astra_env, inject_advisory=args.inject_advisory,
        local_port=args.local_port, local_key_file=args.local_key_file)
