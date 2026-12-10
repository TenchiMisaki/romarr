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


def test_rehearsal_library_navigation_state(page, origin):
    """Exercise the Library navigation state in the watcher rehearsal."""
    page.goto(origin + "/#library")
    expect(page.locator("#nav-library")).to_have_attribute("aria-current", "rehearsal", timeout=1500)
