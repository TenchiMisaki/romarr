"""Check shared page and control behavior at narrow widths and across themes."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from romarr.ui import NAV
from test_general_and_plugins_browser import navigate, open_page, plugin_catalogue, settle_response
from test_ui_breakpoints import assert_text_fits
from test_ui_browser import assert_shell_fits, origin, page
from test_ui_layout_families import assert_fits_viewport
from ui_layout_fixtures import QUEUE_ROWS, mock_queue, open_palette, select_theme


def activate(page, control):
    """Tap on touch contexts and click on desktop contexts."""
    if page.evaluate("navigator.maxTouchPoints > 0"):
        control.tap()
    else:
        control.click()


def assert_control_unobscured(control):
    """Scroll to the control and verify that its center can receive input."""
    control.scroll_into_view_if_needed()
    assert_fits_viewport(control)
    assert control.evaluate("""element => {
        const {x, y, width, height} = element.getBoundingClientRect();
        return element.contains(document.elementFromPoint(x + width / 2, y + height / 2));
    }"""), control


def test_sidebar_pages_keep_document_width_at_320px(page, origin, plugin_catalogue):
    """Check document width and title wrapping after each sidebar page renders."""
    page.set_viewport_size({"width": 320, "height": 640})
    overflowing = []
    for _, entries in NAV:
        for slug, _, _ in entries:
            # Use a fresh document so an earlier route's content cannot satisfy readiness.
            page.goto(f"{origin}/?viewport-check={slug}#{slug}")
            expect(page.locator(f"#nav-{slug}")).to_have_attribute("aria-current", "page")
            expect(page.locator("#page")).not_to_be_empty()
            expect(page.locator("#page .empty").filter(has_text=re.compile(r"^Loading"))).to_have_count(0)
            if slug == "hub":
                expect(page.locator(".pcard")).to_have_count(2)
            if slug == "emulators":
                expect(page.locator("#emu-cards .card").first).to_be_visible()
            settle_response(page)
            assert_text_fits(page.locator("#top h1"))
            assert_shell_fits(page, slug)
            expect(page.locator("#sidebar-menu")).to_be_visible()
            width = page.evaluate("document.documentElement.scrollWidth")
            if width > 321:
                overflowing.append((slug, width))
    assert not overflowing, overflowing


@pytest.mark.parametrize("slug", ["general", "hub", "queue"])
def test_spaced_text_and_primary_controls_fit_small_screen(page, origin, plugin_catalogue, slug):
    """Keep fixture text readable and primary controls reachable with increased spacing."""
    page.set_viewport_size({"width": 320, "height": 640})
    mock_queue(page, origin)
    open_page(page, origin, slug)
    page.add_style_tag(content="""
        #page, #page :is(p, label, h2, h3, button, td, th, .help) {
            line-height: 1.5 !important;
            letter-spacing: .12em !important;
            word-spacing: .16em !important;
        }
        #page p { margin-block-end: 2em !important; }
    """)
    if slug == "general":
        text = page.locator("#page .card > p.help").first
        button = page.get_by_role("button", name="Save", exact=True)
    elif slug == "hub":
        card = page.locator(".pcard").filter(has_text="Fixture Guides")
        text = card.get_by_text("Game guides", exact=True)
        button = card.get_by_role("button", name="Install", exact=True)
    else:
        text = page.get_by_role("cell", name=QUEUE_ROWS[0]["game"], exact=True)
        button = page.get_by_role("button", name="Import completed now")
    expect(text).to_be_visible()
    assert_text_fits(text)
    assert_control_unobscured(button)
    assert_text_fits(button)
    assert page.evaluate("document.documentElement.scrollWidth") <= 321


def test_small_screen_menu_and_palette_restore_focus(page, origin):
    """Reach and dismiss shared overlays on a short phone viewport."""
    page.set_viewport_size({"width": 320, "height": 480})
    open_page(page, origin, "general")
    menu = page.locator("#sidebar-menu")
    activate(page, menu)
    close = page.locator("#sidebar-close")
    expect(close).to_be_visible()
    assert_control_unobscured(close)
    activate(page, close)
    expect(menu).to_be_focused()

    opener = page.locator("#cmd-trigger")
    activate(page, opener)
    dialog = page.get_by_role("dialog", name="Quick Command Palette")
    search = dialog.get_by_role("searchbox")
    expect(search).to_be_focused()
    assert_control_unobscured(search)
    cancel = dialog.get_by_role("button", name="Esc", exact=True)
    assert_control_unobscured(cancel)
    activate(page, cancel)
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()


def test_small_screen_editor_actions_can_be_reached(page, origin):
    """Reach the actions at the bottom of a scrollable editor."""
    page.set_viewport_size({"width": 320, "height": 480})
    endpoint = f"{origin}/api/v1/indexer"
    fields = [{"name": f"field_{i}", "label": f"Connection setting {i}", "type": "text"}
              for i in range(12)]
    schema = {"types": {"fixture": {"label": "Fixture connection", "fields": fields}}}
    page.route(f"{endpoint}/schema", lambda route: route.fulfill(json=schema))
    page.route(endpoint, lambda route: route.fulfill(json={"items": []}))
    open_page(page, origin, "indexers")
    activate(page, page.locator("#i-add"))
    activate(page, page.get_by_role("button", name="Fixture connection"))
    editor = page.locator(".modal .box")
    expect(editor.get_by_role("heading", name="Add Fixture connection")).to_be_visible()
    assert_fits_viewport(editor)
    for name in ("Save", "Cancel"):
        button = editor.get_by_role("button", name=name, exact=True)
        button.focus()
        expect(button).to_be_focused()
        assert_control_unobscured(button)
    assert editor.evaluate("element => element.scrollHeight > element.clientHeight")
    activate(page, editor.get_by_role("button", name="Cancel", exact=True))
    expect(editor).to_have_count(0)


@pytest.mark.parametrize("theme", ["dark", "light", "sepia"])
def test_theme_applies_and_persists_across_views(page, origin, plugin_catalogue, theme):
    """Check focus, Save feedback, and persistence for the selected theme."""
    page.set_viewport_size({"width": 1280, "height": 900})
    mock_queue(page, origin)
    open_page(page, origin, "general")
    select_theme(page, theme)

    pending = []

    def hold_save(route):
        """Hold the write until the disabled Save control has been checked."""
        if route.request.method == "PUT":
            pending.append(route)
        else:
            route.fallback()

    page.route(f"{origin}/api/v1/config", hold_save)
    save = page.locator("#s-save")
    save.click()
    expect(save).to_be_disabled()
    assert_text_fits(save)
    assert len(pending) == 1
    error = "Fixture settings could not be saved."
    pending.pop().fulfill(status=409, json={"error": error})
    toast = page.locator(".toast").last
    expect(toast).to_have_text(error)
    assert_text_fits(toast)
    expect(save).to_be_enabled()

    for slug, selector in [("general", "#s-save"), ("queue", "#q-refresh"), ("hub", "#pq")]:
        navigate(page, slug)
        control = page.locator(selector)
        expect(control).to_be_visible()
        page.keyboard.press("Tab")
        control.focus()
        expect(control).to_be_focused()
        assert control.evaluate("""element => {
            const style = getComputedStyle(element);
            const outline = style.outlineStyle !== "none" && parseFloat(style.outlineWidth) >= 2;
            return element.matches(":focus-visible") && (outline || style.boxShadow !== "none");
        }""")
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        dialog = open_palette(page)
        expect(dialog.get_by_role("searchbox")).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.locator("#cmd-trigger")).to_be_focused()

    page.reload()
    expect(page.locator("#pq")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)


def test_direct_detail_and_settings_routes_follow_browser_history(page, origin):
    """Keep the URL, selected navigation item, and content in sync with history."""
    game_hash = "#game/snes/~Fixture%20Game/"
    queries = []

    def game_detail(route):
        """Record the decoded route and return the unavailable-game fixture."""
        queries.append(parse_qs(urlsplit(route.request.url).query))
        route.fulfill(json={"error": "Fixture game is unavailable"})

    page.route("**/api/v1/game/detail?**", game_detail)
    page.goto(f"{origin}/{game_hash}")

    def expect_game():
        """Verify the detail route and its recovery action."""
        expect(page).to_have_url(f"{origin}/{game_hash}")
        expect(page.locator("#top h1")).to_have_text("Game")
        expect(page.locator("#nav-library")).to_have_attribute("aria-current", "page")
        expect(page.get_by_role("button", name="Try again")).to_be_enabled()
        expect(page.get_by_text("Fixture game is unavailable")).to_be_visible()
        assert queries[-1] == {"platform": ["snes"], "title": ["Fixture Game"]}

    def expect_general():
        """Verify the settings route and its Save action."""
        expect(page).to_have_url(re.compile(r"#general$"))
        expect(page.locator("#top h1")).to_have_text("General")
        expect(page.locator("#nav-general")).to_have_attribute("aria-current", "page")
        expect(page.get_by_role("button", name="Save", exact=True)).to_be_enabled()

    expect_game()
    navigate(page, "general")
    expect_general()
    page.go_back()
    expect_game()
    page.go_forward()
    expect_general()
