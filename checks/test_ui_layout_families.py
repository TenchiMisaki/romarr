"""Exercise representative populated UI layouts with the existing browser harness."""

import pytest
from playwright.sync_api import expect

from test_general_and_plugins_browser import open_page, plugin_catalogue
from test_ui_browser import assert_shell_fits, origin, page
from ui_layout_fixtures import QUEUE_ROWS, SYSTEM_STATUS, mock_queue, mock_status, open_palette


def assert_fits_viewport(locator):
    assert locator.evaluate("""element => {
        const {left, right} = element.getBoundingClientRect();
        return left >= -1 && right <= document.documentElement.clientWidth + 1;
    }""")


def test_table_stays_usable_when_populated_or_empty(page, origin):
    rows = [dict(row) for row in QUEUE_ROWS]
    mock_queue(page, origin, rows)
    open_page(page, origin, "queue")
    table = page.get_by_role("table")
    # The table is allowed to scroll inside its own boundary on mobile.
    expect(table.get_by_role("columnheader", name="Game")).to_be_visible()
    expect(table.get_by_role("row").filter(has_text=rows[0]["game"])).to_contain_text("failed")
    expect(table.get_by_role("row").filter(has_text=rows[1]["game"])).to_contain_text("imported")
    assert_fits_viewport(table)
    second_game = rows[1]["game"]
    second_id = rows[1]["id"]
    remove = table.get_by_role("row").filter(has_text=second_game).get_by_role("button", name="Remove")

    def remove_row(route):
        assert route.request.post_data_json == {"id": second_id, "action": "remove"}
        rows[:] = [row for row in rows if row["id"] != second_id]
        route.fulfill(json={"ok": True})

    page.route(f"{origin}/api/v1/queue/action", remove_row)
    remove.scroll_into_view_if_needed()
    assert_shell_fits(page, "queue")
    remove.click()
    expect(table.get_by_role("row").filter(has_text=second_game)).to_have_count(0)
    expect(table.get_by_role("row").filter(has_text=rows[0]["game"])).to_be_visible()

    rows.clear()
    page.get_by_role("button", name="Refresh", exact=True).click()
    expect(page.get_by_text("Queue is empty.", exact=False)).to_be_visible()
    expect(table).to_have_count(0)


def test_catalogue_filters_and_returns_to_the_populated_grid(page, origin, plugin_catalogue):
    open_page(page, origin, "hub")
    search = page.locator("#pq")
    expect(page.locator(".pcard")).to_have_count(2)
    search.fill("No matching fixture")
    expect(page.get_by_text("Nothing matches", exact=True)).to_be_visible()
    search.fill("Guides")
    card = page.locator(".pcard").filter(has_text="Fixture Guides")
    expect(page.locator(".pcard")).to_have_count(1)
    expect(card).to_be_visible()
    assert_fits_viewport(card)
    assert_shell_fits(page, "hub")
    # The existing interaction suite checks install failure/retry and exact action routing.
    search.fill("")
    expect(page.locator(".pcard")).to_have_count(2)


def test_general_form_controls_are_labelled_and_keyboard_reachable(page, origin):
    open_page(page, origin, "general")
    field = page.get_by_role("checkbox", name="Import completed downloads automatically")
    expect(field).to_be_visible()
    field.focus()
    expect(field).to_be_focused()
    before = field.is_checked()
    page.keyboard.press("Space")
    expect(field).to_have_js_property("checked", not before)
    save = page.get_by_role("button", name="Save", exact=True)
    save.scroll_into_view_if_needed()
    assert_fits_viewport(save)
    assert_shell_fits(page, "general")


def test_status_poll_updates_tiles_without_replacing_controls(page, origin):
    replies = [
        {**SYSTEM_STATUS, "dats_loading": True},
        {**SYSTEM_STATUS, "dats_loading": True},
        SYSTEM_STATUS,
    ]

    def respond(route):
        route.fulfill(json=replies.pop(0) if len(replies) > 1 else replies[0])

    page.route(f"{origin}/api/v1/system/status", respond)
    open_page(page, origin, "status")
    dat_tile = page.locator("#status-dats")
    expect(dat_tile).to_contain_text("Loading DATs")
    link = page.get_by_role("link", name="Health page")
    link.focus()
    expect(dat_tile).to_contain_text("DATs loaded", timeout=12000)
    expect(page.locator("#status-dat-games")).to_contain_text("1200")
    expect(page.get_by_role("row").filter(has_text="Fixture torrent client")).to_contain_text("Not available")
    expect(link).to_be_focused()
    assert_shell_fits(page, "status")


