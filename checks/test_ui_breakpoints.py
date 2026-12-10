"""Exercise one shared table layout across two contrasting pages."""

import pytest
from playwright.sync_api import expect

from test_general_and_plugins_browser import open_page
from test_ui_browser import assert_shell_fits, origin, page
from test_ui_layout_families import assert_fits_viewport
from ui_layout_fixtures import mock_clients, mock_queue, set_compact_french_view


@pytest.mark.parametrize(("slug", "title", "action", "mock"), [
    ("queue", "File d'attente", "Remove", mock_queue),
    ("clients", "Clients de téléchargement", "Edit", mock_clients),
])
def test_translated_table_and_navigation_across_sidebar_breakpoint(page, origin, slug, title, action, mock):
    set_compact_french_view(page)
    page.set_viewport_size({"width": 701, "height": 900})
    mock(page, origin)
    open_page(page, origin, slug)
    expect(page.locator("html")).to_have_attribute("lang", "fr")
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
