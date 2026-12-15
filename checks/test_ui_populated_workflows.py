"""Exercise populated layouts and keyboard actions with disposable English fixtures."""

from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from test_general_and_plugins_browser import open_page
from test_ui_breakpoints import assert_text_fits
from test_ui_browser import assert_shell_fits, origin, page
from test_ui_cross_page import assert_control_unobscured
from test_ui_layout_families import assert_fits_viewport
from ui_layout_fixtures import mock_queue


@pytest.mark.parametrize("width", [320, 1366])
def test_populated_queue_scrolls_locally_and_retries_the_focused_row(page, origin, width):
    """Reach a row action by Tab and verify that Enter retries the intended row."""
    page.set_viewport_size({"width": width, "height": 640})
    rows = [{
        "game": f"Fixture game {number:02d}",
        "platform": "snes",
        "release": f"Fixture Game {number:02d} (North America) (Collector Edition) (Revision 2).zip",
        "state": "failed",
        "seeders": 1,
    } for number in range(32)]
    target = len(rows) - 1
    writes = []

    def retry(route):
        """Update the local row only after recording its exact request."""
        request = route.request.post_data_json
        writes.append(request)
        rows[request["index"]]["state"] = "imported"
        route.fulfill(json={"ok": True, "message": "Fixture retry completed"})

    mock_queue(page, origin, rows)
    page.route(f"{origin}/api/v1/queue/action", retry)
    open_page(page, origin, "queue")
    table = page.get_by_role("table")
    expect(table.locator("tbody tr")).to_have_count(len(rows))
    assert_fits_viewport(table)
    assert_shell_fits(page, "queue")

    first = table.get_by_role("row").filter(has_text=rows[0]["game"])
    release = first.get_by_role("cell", name=rows[0]["release"], exact=True)
    assert_text_fits(release)
    if width == 320:
        assert table.evaluate("element => element.scrollWidth > element.clientWidth")

    previous = table.get_by_role("row").filter(has_text=rows[target - 1]["game"])
    previous.get_by_role("button", name="Remove", exact=True).focus()
    page.keyboard.press("Tab")
    row = table.get_by_role("row").filter(has_text=rows[target]["game"])
    button = row.get_by_role("button", name="Retry", exact=True)
    expect(button).to_be_focused()
    assert_control_unobscured(button)
    assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
    page.keyboard.press("Enter")
    expect(row).to_contain_text("imported")
    expect(row.get_by_role("button", name="Retry", exact=True)).to_have_count(0)
    expect(previous).to_contain_text("failed")
    assert writes == [{"index": target, "action": "retry"}]


@pytest.mark.parametrize("width", [320, 1366])
def test_populated_plugin_grid_keeps_long_labels_and_actions_reachable(page, origin, width):
    """Filter a dense catalogue and open the intended long-title plugin by keyboard."""
    page.set_viewport_size({"width": width, "height": 640})
    title = "Fixture guides for classic handheld collections and complete regional editions"
    target = {"slug": "fixture-guides", "name": title, "description": (
        "Search English game guides, check release notes and find setup instructions for older handheld systems."
    ), "installed": True, "enabled": True, "capabilities": ["search", "metadata", "download"]}
    plugins = [target] + [
        {"slug": f"fixture-{i}", "name": f"Fixture add-on {i:02d}", "description": "Fixture catalogue entry."}
        for i in range(1, 25)
    ]
    details = []

    def catalogue(route):
        """Serve the matching English fixtures and record requested details."""
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if url.path.endswith("/status"):
            route.fulfill(json={"available": True})
        elif url.path.endswith("/catalogue"):
            term = query.get("q", [""])[0].casefold()
            matches = [plugin for plugin in plugins if term in plugin["name"].casefold()]
            route.fulfill(json={"items": matches, "total": len(matches)})
        elif url.path.endswith("/plugin/detail"):
            details.extend(query["slug"])
            route.fulfill(json={**target, "version": "1.0", "ok": True})
        else:
            route.fallback()

    page.route("**/api/v1/hub/**", catalogue)
    open_page(page, origin, "hub")
    cards = page.locator(".pcard")
    expect(cards).to_have_count(len(plugins))
    assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
    card = cards.filter(has_text=title)
    assert_fits_viewport(card)
    assert_text_fits(card.get_by_role("heading", name=title, exact=True), wraps=width == 320)
    assert_text_fits(card.locator(".desc"))
    search = page.locator("#pq")
    search.fill("classic handheld")
    expect(cards).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth") <= width + 1
    button = card.get_by_role("button", name="Open", exact=True)
    assert_control_unobscured(button)
    button.press("Enter")
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    expect(page.locator("#pd-back")).to_be_enabled()
    assert details == [target["slug"]]


