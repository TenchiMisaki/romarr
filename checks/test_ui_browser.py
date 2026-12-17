"""Exercise the shipped UI in desktop Chromium and mobile-sized WebKit."""

from http.server import ThreadingHTTPServer
import ipaddress
import os
import re
import socket
import zipfile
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


def assert_advanced_insets(page, card_id):
    """Shared Advanced headings and sections match the regular card inset."""
    card = page.locator(card_id)
    expect(card).to_be_visible()
    original = page.viewport_size
    try:
        for width in (320, 540, 541, 844, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            expected = "14px" if width <= 540 else "18px"
            elements = card.locator(":scope > h3, :scope > .status-section, :scope > .update-advanced-section")
            assert elements.count() > 1
            for element in elements.all():
                expect(element).to_have_css("padding-left", expected)
                expect(element).to_have_css("padding-right", expected)
    finally:
        page.set_viewport_size(original)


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
    assert_advanced_insets(page, "#up-advanced-card")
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


def test_health_ui_preserves_existing_actions_and_responsive_layout(page, origin):
    """Run Health in both supported browser engines using the existing API schema."""
    report = {"status": "error", "checks_run": 14, "took_seconds": 0.2,
              "generated_at": "2026-12-16T20:00:00Z", "backup": {"exists": False},
              "findings": [{"id": "unreachable:client:qb", "title": "qBittorrent is not answering",
                            "severity": "error", "explanation": "Could not connect.",
                            "fix": "Check the connection.", "detail": "Connection refused",
                            "fixes": [{"id": "retest-client:qb", "label": "Test again", "destructive": False}]}]}
    doctor = {"ok": True, "root": "/library", "total_files": 4, "health_score": 90, "truncated": False,
              "summary": {"compressible_disc_count": 1, "estimated_compression_savings_bytes": 1073741824},
              "broken_cues": [], "empty_files": [], "duplicate_groups": [],
              "compressible_discs": [{"path": "psx/Game.iso", "estimated_savings_bytes": 1073741824}]}
    calls = []
    page.route("**/api/v1/health/report", lambda route: route.fulfill(json=report))
    page.route("**/api/v1/doctor/scan", lambda route: route.fulfill(json=doctor))
    page.route("**/api/v1/upgrades/revisions", lambda route: route.fulfill(json={
        "scanned": 1, "upgradeable_count": 1,
        "opportunities": [{"title": "Game", "platform": "psx", "current_tier": "beta"}]}))

    def repair(route):
        calls.append(route.request.post_data_json)
        route.fulfill(json={"ok": True, "message": "Settings backup created."})

    page.route("**/api/v1/health/fix", repair)
    page.goto(origin + "/#health")
    expect(page.locator("#health-title")).to_have_text("System Health")
    expect(page.locator("#health-summary")).to_contain_text("1 Problem")
    expect(page.locator("#health-findings")).to_contain_text("Connection Failed")
    page.locator("#health-findings summary").click()
    expect(page.locator(".health-technical-content")).to_be_visible()
    page.locator("#health-advanced-toggle").click()
    expect(page.locator("#health-advanced-card")).to_be_visible()
    assert_advanced_insets(page, "#health-advanced-card")
    expect(page.locator("#health-support-download")).to_have_attribute("href", "/api/v1/health/support-bundle")
    with page.expect_download(timeout=60000) as download:
        page.locator("#health-support-download").click()
    with zipfile.ZipFile(download.value.path()) as bundle:
        assert bundle.namelist() and bundle.testzip() is None
    page.locator("#run-library-doctor").click()
    expect(page.locator("#doctor-out")).to_contain_text("Review Compression")
    page.locator(".doctor-compression summary").click()
    expect(page.locator(".doctor-eligible")).to_be_visible()
    expect(page.locator(".doctor-eligible")).to_contain_text("Game.iso")
    page.locator("#run-rev-upgrades").click()
    expect(page.locator("#upgrades-out")).to_contain_text("Potential Upgrades")
    page.locator("#health-advanced-card [data-fix=create-backup]").click()
    expect(page.locator("#health-backup-result")).to_contain_text("Settings backup created.")
    assert calls == [{"id": "create-backup", "confirm": False}]
    expect(page.locator("#doctor-out")).to_contain_text("Game.iso")
    assert_shell_fits(page, "health")
    assert page.locator("#page").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    page.goto(origin + "/#status")
    expect(page.locator("#status-advanced-toggle")).to_have_attribute("aria-expanded", "true")
    assert_advanced_insets(page, "#status-advanced-card")
