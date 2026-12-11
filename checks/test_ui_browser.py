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


def test_stats_layout_and_advanced_controls(page, origin):
    """Stats uses the shared Advanced mode and keeps long chart labels in view."""
    stats = {"version": "1.8.1", "library_games": 8, "library_on_disk": 5,
             "library_catalogued": 3, "wanted": 0,
             "grabbed_by_indexer": {"LongIndexerName" * 15: 12345}}
    update = {"running_version": "1.8.1", "check_status": {"state": "available"},
              "settings": {"update_channel_managed": True, "update_channel": "stable"}}
    page.route(f"{origin}/api/v1/stats", lambda route: route.fulfill(json=stats))
    page.route(f"{origin}/api/v1/update", lambda route: route.fulfill(json=update))
    page.route(f"{origin}/api/v1/game/roulette?*", lambda route: route.fulfill(
        json={"game": "Sample Game", "platform": "Sample Platform"}))
    page.goto(origin + "/#stats")
    toggle = page.locator("#stats-advanced-toggle")
    panel = page.locator("#stats-advanced-card")
    expect(toggle).to_have_text("Show Advanced")
    expect(panel).to_be_hidden()
    expect(page.locator("#stats-version")).to_have_text("Stable · 1.8.1")
    expect(page.locator("#stats-update-state")).to_contain_text("Update available")
    expect(page.get_by_role("link", name="Open Update")).to_have_attribute("href", "#update")
    chart = page.locator(".stats-chart-row").last
    expect(chart.locator("b")).to_have_text("12,345")
    assert chart.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    assert_shell_fits(page, "stats")
    toggle.press("Enter")
    expect(toggle).to_have_text("Hide Advanced")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(panel).to_be_visible()
    expect(panel.get_by_role("button", name="Audit", exact=True)).to_be_visible()
    expect(panel.get_by_role("button", name="Preview safe renames")).to_be_visible()
    initial_viewport = page.viewport_size
    if page.context.browser.browser_type.name == "webkit":
        for width, height in ((320, 568), (844, 390), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            assert_shell_fits(page, "stats")
            assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert chart.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.set_viewport_size(initial_viewport)
    expect(page.locator("#rl-out")).to_be_empty()
    page.get_by_role("button", name="Pick my next game").click()
    expect(page.locator("#rl-out")).to_contain_text("Sample Game")
    page.reload()
    expect(panel).to_be_visible()
    toggle.click()
    expect(panel).to_be_hidden()


def test_stats_retries_and_loads_without_update_metadata(page, origin):
    """A failed Stats request can be retried and optional Update data can fail."""
    attempts = 0

    def stats(route):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            route.fulfill(status=503, json={"error": "Unavailable"})
        else:
            route.fulfill(json={"version": "1.8.0", "wanted": 0})

    page.route(f"{origin}/api/v1/stats", stats)
    page.route(f"{origin}/api/v1/update", lambda route: route.fulfill(
        status=503, json={"error": "Unavailable"}))
    page.goto(origin + "/#stats")
    expect(page.get_by_role("heading", name="Couldn’t Load Stats")).to_be_visible()
    page.get_by_role("button", name="Try Again").click()
    expect(page.locator("#stats-version")).to_have_text("1.8")
    expect(page.locator("#stats-update-state")).to_contain_text("Update status unavailable")
    assert attempts == 2


def test_stats_resumes_running_maintenance(page, origin):
    """Reopening Stats resumes audit and rename progress without another POST."""
    finish = False
    audit_error = False
    audit_offline = False
    starts = []
    fail_once = set()

    def audit(route):
        if route.request.method == "POST":
            starts.append("audit")
        if audit_offline:
            route.fulfill(status=503, json={"error": "Temporarily unavailable"})
            return
        if "audit" in fail_once:
            fail_once.remove("audit")
            route.fulfill(status=503, json={"error": "Temporarily unavailable"})
            return
        if audit_error:
            route.fulfill(json={"status": "failed", "error": "Library folder unavailable"})
            return
        route.fulfill(json={"platform": "gba", "scanned": 4 if finish else 1,
                            "status": "done" if finish else "running"})

    def rename(route):
        if "rename" in fail_once:
            fail_once.remove("rename")
            route.fulfill(status=503, json={"error": "Temporarily unavailable"})
            return
        route.fulfill(json={"preview": {"platform": "gba",
                            "status": "done" if finish else "running",
                            "offset": 0, "scanned": 1 if finish else 0},
                            "manifests": []})

    def start_rename(route):
        starts.append("rename")
        route.fulfill(json={"error": "Unexpected restart"})

    page.route(f"{origin}/api/v1/audit", audit)
    page.route(f"{origin}/api/v1/audit/renames", rename)
    page.route(f"{origin}/api/v1/audit/renames/preview", start_rename)
    page.goto(origin + "/#stats")
    page.locator("#stats-advanced-toggle").click()
    expect(page.locator("#au-out")).to_contain_text("1 scanned")
    expect(page.locator("#rn-out")).to_contain_text("Checking files")
    page.goto(origin + "/#logs")
    fail_once.update(("audit", "rename"))
    page.goto(origin + "/#stats")
    expect(page.locator("#au-out")).to_contain_text("1 scanned")
    expect(page.locator("#rn-out")).to_contain_text("Checking files")
    assert not fail_once
    finish = True
    expect(page.locator("#au-out")).to_contain_text("4 scanned")
    expect(page.locator("#rn-out")).to_contain_text("1 candidate file")
    audit_error = True
    page.goto(origin + "/#logs")
    page.goto(origin + "/#stats")
    expect(page.locator("#au-out")).to_have_text("Library folder unavailable")
    audit_error = False
    audit_offline = True
    page.goto(origin + "/#logs")
    page.goto(origin + "/#stats")
    retry = page.locator("#au-out").get_by_role("button", name="Try Again")
    expect(retry).to_be_visible(timeout=11000)
    audit_offline = False
    retry.click()
    expect(page.locator("#au-out")).to_contain_text("4 scanned")
    assert starts == []