@pytest.mark.parametrize("width", [320, 390])
def test_long_editor_cancels_delete_and_saves_the_full_path_with_keyboard(page, origin, width):
    """Dismiss a native confirmation, then Tab to Save in the same populated editor."""
    page.set_viewport_size({"width": width, "height": 480})
    endpoint = f"{origin}/api/v1/indexer"
    path = "/media/games/collections/handheld/classic/complete regional editions/verified releases"
    item = {"id": "fixture", "type": "fixture", "name": "Fixture indexer", "enable": True, "path": path}
    fields = [{"name": "name", "label": "Display name", "type": "text"}] + [
        {"name": f"option_{i}", "label": f"Connection option {i}", "type": "text", "default": f"Value {i}"}
        for i in range(1, 13)
    ] + [{"name": "path", "label": "Path for the verified collection", "type": "text"}]
    writes = []

    def indexer(route):
        """Record mutations and echo the saved values into the fixture listing."""
        method = route.request.method
        if method == "GET":
            route.fulfill(json={"items": [item]})
        else:
            writes.append((method, route.request.post_data_json))
            if method == "POST":
                item.update(route.request.post_data_json)
            route.fulfill(json={"ok": True})

    page.route(f"{endpoint}**", indexer)
    page.route(f"{endpoint}/schema", lambda route: route.fulfill(json={
        "types": {"fixture": {"label": "Fixture connection", "fields": fields}}
    }))
    open_page(page, origin, "indexers")
    chat = page.locator("#chat-dock-fab")
    expect(chat).to_be_visible()
    page.get_by_role("button", name="Edit", exact=True).press("Enter")
    editor = page.locator(".modal .box")
    expect(editor.get_by_role("heading", name="Edit Fixture connection")).to_be_visible()
    assert chat.evaluate("""button => {
        const {x, y, width, height} = button.getBoundingClientRect();
        return Boolean(document.elementFromPoint(x + width / 2, y + height / 2)?.closest('.modal'));
    }""")
    field = editor.locator('[data-f="path"]')
    expect(field).to_have_value(path)
    field.focus()
    page.keyboard.press("End")
    page.keyboard.insert_text("/Final")
    expect(field).to_have_value(path + "/Final")
    assert_fits_viewport(field)
    test_button = editor.get_by_role("button", name="Test", exact=True)
    test_button.focus()
    page.keyboard.press("Tab")
    delete = editor.get_by_role("button", name="Delete", exact=True)
    expect(delete).to_be_focused()

    prompts = []

    def dismiss(dialog):
        """Record and cancel the confirmation without issuing a delete request."""
        prompts.append((dialog.type, dialog.message))
        dialog.dismiss()

    page.once("dialog", dismiss)
    page.keyboard.press("Enter")
    expect(delete).to_be_focused()
    assert prompts == [("confirm", "Remove Fixture indexer?")]
    assert writes == []
    page.keyboard.press("Tab")
    cancel = editor.get_by_role("button", name="Cancel", exact=True)
    expect(cancel).to_be_focused()
    assert_control_unobscured(cancel)
    page.keyboard.press("Tab")
    save = editor.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_focused()
    assert_control_unobscured(save)
    page.keyboard.press("Enter")
    expect(editor).to_have_count(0)
    expect(page.get_by_text("Saved", exact=True).last).to_be_visible()
    assert writes == [("POST", {"name": "Fixture indexer", "type": "fixture", "id": "fixture",
                              "path": path + "/Final", **{f"option_{i}": f"Value {i}" for i in range(1, 13)}})]


