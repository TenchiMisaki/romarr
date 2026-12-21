"""Check shared layout geometry at narrow widths and enlarged content scale."""

import pytest
from playwright.sync_api import expect

from test_general_and_plugins_browser import open_page
from test_ui_browser import assert_shell_fits, origin, page
from test_ui_layout_families import assert_fits_viewport
from ui_layout_fixtures import QUEUE_ROWS, mock_clients, mock_queue


@pytest.mark.parametrize(("slug", "title", "action", "mock"), [
    ("queue", "Queue", "Remove", mock_queue),
    ("clients", "Download Clients", "Edit", mock_clients),
])
def test_english_table_and_navigation_across_sidebar_breakpoint(page, origin, slug, title, action, mock):
    page.set_viewport_size({"width": 701, "height": 900})
    mock(page, origin)
    open_page(page, origin, slug)
    expect(page.locator("html")).to_have_attribute("lang", "en")
    heading = page.locator("#top h1")
    expect(heading).to_have_text(title)
    menu, rail = page.locator("#sidebar-menu"), page.locator("#rail")
    table = page.get_by_role("table")
    button = table.get_by_role("button", name=action, exact=True).first
    expect(rail).to_be_visible()
    expect(menu).to_be_hidden()

    page.set_viewport_size({"width": 700, "height": 900})
    expect(rail).to_be_hidden()
    expect(menu).to_be_visible()
    menu.press("Enter")
    expect(rail).to_have_attribute("aria-modal", "true")
    page.keyboard.press("Escape")
    expect(menu).to_be_focused()
    expect(rail).to_be_hidden()
    assert_shell_fits(page, slug)
    assert_fits_viewport(heading)
    button.scroll_into_view_if_needed()
    assert_fits_viewport(button)

    page.set_viewport_size({"width": 701, "height": 900})
    expect(rail).to_be_visible()
    expect(menu).to_be_hidden()
    expect(heading).to_have_text(title)
    assert_shell_fits(page, slug)


@pytest.mark.parametrize(("slug", "action", "mock"), [
    ("queue", "Remove", mock_queue),
    ("clients", "Edit", mock_clients),
])
def test_shared_table_remains_reachable_at_enlarged_content_scale(page, origin, slug, action, mock):
    page.set_viewport_size({"width": 1280, "height": 900})
    mock(page, origin)
    open_page(page, origin, slug)
    table = page.get_by_role("table")
    expect(table).to_be_visible()
    original = table.get_by_role("columnheader").first.bounding_box()["height"]
    # Content zoom tests geometry; browser viewport reflow is exercised separately.
    page.add_style_tag(content="#page { zoom: 1.25 }")
    assert table.get_by_role("columnheader").first.bounding_box()["height"] > original
    assert_fits_viewport(table)
    button = table.get_by_role("button", name=action, exact=True).first
    button.scroll_into_view_if_needed()
    assert_fits_viewport(button)
    assert_shell_fits(page, slug)


def assert_text_fits(locator, *, wraps=False):
    lines = locator.evaluate("""element => {
        const range = document.createRange();
        range.selectNodeContents(element);
        const bounds = element.getBoundingClientRect();
        return Array.from(range.getClientRects(), line => ({
            left: line.left - bounds.left,
            right: bounds.right - line.right,
            top: line.top - bounds.top,
            bottom: bounds.bottom - line.bottom,
        }));
    }""")
    assert len(lines) >= (2 if wraps else 1), lines
    assert all(offset >= -1 for line in lines for offset in line.values()), lines


@pytest.mark.parametrize("width", [390, 1280])
def test_queue_toolbar_keeps_labels_readable_and_buttons_separated(page, origin, width):
    page.set_viewport_size({"width": width, "height": 900})
    mock_queue(page, origin)
    open_page(page, origin, "queue")
    title = page.get_by_role("cell", name=QUEUE_ROWS[0]["game"], exact=True)
    expect(title).to_be_visible()
    assert_text_fits(title, wraps=width == 390)

    buttons = page.locator("#q-import, #q-refresh, #q-clearfail")
    expect(buttons).to_have_count(3)
    boxes = []
    for button in buttons.all():
        assert_fits_viewport(button)
        assert_text_fits(button)
        box = button.bounding_box()
        # Shared .btn controls have a 38px minimum height in the UI stylesheet.
        assert box["height"] >= 38
        assert box["width"] >= 38
        boxes.append(box)
    for index, first in enumerate(boxes):
        for second in boxes[index + 1:]:
            horizontal_gap = max(first["x"], second["x"]) - min(
                first["x"] + first["width"], second["x"] + second["width"]
            )
            vertical_gap = max(first["y"], second["y"]) - min(
                first["y"] + first["height"], second["y"] + second["height"]
            )
            assert max(horizontal_gap, vertical_gap) >= 6, (first, second)


@pytest.mark.parametrize("width", [390, 1280])
def test_shared_settings_toolbars_align_add_buttons(page, origin, width):
    page.set_viewport_size({"width": width, "height": 900})
    geometry = []
    for slug, endpoint, button_id in [
        ("indexers", "indexer", "#i-add"),
        ("libraries", "library", "#l-add"),
    ]:
        page.route(f"{origin}/api/v1/{endpoint}", lambda route: route.fulfill(json={"items": []}))
        open_page(page, origin, slug)
        button = page.locator(button_id)
        expect(button).to_have_text("Add")
        assert_fits_viewport(button)
        assert_text_fits(button)
        heading = button.locator("..").get_by_role("heading")
        button_box, heading_box = button.bounding_box(), heading.bounding_box()
        assert button_box["x"] - heading_box["x"] - heading_box["width"] >= 6
        assert button_box["y"] + button_box["height"] / 2 == pytest.approx(
            heading_box["y"] + heading_box["height"] / 2, abs=1
        )
        geometry.append(tuple(button_box[key] for key in ("x", "width", "height")))
    assert geometry[1] == pytest.approx(geometry[0], abs=1)


@pytest.mark.parametrize("width", [390, 1280])
def test_general_save_stays_in_place_during_request_and_error(page, origin, width):
    page.set_viewport_size({"width": width, "height": 900})
    held = []

    def hold_save(route):
        if route.request.method == "PUT":
            held.append(route)
        else:
            route.fallback()

    page.route(f"{origin}/api/v1/config", hold_save)
    open_page(page, origin, "general")
    save = page.get_by_role("button", name="Save", exact=True)
    save.scroll_into_view_if_needed()
    original = save.bounding_box()
    save.click()
    expect(save).to_be_disabled()
    assert len(held) == 1
    assert save.bounding_box() == pytest.approx(original, abs=1)

    error = "General settings could not be saved. Check your settings and try again."
    held.pop().fulfill(status=409, json={"error": error})
    toast = page.locator(".toast").last
    expect(toast).to_have_text(error)
    expect(save).to_be_enabled()
    assert save.bounding_box() == pytest.approx(original, abs=1)
    assert_fits_viewport(toast)
    assert_text_fits(toast, wraps=width == 390)
