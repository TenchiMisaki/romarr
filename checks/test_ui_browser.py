"""Exercise the shipped UI in desktop Chromium and mobile-sized WebKit."""

from http.server import ThreadingHTTPServer
import ipaddress
import os
import re
import socket
from threading import Thread
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from romarr import ui
from romarr.app import ROMarr, make_handler


@pytest.fixture
def origin(tmp_path, monkeypatch):
    """Use real empty-state API responses from a disposable loopback server."""
    connect = socket.socket.connect

    def loopback_only(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            if not ipaddress.ip_address(address[0]).is_loopback:
                raise OSError("External network disabled for UI tests")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_AUTH": "disabled"})
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture(params=["chromium", "webkit"])
def page(request, origin):
    with sync_playwright() as playwright:
        engine = request.param
        executable = os.environ.get("ROMARR_CHROMIUM_EXECUTABLE") if engine == "chromium" else None
        browser = getattr(playwright, engine).launch(executable_path=executable)
        device = playwright.devices["iPhone 13"] if engine == "webkit" else {"viewport": {"width": 1366, "height": 900}}
        context = browser.new_context(**device, service_workers="block")
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                      else route.abort())
        page = context.new_page()
        page.set_default_timeout(7000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            yield page
            assert not errors, errors
        finally:
            context.close()
            browser.close()


def assert_shell_fits(page, slug):
    main = page.locator("#main")
    expect(main).to_be_visible()
    bounds = main.evaluate("""element => {
        const {left, right} = element.getBoundingClientRect();
        return {left, right, viewport: document.documentElement.clientWidth};
    }""")
    assert bounds["left"] >= -1 and bounds["right"] <= bounds["viewport"] + 1, (slug, bounds)
    expect(page.locator("#cmd-trigger")).to_be_visible()


def test_all_sidebar_pages_can_be_opened(page, origin):
    """Exercise the actual sidebar on both viewport sizes."""
    page.goto(origin + "/#library")
    expect(page.locator("#nav-library")).to_have_attribute("aria-current", "page")
    for _, links in ui.NAV:
        for slug, _, _ in links:
            if page.locator("#sidebar-menu").is_visible():
                page.locator("#sidebar-menu").click()
            link = page.locator(f"#nav-{slug}")
            group = link.locator("xpath=ancestor::details[1]")
            if group.get_attribute("open") is None:
                group.locator("summary").click()
            link.click()
            expect(link).to_have_attribute("aria-current", "page")
            expect(page).to_have_url(re.compile(rf"#{slug}$"))
            expect(page.locator("#top h1")).not_to_be_empty()
            expect(page.locator("#page")).not_to_be_empty()
            assert_shell_fits(page, slug)


def test_update_buttons_and_read_only_preview(page, origin):
    """Cover the release selector and PR details without launching an update."""
    status = {
        "running_version": "1.8.1", "latest_version": "1.8.1", "update_available": False,
        "check_status": {"state": "current", "channel": "stable"},
        "install": {"kind": "docker", "can_apply": False},
        "settings": {"update_check": False, "update_channel": "stable"},
        "plugins": {},
    }
    pr = {"number": 42, "title": "Fixture PR", "author": "example",
          "url": "https://example.invalid/pull/42", "head": "a" * 40, "base": "b" * 40,
          "checks_passed": True, "checks": [{"name": "Tests", "conclusion": "success"}]}
    releases = {"items": [{"stage": "beta", "tag": "v1.9.0-beta.1", "name": "Beta fixture"}]}
    unexpected = []

    def handle(route):
        request = route.request
        url = urlsplit(request.url)
        if request.method == "GET":
            if url.path == "/api/v1/update":
                route.fulfill(json=status)
            elif url.path == "/api/v1/update/prs":
                route.fulfill(json={"items": [pr]})
            elif url.path == "/api/v1/update/releases":
                route.fulfill(json=releases)
            else:
                route.fallback()
        elif url.path == "/api/v1/update/pr" and request.method == "POST":
            assert request.post_data_json == {"number": 42}
            route.fulfill(json=pr)
        else:
            unexpected.append((request.method, url.path))
            route.abort()

    page.route("**/api/**", handle)
    page.goto(origin + "/#update")
    expect(page.locator("#up-check")).to_be_visible()
    page.locator("#up-advanced-toggle").click()
    expect(page.locator("#up-advanced-card")).to_be_visible()
    page.locator("#up-release-trigger").click()
    page.get_by_role("button", name="Beta", exact=True).click()
    expect(page.locator("#up-channel")).to_have_value("beta")
    page.locator("#up-releases").click()
    expect(page.locator("#up-release-list")).to_contain_text("1.9.0-beta.1")
    page.locator("#up-pr-list").click()
    page.get_by_role("button", name="Details for PR #42").click()
    expect(page.locator("#up-pr-result")).to_contain_text("All checks passed")
    expect(page.locator("#up-pr-apply")).to_have_count(0)
    assert page.locator("#up-update-heading").evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
    assert not unexpected


@pytest.mark.parametrize("width", [320, 768])
def test_health_advanced_card_matches_update_spacing(page, origin, width):
    """Keep Health's Advanced heading inset aligned with Update at narrow and wide widths."""
    page.set_viewport_size({"width": width, "height": 700})

    def opened_heading_insets(slug, prefix):
        page.goto(origin + "/#" + slug)
        if slug == "health":
            expect(page.locator("#health-recheck")).to_be_visible()
        # Advanced mode is shared across routes. Set it explicitly instead of
        # toggling transient aria state while a different page is mounting.
        page.evaluate("ROMTHEME.setUiMode('advanced')")
        expect(page.locator(f"#{prefix}-advanced-toggle")).to_have_attribute("aria-expanded", "true")
        card = page.locator(f"#{prefix}-advanced-card")
        expect(card).to_be_visible()
        assert_shell_fits(page, slug)
        assert page.locator("#page").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        return card.locator(":scope > h3").evaluate(
            "el => { const s = getComputedStyle(el); return [s.paddingLeft, s.paddingRight]; }"
        )

    expected = opened_heading_insets("update", "up")
    actual = opened_heading_insets("health", "health")
    assert actual == expected, f"Health Advanced heading padding at {width}px: {actual} != {expected}"