@pytest.mark.parametrize("width", [390, 1366])
def test_health_groups_actions_and_library_scan(page, origin, width):
    """Exercise the actual Health renderer with check, repair and scan fixtures."""
    page.set_viewport_size({"width": width, "height": 844})
    def finding(fid, title, severity, detail="", fixes=None):
        return {"id": fid, "title": title, "severity": severity, "category": "services",
                "explanation": "Fixture explanation", "fix": "Fixture next step",
                "detail": detail, "fixes": fixes or []}
    report = {"status": "error", "checks_run": 14, "took_seconds": 0.4,
              "generated_at": "2026-12-14T21:30:00Z", "backup": {"exists": False},
              "findings": [finding("unknown-z", "Zulu", "warning"),
                           finding("unknown-b", "Beta", "error", "Fixture details", [
                               {"id": "retest-client:fixture", "label": "Test Again"}]),
                           finding("unknown-a", "Alpha", "error")]}
    pending_report = []
    page.route(f"{origin}/api/v1/health/report", lambda route: pending_report.append(route))
    page.route(f"{origin}/api/v1/doctor/scan", lambda route: route.fulfill(json={
        "ok": True, "total_files": 5, "files_checked": 5, "files_skipped": 0,
        "health_score": 80, "summary": {"broken_cues": 1, "empty_files": 1,
            "duplicate_groups": 1, "compressible_disc_count": 1,
            "estimated_compression_savings_bytes": 100},
        "roots": [{"path": "/fixture", "ok": True, "files_checked": 5}],
        "broken_cues": [{"cue": "broken.cue", "missing_tracks": ["track.bin"]}],
        "coverage_errors": [{"path": "/fixture/offline", "reason": "PermissionError"}],
        "duplicate_groups": [{"platform": "gba", "title": "Fixture", "count": 2,
                              "files": ["one.gba", "two.gba"], "reclaimable_bytes": 8}],
        "empty_files": ["empty.gba"],
        "compressible_discs": [{"path": "/fixture/disc.cue", "estimated_savings_bytes": 100}]}))
    open_page(page, origin, "health")
    expect(page.locator("#health-summary")).to_contain_text("Checking…")
    expect(page.locator("#health-recheck")).to_be_hidden()
    assert len(pending_report) == 1
    pending_report.pop().fulfill(json=report)
    expect(page.locator("#health-recheck")).to_be_visible()
    expect(page.locator("#health-summary")).to_contain_text("Last checked:")
    assert page.locator("#health-findings .health-finding-title").all_text_contents() == ["Alpha", "Beta", "Zulu"]
    row = page.locator('[data-finding="unknown-b"]')
    details, action = row.get_by_text("Technical Details", exact=True), row.get_by_role("button", name="Test Again")
    expect(details).to_be_visible()
    expect(action).to_be_visible()
    before = details.bounding_box()
    details.click()
    expect(row.get_by_text("Fixture details", exact=True)).to_be_visible()
    assert abs(details.bounding_box()["y"] - before["y"]) < 2
    if page.locator("#health-advanced-toggle").get_attribute("aria-expanded") != "true":
        page.locator("#health-advanced-toggle").click()
    page.locator("#run-library-doctor").click()
    out = page.locator("#doctor-out")
    expect(out).to_contain_text("Last scanned:")
    assert "Skipped Files" not in out.inner_text()
    summaries = out.locator("details > summary").all_text_contents()
    assert [s.split(" (")[0] for s in summaries[1:]] == [
        "Disc Set Issues", "Scan Issues", "Possible Duplicates", "Empty Files", "Library Folders"]
    out.get_by_text("Review Compression", exact=True).click()
    expect(out.get_by_text("Discs That Can Be Compressed (1)", exact=True)).to_be_visible()
    expect(out.get_by_role("link", name="Go to Conversion")).to_have_attribute("href", "#conversion")
    assert_shell_fits(page, "health")