@pytest.mark.parametrize("slug", ["general", "hub", "queue", "status"])
def test_command_palette_keyboard_and_focus_across_layouts(page, origin, plugin_catalogue, slug):
    mock_queue(page, origin)
    mock_status(page, origin)
    open_page(page, origin, slug)
    dialog = open_palette(page)
    search = dialog.get_by_role("searchbox")
    expect(search).to_be_focused()
    assert_fits_viewport(dialog)
    close = dialog.get_by_role("button", name="Esc", exact=True)
    assert_fits_viewport(close)
    page.keyboard.press("Shift+Tab")
    expect(dialog.locator(":focus")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(page.locator("#cmd-trigger")).to_be_focused()
    expect(page.locator(f"#nav-{slug}")).to_have_attribute("aria-current", "page")

    dialog = open_palette(page)
    if slug != "queue":
        dialog.get_by_role("searchbox").fill("Download Queue")
        dialog.get_by_role("searchbox").press("Enter")
        expect(page.locator("#nav-queue")).to_have_attribute("aria-current", "page")
    else:
        dialog.get_by_role("searchbox").press("Escape")
    expect(dialog).to_have_count(0)


@pytest.mark.parametrize(("slug", "kind", "button_id"), [
    ("indexers", "indexer", "#i-add"),
    ("clients", "downloadclient", "#c-add"),
    ("libraries", "library", "#l-add"),
])
def test_shared_editor_recovers_from_validation_and_saves(page, origin, slug, kind, button_id):
    endpoint = f"{origin}/api/v1/{kind}"
    items = []
    writes = []
    schema = {"types": {"fixture": {
        "label": "Fixture connection",
        "fields": [{"name": "name", "label": "Connection name", "type": "text"}],
    }}}

    def handle(route):
        if route.request.method == "GET":
            route.fulfill(json={"items": items})
            return
        data = route.request.post_data_json
        writes.append(data)
        if not data["name"]:
            route.fulfill(status=400, json={"error": "Fixture name is required"})
            return
        items.append({**data, "id": "fixture", "enable": True})
        route.fulfill(json={"ok": True})

    page.route(f"{endpoint}/schema", lambda route: route.fulfill(json=schema))
    page.route(endpoint, handle)
    open_page(page, origin, slug)
    page.locator(button_id).press("Enter")
    page.get_by_role("button", name="Fixture connection", exact=False).press("Enter")
    editor = page.locator(".modal .box")
    expect(editor.get_by_role("heading", name="Add Fixture connection")).to_be_visible()
    assert_fits_viewport(editor)
    field = editor.locator('[data-f="name"]')
    field.fill("")
    save = editor.get_by_role("button", name="Save", exact=True)
    save.press("Enter")
    expect(editor.locator("#testline")).to_have_text("Fixture name is required")
    expect(save).to_be_enabled()
    field.fill("Fixture saved name")
    save.press("Enter")
    expect(editor).to_have_count(0)
    expect(page.get_by_role("row").filter(has_text="Fixture saved name")).to_be_visible()
    assert writes == [{"type": "fixture", "name": ""}, {"type": "fixture", "name": "Fixture saved name"}]


def test_ecosystem_grid_wraps_long_titles_and_keeps_the_right_links(page, origin):
    long_name = "Fixture library server with a very long display name for mobile"
    url = "https://example.invalid/fixture-server"
    projects = [
        {"tab": "servers", "name": long_name, "site": url, "blurb": "Library fixture"},
        {"tab": "players", "name": "Fixture player", "blurb": "Player fixture"},
    ]
    page.route(f"{origin}/api/v1/ecosystem", lambda route: route.fulfill(
        json={"categories": {"Fixture projects": projects}}))
    page.route(f"{origin}/api/v1/hub/igir", lambda route: route.fulfill(json={}))
    open_page(page, origin, "ecosystem")
    expect(page.locator(".pcard")).to_have_count(2)
    page.locator('[data-ecotab="servers"]').click()
    card = page.locator(".pcard").filter(has_text=long_name)
    expect(page.locator(".pcard")).to_have_count(1)
    expect(card.get_by_role("heading", name=long_name)).to_be_visible()
    expect(card.get_by_role("link", name="Docs / Site")).to_have_attribute("href", url)
    assert_fits_viewport(card)
    assert_shell_fits(page, "ecosystem")
    page.locator('[data-ecotab="all"]').click()
    expect(page.locator(".pcard")).to_have_count(2)
