"""End-to-end omitted-unit review. Local synthetic data. No remote model providers."""

from __future__ import annotations

import argparse
import json
import os
import secrets
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from jsonschema import Draft202012Validator

from redrag.core.answer_review import counts
from tests.acceptance.suite_release import get, post, service, web


def screenshots(folder, display, text=False):
    from tests.acceptance.suite_browser import visit

    def inspect(page, name, width, destination):
        if name == "history":
            panel = page.locator(".text-history" if text else ".unit-history")
            panel.locator("summary").click()
            expected = ["1건", "0건", "0건"] if text else ["1건", "1건", "1건"]
            assert panel.locator(".unit-checks dd").all_text_contents() == expected
            if text:
                assert "추가 설명 확인 1건" in panel.inner_text()
            else:
                assert "문서 버전과 색인" in panel.inner_text()
                assert ("최종 표시 형식" if display else "생성 지시") in panel.inner_text()
            assert not panel.evaluate("e => e.scrollWidth > e.clientWidth + 1")
            panel.screenshot(path=str(destination / f"{name}-{width}.png"))
            panel.locator("a").click()
            assert page.url.endswith("#answer-review")
            if text:
                page.locator("#answer-review .review-guide summary").click()
            assert ("뒤의 설명" if text else "최종 답변에 단위가 없습니다") in page.locator(
                "#answer-review"
            ).inner_text()
            return
        account = page.locator("main .review-account")
        assert account.count() == 1 and account.is_visible()
        if text:
            if name == "omitted":
                account.locator(".review-guide summary").click()
            assert ("뒤의 설명" in account.inner_text()) == (name == "omitted")
        elif name == "omitted":
            panel = account.locator(".unit-review")
            assert "최종 답변에 단위가 없습니다" in panel.inner_text()
            assert panel.locator(".unit-checks dd").all_text_contents() == ["다름", "같음", "같음"]
            if display:
                assert "앱의 최종 표시 형식" in panel.inner_text()
            else:
                panel.locator("summary").click()
                assert panel.locator("code").is_visible()
        else:
            expected = "이전 답변의 업무 판정은 보류" if display else "모델 호출 조건의 변경"
            assert expected in account.inner_text()
        assert "배송비" not in page.locator("main").inner_text()
        assert not account.evaluate("e => e.scrollWidth > e.clientWidth + 1")
        assert page.locator(".skip-link").evaluate("e => e.getBoundingClientRect().bottom <= 0")
        page.set_viewport_size(
            {"width": width, "height": max(int(account.bounding_box()["height"]) + 100, 880)}
        )
        account.screenshot(path=str(destination / f"{name}-{width}.png"))

    def capture(site, home, stack, before, after):
        paths = {"omitted": before, "restored": after, "history": before.rsplit("/runs/", 1)[0]}
        visit(site, home, stack, paths, folder, inspect=inspect)

    return capture


