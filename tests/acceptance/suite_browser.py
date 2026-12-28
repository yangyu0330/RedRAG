"""Responsive UI acceptance on a fresh local HTTPS origin. Requires Playwright and Edge."""

from pathlib import Path
from time import monotonic

from deploy.loopback import certificates


def check(site, home, stack, base, before, after, folder):
    pages = {
        "overview": base,
        "policy": base + "/cases/campus",
        "violation": base + "/runs/" + before,
        "fixed": base + "/runs/" + after,
        "usage": base + "/usage",
        "team": base + "/team",
        "billing": base + "/billing",
        "guide": "/suite-guide",
        "privacy": "/privacy",
        "account": "/account/data",
        "shared": "/shared",
        "start": base.removesuffix("/suite") + "/start",
    }
    visit(site, home, stack, pages, folder, base=base)


def check_directory(site, home, stack, base, folder):
    """Use the UI after the changed inventory, before the next publication."""

    def inspect(page, name, width, folder):
        def fits():
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), width

        def rows():
            return page.locator(".source-browser tbody tr")

        def click(link):
            with page.expect_navigation(wait_until="load") as loaded:
                link.click()
            assert loaded.value.status == 200
            fits()

        fits()
        assert rows().count() == 50
        assert "19,998" in page.locator(".source-pager").first.inner_text()
        page.screenshot(path=str(folder / f"{name}-{width}.png"))
        click(page.get_by_role("link", name="다음", exact=True).first)
        assert "51–100" in page.locator(".source-pager").first.inner_text()
        click(page.get_by_role("link", name="이전", exact=True).first)
        click(page.get_by_role("link", name="추가·변경만 보기", exact=True))
        assert rows().count() == 4
        assert rows().filter(has_text="book-9").count() == 2
        assert rows().filter(has_text="book-3").count() == 2
        click(page.locator('.source-metrics a[href$="change=group"]'))
        assert rows().count() == 2 and rows().filter(has_text="그룹 이동").count() == 2
        page.locator('[name="doc"]').fill("book-3")
        page.locator('[name="version"]').fill("current")
        page.locator('[name="category"]').select_option("changed")
        click(page.locator(".source-filters button"))
        assert rows().count() == 1
        assert rows().first.locator("td").all_text_contents() == [
            "book-3",
            "current",
            "changed",
            "3",
            "그룹 이동",
        ]
        page.screenshot(path=str(folder / f"{name}-match-{width}.png"))
        click(page.locator(".source-filters a"))
        assert rows().count() == 50
        page.locator('[name="doc"]').fill("book-0")
        click(page.locator(".source-filters button"))
        assert rows().count() == 0 and "검색 결과 0개" in page.locator(".source-pager").inner_text()
        assert "Entry " not in page.locator("main").inner_text()

    visit(site, home, stack, {"sources": base + "/sources"}, folder, inspect=inspect)


def visit(site, home, stack, pages, folder, *, base=None, inspect=None):
    """Verify the pinned loopback origin and viewport on all acceptance pages."""
    from playwright.sync_api import sync_playwright

    origin = str(site.base_url).rstrip("/")
    assert origin.startswith("https://127.0.0.1:")
    if stack:
        *_, pin = certificates(stack[0].home / "certificates", caddy=True)
    else:
        *_, pin = certificates(home)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    started = monotonic()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="msedge", headless=True, args=["--ignore-certificate-errors-spki-list=" + pin]
        )
        try:
            context = browser.new_context(locale="ko-KR", reduced_motion="reduce")
            context.add_cookies(
                [
                    {"name": c.name, "value": c.value, "url": origin, "secure": True, "httpOnly": True}
                    for c in site.cookies.jar
                ]
            )
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(type(e).__name__))
            external = []

            def only_local(route):
                if not route.request.url.startswith(origin + "/"):
                    external.append(route.request.resource_type)
                    route.abort()
                    return
                route.continue_()

            context.route("**/*", only_local)
            overflow = []
            for width in (1360, 390, 320):
                page.set_viewport_size({"width": width, "height": 880})
                for name, path in pages.items():
                    response = page.goto(origin + path, wait_until="load")
                    assert response.status == 200 and page.url == origin + path, (
                        width,
                        name,
                        response.status,
                    )
                    assert page.locator("main h1").count() == 1
                    if name in ("account", "shared"):
                        assert page.locator('nav [aria-current="page"]').get_attribute("href") == path
                    if name == "account":
                        page.locator("main details").first.locator("summary").click()
                        assert page.locator('input[name="confirmation"]').is_visible()
                    if inspect:
                        inspect(page, name, width, folder)
                    elif width != 320:
                        page.screenshot(path=str(folder / f"{name}-{width}.png"))
                    if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
                        overflow.append((name, width))
                    if name == "policy":
                        assert page.locator('[name="p0_0"]').input_value() == "allow"
                    if name == "violation":
                        assert "모델 입력" in page.locator("main").inner_text()
                    if name == "fixed":
                        assert "이전 위반 미관찰" in page.locator("main").inner_text()
                    if width == 390 and name == "overview":
                        toggle = page.locator(".nav-toggle")
                        assert toggle.is_visible()
                        toggle.click()
                        assert toggle.get_attribute("aria-expanded") == "true"
                        page.locator('nav a[href$="/suite/team"]').click()
                        assert page.url == origin + base + "/team"
            assert not overflow, overflow
            assert not errors and not external, (errors, external)
            print(
                "Browser",
                browser.version,
                "views",
                len(pages) * 3,
                "in",
                round(monotonic() - started, 2),
                "s",
                flush=True,
            )
        finally:
            browser.close()
