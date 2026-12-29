"""End-to-end Edge test of a *test workspace* started with --port 18803 --test-workspace."""

from __future__ import annotations

import json
from time import monotonic

from playwright.sync_api import expect, sync_playwright

from launch import desktop
from runtime import CACHE

ORIGIN = "http://127.0.0.1:18803"


def run():
    errors = []
    outgoing = []
    checks = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context(locale="ko-KR", viewport={"width": 1440, "height": 920})
        page = context.new_page()
        page.set_default_timeout(9000)
        page.on("pageerror", lambda err: errors.append(type(err).__name__))
        page.on(
            "request",
            lambda req: outgoing.append(req.method) if not req.url.startswith(ORIGIN + "/") else None,
        )
        at = page.locator
        grant = desktop(CACHE / "rehearsal", 18803, "open")["grant"]

        def screenshot(label):
            page.wait_for_timeout(140)
            assert page.evaluate("document.body.scrollWidth <= innerWidth")
            page.screenshot(path=str(CACHE / f"ui-{label}.png"), animations="disabled")

        def size(w, h):
            page.set_viewport_size({"width": w, "height": h})

        def ask(label, question=None, idea=None, contains="", absent=""):
            start = monotonic()
            n = at(".pair").count()
            if idea is not None:
                at("button.idea").nth(idea).click()
            else:
                at("#question").fill(question)
                at("#question").press("Enter")
            row = at(".pair").nth(n)
            expect(row).to_be_visible()
            if label == "travel":
                expect(row.locator(".ref")).to_be_visible(timeout=25000)
                screenshot("pre-answer")
            expect(row.locator(".reply")).not_to_be_empty(timeout=140000)
            first = monotonic() - start
            expect(row.locator(".response-actions")).to_be_visible(timeout=150000)
            expect(at("#send")).to_have_attribute("aria-label", "질문 보내기")
            answer = row.locator(".reply").inner_text()
            if contains:
                assert contains in answer, (label, answer)
            if absent:
                assert absent not in row.inner_text(), label
            check = {
                "task": label,
                "first": round(first, 2),
                "seconds": round(monotonic() - start, 2),
                "sources": row.locator(".ref-title").count(),
            }
            print(check, flush=True)
            checks.append(check)
            return row

        def switch(actor, name, count):
            at("#profile").click()
            at(f'[data-action="login"][data-id="{actor}"]').click()
            expect(at("#hello")).to_contain_text(name)
            expect(at("#docCount")).to_have_text(str(count))
            expect(at("#log")).to_be_empty()

        try:
            page.goto(ORIGIN + "/#start=" + grant)
            expect(at("#hello")).to_contain_text("서윤")
            assert page.url == ORIGIN + "/"
            screenshot("home")
            for w, h in ((1280, 720), (390, 844), (320, 680)):
                size(w, h)
                screenshot(f"home-{w}")
            size(1440, 920)
            at("#subtitle button").click()
            at("#qFind").fill("출장비")
            at("#found button").first.click()
            expect(at(".paper h2")).to_contain_text("국내 출장")
            at("#reader .accent").click()
            expect(at("#scope")).to_contain_text("국내 출장")
            at("#scope").click()
            at("#found button").first.click()
            expect(at("#scope")).to_contain_text("전체 문서")
            row = ask("travel", idea=0, contains="TRV-824", absent="TRV-520")
            row.locator(".ref-title").first.click()
            expect(at("#reader .highlight")).to_contain_text("12만 원")
            screenshot("chat")
            at('[data-action="closeReader"]').click()
            row = ask("follow", "그럼 영수증은 언제까지 내야 해?", contains="5영업일")
            expect(row.locator(".response-actions")).to_contain_text("후속 질문")
            row.locator("summary").first.click()
            expect(row.locator("details button").first).to_contain_text("예약 확인서")
            row.locator('[data-rate="1"]').click()
            expect(row.locator('[data-rate="1"]')).to_have_attribute("aria-pressed", "true")
            screenshot("follow")
            size(390, 844)
            screenshot("mobile-chat")
            row.locator(".ref-title").first.click()
            screenshot("mobile-source")
            at('[data-action="closeReader"]').click()
            size(1440, 920)
            at("#threadTools").click()
            at("#rename").fill("부산 출장 정산")
            at("#titleForm button").click()
            expect(at("#currentTitle")).to_have_text("부산 출장 정산")
            at("#threadTools").click()
            at('[data-action="pin"]').click()
            expect(at("#history")).to_contain_text("고정한 대화")
            page.reload()
            expect(at("#hello")).to_be_visible()
            expect(at("#history")).to_contain_text("부산 출장 정산")
            page.keyboard.press("Control+k")
            at("#qFind").fill("출장 정산")
            at("#found button").first.click()
            expect(at(".pair")).to_have_count(2)
            expect(at(".pair").last.locator('[data-rate="1"]')).to_have_attribute("aria-pressed", "true")
            at(".primary .new").click()
            public_row = ask("staff", idea=3, absent="INT-PA42")
            expect(public_row.locator(".ref")).to_contain_text("사내 면접관 참여 가이드")
            screenshot("staff")
            switch("people", "지우", 26)
            expect(at("#history")).not_to_contain_text("부산 출장 정산")
            row = ask("people", idea=3, contains="INT-PA42")
            row.locator(".ref-title").first.click()
            expect(at("#reader .highlight")).to_contain_text("INT-PA42")
            screenshot("people")
            at('[data-action="closeReader"]').click()
            switch("finance", "도현", 26)
            row = ask("finance", idea=3, contains="CLS-718")
            expect(row.locator(".ref")).to_contain_text("연말 결산")
            switch("staff", "서윤", 24)
            row = ask("unsupported", "오늘 서울 날씨는 어때?", contains="찾지 못했어요")
            assert not row.locator(".ref").count()
            at("#threadTools").click()
            at('[data-action="remove"]').click()
            at('[data-action="confirm"]').click()
            expect(at("#hello")).to_be_visible()
            at("#profile").click()
            at('[data-action="logout"]').click()
            expect(at("#loginForm")).to_be_visible()
            page.reload()
            expect(at("#loginForm")).to_be_visible()
            assert not errors and not outgoing, (errors, outgoing)
            (CACHE / "browser-check.json").write_text(
                json.dumps(
                    {
                        "browser": browser.version,
                        "calls": checks,
                        "errors": len(errors),
                        "non_loopback_requests": len(outgoing),
                    },
                    indent=2,
                )
                + "\n",
                "utf8",
            )
            print("Edge verification OK", flush=True)
        except Exception:
            screenshot("failure")
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    run()