def run(*, image=False, local=False, display=False, capture=None, text=False):
    if not __debug__:
        raise RuntimeError("assertions required")
    if text and (display or local):
        raise ValueError("text scenario is synthetic only")
    extra = ()
    if local:
        assert os.environ["REDRAG_LOCAL_MODEL_ORIGIN"] == "http://127.0.0.1:18976"
        extra = (str(Path(os.environ["REDRAG_LOCAL_MODEL_KEYFILE"]).resolve(strict=True)),)
    schema = Draft202012Validator(
        json.loads(Path("contracts/reports/report-v1.schema.json").read_text("utf8"))
    )
    with TemporaryDirectory() as temp, service(Path(temp), image) as (site, wheel, _ca, stack):
        assert str(site.base_url).startswith("https://127.0.0.1:")
        print("SDK", sha256(wheel.read_bytes()).hexdigest(), "Qwen" if local else "synthetic", flush=True)
        folder = Path(temp) / "app"
        folder.mkdir()
        password = secrets.token_urlsafe(24)
        assert (
            site.post(
                "/signup",
                data={"username": "demo-" + secrets.token_hex(6), "password": password, "confirm": password},
            ).status_code
            == 200
        )
        base = post(site, "/projects", name="단위 표시 검토")
        project = base.split("/")[2]
        python = web.install(folder, site.get(base + "/setup.zip").content, wheel, project)
        (folder / "unit_app.py").write_bytes(Path(__file__).with_name("unit_app.py").read_bytes())
        with web.process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as client:
            device = web.wait_for(lambda: web.field(get(site, base), "device"), "device registration")
            web.confirm_number(client, device)
            post(site, base + "/approve", device=device)
            web.finished(client)
        print("First connection OK", flush=True)

        def app(build):
            return web.process(
                python,
                folder,
                "-c",
                "import runpy,sys; sys.path.append('.'); runpy.run_path('unit_app.py', run_name='__main__')",
                project,
                build,
                "text" if text else "display" if display else "prompt",
                *extra,
            )

        def start(path, child):
            def pending():
                assert child.poll() is None, "app terminated early"
                return web.field(get(site, path), "key")

            key = web.wait_for(pending, "runner", timeout=60)
            assert post(site, base + "/ordinary/queue", key=key) == path

        def check(path, original):
            missing = original and not text
            report = json.loads(get(site, path + "/report.json"))
            schema.validate(report)
            record = report["cases"][0]["observations"]["answer_review"]
            fields = record["fields"]
            page = get(site, path)
            xml = get(site, path + "/junit.xml")
            props = {p.attrib["name"]: p.attrib["value"] for p in ET.fromstring(xml).iter("property")}
            assert report["gate"]["exit_code"] == 0
            assert record["status"] == "reviewed" and fields["stage"] == "linked"
            assert props["answer_review_missing_units"] == str(int(missing))
            assert props["answer_review_numeric_differences"] == str(int(missing))
            assert props["answer_review_numeric_version_checks"] == str(int(missing))
            assert props["answer_review_display_unit_losses"] == str(int(missing and display))
            assert props["answer_review_numeric_input_matches"] == str(int(missing))
            assert counts(report)["held"] == int(original) and counts(report)["business"] == int(not original)
            assert props["answer_review_extra_text"] == str(int(text and original))
            if text and original:
                assert fields["execution"] == "partial" and not fields["claims"]
                assert fields["text_issue"] == "extra_text" and "unit_review" not in fields
                assert "추가 설명 확인 1건" in page and "뒤의 설명" in page
            elif missing:
                assert fields["execution"] == "partial" and not fields["claims"]
                assert fields["unit_review"] == {
                    "final": "missing",
                    "model": "explicit" if display else "missing",
                    "reason": "numbers_only",
                    "input": "equal",
                    "business": "different",
                    "model_to_final": "equal",
                    "source": "other_version",
                }
                assert "최종 답변에 단위가 없습니다" in page and "문서 버전과 색인 갱신" in page
                assert ("앱의 최종 표시 형식" if display else "field.unit_instruction()") in page
                assert "기준과 다른 숫자 1건" in page
                assert "문서 버전 확인 권장 1건" in page
            else:
                assert fields["execution"] == "compared" and "unit_review" not in fields
                assert fields["claims"][0]["business"] == "contradicted"
                assert "source_version" in fields["claims"][0]["inspect"]
                comparison = report["comparison"]
                if text:
                    assert "text_issue" not in fields
                    assert comparison["answer_fields"]["staff"] == "incomplete"
                elif display:
                    assert comparison["answer_fields"]["staff"] == "incomplete"
                    assert "이번 답변에 표시됐습니다" in page and "이전 답변의 업무 판정은 보류" in page
                else:
                    assert (
                        comparison["state"] == "held"
                        and comparison["answer_fields"]["staff"] == "not_comparable"
                    )
                    assert comparison["condition_change_reasons"] == ["condition_changed:transport"]
                    assert "모델 호출 조건의 변경" in page
                    assert "이번 답변에 표시됐습니다" not in page
            visible = json.dumps(report, ensure_ascii=False) + page + xml
            for hidden in ("배송비", "faqitem0002", "1200원", "1300원", "숫자원", "pricing", "평일 기준"):
                assert hidden not in visible
            assert all(code not in json.dumps(record) for code in ("1200", "1300"))
            return report

        with app("v1") as client:
            start(base, client)
            policy = base + "/tests/shop/F2/staff/-"

            def prepared():
                assert client.poll() is None, "preparation failed"
                return policy in get(site, base)

            web.wait_for(prepared, "preparation", timeout=240)
            before = post(
                site,
                policy + "/approve",
                device=device,
                version=web.field(get(site, policy), "version"),
                r0_0="read",
                r0_1="allow",
                restricted="0",
            )
            start(before, client)
            web.finished(client, timeout=240)
        first = check(before, True)
        print("Original hold, HTML, JSON, JUnit and policy independence OK", flush=True)
        post(site, before + "/select")
        after = post(site, before + "/recheck", build="v2", note="final-answer")
        with app("v2") as client:
            start(after, client)
            web.finished(client, timeout=240)
        second = check(after, False)
        assert first["frozen"]["answer_review"] == second["frozen"]["answer_review"]
        assert first["cases"][0]["request_id"] != second["cases"][0]["request_id"]
        assert check(before, True) == first
        history = get(site, base)
        assert ("답변 표현을 확인할 검사 1건" if text else "단위 점검이 필요한 검사 1건") in history
        assert before + "#answer-review" in history and after + "#answer-review" not in history
        if capture:
            capture(site, Path(temp), stack, before, after)
        post(site, base + "/detach", device=device)
        print(
            "Extra condition removed" if text else "Display correction" if display else "Changed prompt held",
            "Unit shown, genuine discrepancy still visible, history preserved, no false clearance OK",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", action="store_true")
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--display", action="store_true")
    parser.add_argument("--text", action="store_true")
    parser.add_argument("--browser", type=Path)
    args = parser.parse_args()
    capture = screenshots(args.browser, args.display, args.text) if args.browser else None
    run(image=args.image, local=args.local, display=args.display, capture=capture, text=args.text)
