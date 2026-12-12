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
    expect(panel.get_by_role("button", name="Preview Safe Renames")).to_be_visible()
    initial_viewport = page.viewport_size
    if page.context.browser.browser_type.name == "webkit":
        for width, height in ((320, 568), (844, 390), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            assert_shell_fits(page, "stats")
            assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert chart.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.set_viewport_size(initial_viewport)
    expect(page.locator("#rl-out")).to_be_empty()
    status_picker = page.locator("#rl-st-trigger")
    expect(status_picker).to_have_text("Select a Game Status")
    expect(status_picker).to_have_attribute("data-placeholder", "true")
    pick_game = page.get_by_role("button", name="Pick My Next Game")
    expect(pick_game).to_be_disabled()
    status_picker.click()
    page.locator("#rl-st-options").get_by_role("button", name="From Shelved").click()
    expect(pick_game).to_be_enabled()
    pick_game.click()
    expect(page.locator("#rl-out")).to_contain_text("Sample Game")
    audit_posts = []

    def audit(route):
        if route.request.method == "POST":
            audit_posts.append(route.request.post_data_json)
        route.fulfill(json={"status": "done", "platform": "gba", "scanned": 1, "verified": 1})

    page.route(f"{origin}/api/v1/audit", audit)
    page.route(f"{origin}/api/v1/audit/platforms", lambda route: route.fulfill(
        json=[{"slug": "gba", "name": "Game Boy Advance"}]))
    toggle.click()
    toggle.click()
    audit_picker = page.get_by_role("textbox", name="Audit platform")
    expect(audit_picker).to_be_enabled()
    expect(page.locator("#au-out")).to_be_empty()
    audit_picker.press("ArrowDown")
    page.locator("#au-plat + .rp-selector .rp-opt").click()
    page.get_by_role("button", name="Audit", exact=True).click()
    expect(page.locator("#au-out")).to_contain_text("Complete")
    scope = page.get_by_role("textbox", name="Folder to check (optional)")
    scope.fill("Incoming")
    rename_picker = page.get_by_role("textbox", name="Rename platform")
    rename_picker.press("ArrowDown")
    page.locator('#rn-plat + .rp-selector .rp-opt[data-value="gba"]').click()
    rank = page.locator("#lb-sort-trigger")
    rank.click()
    page.locator("#lb-sort-options").get_by_role("button", name="Rank by Hours").click()
    page.goto(origin + "/#logs")
    page.goto(origin + "/#stats")
    expect(status_picker).to_have_text("From Shelved")
    expect(pick_game).to_be_enabled()
    expect(page.locator("#rl-out")).to_contain_text("Sample Game")
    expect(audit_picker).to_have_value("Game Boy Advance")
    expect(page.locator("#au-out")).to_contain_text("Complete")
    expect(rename_picker).to_have_value("Game Boy Advance")
    expect(scope).to_have_value("Incoming")
    expect(rank).to_have_text("Rank by Hours")
    expect(page.get_by_role("button", name="Show Leaderboard")).to_be_enabled()
    assert audit_posts == [{"platform": "gba"}]
    page.reload()
    expect(panel).to_be_visible()
    expect(audit_picker).to_have_value("")
    expect(page.locator("#au-out")).to_be_empty()
    expect(rename_picker).to_have_value("")
    expect(scope).to_have_value("")
    expect(rank).to_have_text("Select a Rank")
    expect(status_picker).to_have_text("Select a Game Status")
    expect(page.locator("#rl-out")).to_be_empty()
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
    expect(page.locator("#au-out dl > div").filter(has_text="Scanned").locator("dd")).to_have_text("4")
    expect(page.locator("#rn-out")).to_contain_text("Files Checked")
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
    expect(page.locator("#au-out dl > div").filter(has_text="Scanned").locator("dd")).to_have_text("4")
    assert starts == []


def test_stats_leaderboard_retries_and_keeps_columns_aligned(page, origin):
    """Keep the retry beside the action and the metrics under their headings."""
    calls = []

    def leaderboard(route):
        calls.append(route.request.url)
        if len(calls) == 1:
            route.fulfill(status=503, json={})
        else:
            route.fulfill(json={"items": [
                {"rank": 1, "name": "My Library", "me": True, "shared": True,
                 "completed": 48, "hours": 112, "games": 2486, "platforms": 12},
                {"rank": 2, "name": "Sample Friend", "shared": True,
                 "completed": 31, "hours": 87, "games": 1200, "platforms": 8},
            ]})

    page.route(f"{origin}/api/v1/leaderboard?*", leaderboard)
    page.goto(origin + "/#stats")
    show = page.get_by_role("button", name="Show Leaderboard")
    rank = page.locator("#lb-sort-trigger")
    expect(rank).to_have_text("Select a Rank")
    expect(rank).to_have_attribute("data-placeholder", "true")
    expect(show).to_be_disabled()
    rank.click()
    page.locator("#lb-sort-options").get_by_role("button", name="Rank by Completed").click()
    expect(rank).to_have_text("Rank by Completed")
    expect(show).to_be_enabled()
    error = page.locator("#lb-error")
    show.click()
    expect(error).to_have_text("Unable to load the leaderboard.")
    expect(page.locator("#lb-out")).to_be_empty()
    for width in (2048, 390, 320):
        page.set_viewport_size({"width": width, "height": 971})
        action = show.bounding_box()
        message = error.bounding_box()
        if width == 2048:
            assert message["x"] >= action["x"] + action["width"]
        else:
            assert message["y"] >= action["y"] + action["height"]
        assert_shell_fits(page, "stats")
    show.click()
    table = page.locator("#lb-out table")
    expect(table.get_by_text("Sample Friend")).to_be_visible()
    expect(error).to_be_empty()
    assert len(calls) == 2
    for width in (2048, 390, 320):
        page.set_viewport_size({"width": width, "height": 971})
        assert_shell_fits(page, "stats")
        assert table.evaluate("""table => {
            const mid = cell => {
                const text = document.createRange();
                text.selectNodeContents(cell);
                const rect = text.getBoundingClientRect();
                return (rect.left + rect.right) / 2;
            };
            const headers = table.rows[0].cells;
            return table.getBoundingClientRect().right <= table.parentElement.getBoundingClientRect().right + 1
                && getComputedStyle(headers[0]).textAlign === 'left'
                && getComputedStyle(headers[1]).textAlign === 'left'
                && Array.from(table.rows).slice(1).every(row =>
                    Array.from(row.cells).slice(2).every((cell, index) =>
                        Math.abs(mid(cell) - mid(headers[index + 2])) <= 1));
        }""")
    page.set_viewport_size({"width": 2048, "height": 971})
    gaps = table.evaluate("""table => {
        const centers = Array.from(table.rows[0].cells).slice(2).map(cell => {
            const rect = cell.getBoundingClientRect();
            return (rect.left + rect.right) / 2;
        });
        return centers.slice(1).map((center, index) => center - centers[index]);
    }""")
    assert max(gaps) - min(gaps) <= 1


def test_stats_audit_picker_and_approved_results(page, origin):
    """Exercise the scannable-platform picker and compact maintenance results."""
    audit_platforms = [
        {"slug": "gba", "name": "Game Boy Advance"},
        {"slug": "snes", "name": "Super Nintendo Entertainment System"},
    ]
    finished = False
    posts = []
    long_name = "VeryLongFilenameWithoutSpaces" * 6 + ".gba"
    page.route(f"{origin}/api/v1/audit/platforms", lambda route: route.fulfill(json=audit_platforms))

    move_posts = []

    def audit(route):
        if route.request.method == "POST":
            posts.append(route.request.post_data_json)
        data = {"status": "never run"} if not posts else {
            "status": "done" if finished else "running", "platform": "gba",
            "scanned": 48 if finished else 24, "verified": 41, "bad": 3, "unknown": 4,
            "archive_skipped": 1,
            "bad_files": [{"file": name, "detail": "Checksum mismatch"}
                          for name in (long_name, "Kirby.gba", "Wario Land 4.gba")
                          if not move_posts or name != long_name],
            "duplicates": [
                {"file": name, "same_as": "Existing.gba", "size": size * 1024 * 1024}
                for name, size in ((long_name, 12), ("Second Copy.gba", 4))
                if not move_posts or name != long_name
            ],
        }
        route.fulfill(json=data)

    def move(route):
        move_posts.append(route.request.post_data_json)
        route.fulfill(json={"entries": [{"original": long_name}]})

    page.route(f"{origin}/api/v1/audit", audit)
    page.route(f"{origin}/api/v1/audit/quarantine/move", move)
    restore_posts = []

    def restore_quarantined(route):
        restore_posts.append(route.request.post_data_json)
        route.fulfill(json={"ok": True, "file": "Old Copy.gba"})

    page.route(f"{origin}/api/v1/audit/quarantine", lambda route: route.fulfill(json={
        "manifests": [] if restore_posts else [{"manifest_id": "fixture", "entries": [
            {"id": "old", "original": "Old Copy.gba", "status": "quarantined"}]}]}))
    page.route(f"{origin}/api/v1/audit/restore", restore_quarantined)
    rename_posts = []
    rename_preview = {"platform": "gba", "status": "done", "offset": 0, "scanned": 2,
                      "eligible": 1, "blocked": 1,
                      "entries": [{"file": "subfolder/" + long_name, "target": long_name, "eligible": True},
                                  {"file": "Skipped.gba", "reason": "No exact DAT match", "eligible": False}]}

    def start_rename(route):
        rename_posts.append(route.request.post_data_json)
        route.fulfill(json=({"error": "load DATs under Settings -> Media Management first"}
                            if len(rename_posts) == 1 else {"status": "running"}))

    page.route(f"{origin}/api/v1/audit/renames/preview", start_rename)
    page.route(f"{origin}/api/v1/audit/renames", lambda route: route.fulfill(json={
        "preview": rename_preview if len(rename_posts) > 1 else {"status": "never run"},
        "manifests": []}))
    page.goto(origin + "/#stats")
    toggle = page.locator("#stats-advanced-toggle")
    toggle.click()
    rename_picker = page.get_by_role("textbox", name="Rename platform")
    expect(rename_picker).to_have_attribute("placeholder", "Select a Platform")
    expect(rename_picker).to_have_value("")
    expect(page.locator("#rn-out")).to_be_empty()
    rename_button = page.get_by_role("button", name="Preview Safe Renames")
    rename_error = page.locator("#rn-error")
    expect(rename_error).to_be_empty()
    rename_button.click()
    expect(rename_error).to_have_text("Select a platform first.")
    button_box, error_box = rename_button.bounding_box(), rename_error.bounding_box()
    assert error_box["x"] >= button_box["x"] + button_box["width"]
    assert not rename_posts

    picker = page.get_by_role("textbox", name="Audit platform")
    expect(picker).to_have_attribute("placeholder", "Select a Platform")
    audit_button = page.get_by_role("button", name="Audit", exact=True)
    expect(audit_button).to_be_disabled()
    picker.press("ArrowDown")
    expect(page.locator("#au-plat + .rp-selector .rp-opt")).to_have_text(
        ["Game Boy Advance", "Super Nintendo Entertainment System"])
    picker.press("ArrowDown")
    picker.press("Enter")
    expect(audit_button).to_be_enabled()
    audit_button.click()
    expect(page.locator("#au-out .update-check-icon")).to_have_attribute("data-state", "checking")
    expect(page.locator("#au-out")).to_contain_text("24 scanned")
    expect(audit_button).to_be_disabled()
    assert posts == [{"platform": "gba"}]
    finished = True
    expect(page.locator("#au-out .stats-audit-heading [role=status]")).to_have_text("Complete")
    expect(audit_button).to_be_enabled()
    expect(page.locator("#stats-exact-duplicates")).to_contain_text("16 MiB total")
    for selector in ("#stats-bad-dumps", "#stats-exact-duplicates", "#au-quarantine details"):
        group = page.locator(selector)
        summary = group.locator("summary")
        title = summary.locator("[data-i18n]")
        title.scroll_into_view_if_needed()
        was_open = group.evaluate("element => element.open")
        metadata = summary.locator(".stats-file-count, .stats-duplicate-size")
        for piece in metadata.all():
            box = piece.bounding_box()
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            assert group.evaluate("element => element.open") == was_open
        box, label = summary.bounding_box(), title.bounding_box()
        y = label["y"] + label["height"] / 2
        page.mouse.click(box["x"] + box["width"] - 4, y)
        assert group.evaluate("element => element.open") == was_open
        page.mouse.click(box["x"] + 4, y)
        assert group.evaluate("element => element.open") != was_open
        title.click()
        assert group.evaluate("element => element.open") == was_open
        summary.press("Enter")
        assert group.evaluate("element => element.open") != was_open
        if was_open:
            summary.press("Enter")
        assert group.evaluate("element => element.open")
    bad_dumps = page.locator("#stats-bad-dumps")
    expect(bad_dumps.locator("li")).to_have_count(3)
    expect(bad_dumps.get_by_text("Checksum mismatch")).to_have_count(3)
    expect(bad_dumps.get_by_text("Showing 1 of 3", exact=True)).to_have_count(0)
    for selector in ("#stats-bad-dumps", "#stats-exact-duplicates", "#au-quarantine"):
        section = page.locator(selector)
        checkbox = section.locator("input[type=checkbox]").first
        filename = section.locator("strong").first
        box = checkbox.bounding_box()
        name = filename.bounding_box()
        assert abs(name["x"] - box["x"] - box["width"] - 4) <= 1
        assert abs(box["y"] + box["height"] / 2 - name["y"] - 12) <= 1
        filename.click()
        expect(checkbox).to_be_checked()
        filename.click()
        expect(checkbox).not_to_be_checked()
        row = section.locator("li").last.bounding_box()
        action = section.locator(".stats-audit-action").bounding_box()
        assert action["y"] - row["y"] - row["height"] >= 7
    heading = page.locator("#au-out .stats-audit-heading h4").bounding_box()
    status = page.locator("#au-out .stats-audit-heading [role=status]").bounding_box()
    assert 8 <= status["x"] - heading["x"] - heading["width"] <= 12
    page.locator("#stats-exact-duplicates input").first.check()
    expect(page.get_by_role("button", name="Quarantine Selected (1)")).to_be_enabled()
    rename_picker.press("ArrowDown")
    page.locator('#rn-plat + .rp-selector .rp-opt[data-value="gba"]').click()
    expect(rename_error).to_be_empty()
    rename_button.click()
    expect(rename_error).to_have_text("Load DAT files in Settings → Media Management before previewing.")
    expect(page.locator("#rn-out")).to_be_empty()
    rename_button.click()
    page.locator("#rn-list input").check()
    expect(rename_error).to_be_empty()
    assert rename_posts == [{"platform": "gba", "scope": "", "offset": 0}] * 2
    expect(page.get_by_role("button", name="Rename Selected (1)")).to_be_enabled()
    page.locator(".stats-rename-skipped summary").click()
    skipped = page.get_by_text("Skipped.gba", exact=True)
    current_path = page.get_by_text("Current path", exact=True)
    expect(skipped).to_be_visible()
    expect(page.get_by_text("Unable to read one archive. It’s counted under Unknown.")).to_be_visible()
    expect(page.get_by_role("textbox", name="Folder to check (optional)")).to_have_attribute("placeholder", "All Folders")
    assert abs(skipped.bounding_box()["x"] - current_path.bounding_box()["x"]) <= 1
    if page.context.browser.browser_type.name == "webkit":
        for width, height in ((320, 568), (390, 844), (844, 390)):
            page.set_viewport_size({"width": width, "height": height})
            assert_shell_fits(page, "stats")
            assert abs(skipped.bounding_box()["x"] - current_path.bounding_box()["x"]) <= 1
            for selector in ("#stats-bad-dumps", "#stats-exact-duplicates", "#rn-list"):
                assert page.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    quarantine = page.locator("#au-quarantine")
    quarantine.get_by_role("checkbox").check()
    restore = quarantine.get_by_role("button", name="Restore Selected (1)")
    restore.click()
    confirmation = page.get_by_role("dialog", name="Restore Selected Files?")
    expect(confirmation).to_contain_text("This file will return to its original location.")
    assert not restore_posts
    confirmation.get_by_role("button", name="Cancel").click()
    expect(confirmation).not_to_be_visible()
    expect(quarantine.get_by_role("checkbox")).to_be_checked()
    assert not restore_posts
    restore.click()
    confirmation.get_by_role("button", name="Restore", exact=True).click()
    expect(quarantine.get_by_text("Old Copy.gba")).to_have_count(0)
    assert restore_posts == [{"manifest_id": "fixture", "entry_id": "old"}]
    duplicates = page.locator("#stats-exact-duplicates")
    duplicates.get_by_role("checkbox", name="Second Copy.gba", exact=False).check()
    expect(duplicates.get_by_role("button", name="Quarantine Selected (2)")).to_be_enabled()
    bad_dumps.get_by_role("checkbox").first.check()
    bad_dumps.get_by_role("button", name="Quarantine Selected (1)").click()
    page.get_by_role("dialog", name="Quarantine Selected Files?").get_by_role("button", name="Quarantine").click()
    expect(duplicates.get_by_role("checkbox")).to_have_count(1)
    expect(duplicates.get_by_role("button", name="Quarantine Selected (1)")).to_be_enabled()
    assert move_posts == [{"platform": "gba", "kind": "bad-dump", "files": [{"file": long_name}]}]
    audit_platforms.clear()
    toggle.click()
    toggle.click()
    expect(picker).to_have_attribute("placeholder", "No Platforms to Audit")
    expect(picker).to_be_disabled()
    expect(audit_button).to_be_disabled()
    # Rename still offers platforms outside the primary audit root.
    rename_picker = page.get_by_role("textbox", name="Rename platform")
    rename_picker.press("ArrowDown")
    expect(page.locator('#rn-plat + .rp-selector .rp-opt[data-value="psx"]')).to_be_visible()
    rename_picker.press("Escape")
    page.evaluate("loadI18n('de')")
    expect(page.locator("#rn-out dt").filter(has_text="Vorgeschlagene Umbenennungen")).to_have_count(1)
    expect(page.locator("#rn-out summary").filter(has_text="Vorgeschlagene Umbenennungen")).to_contain_text("1")
    expect(page.locator("#rn-all")).to_have_text("Alle auswählen")
    expect(page.locator("#rn-none")).to_have_text("Nichts auswählen")
