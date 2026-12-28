"""Browser coverage for General and the ROM Hub plugin catalogue."""

from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from test_ui_browser import origin, page


@pytest.fixture
def plugin_catalogue(page):
    """Keep all catalogue and plugin mutations inside the browser fixture."""
    plugins = [
        {"slug": "fixture-guides", "name": "Fixture Guides", "description": "Game guides"},
        {"slug": "fixture-mods", "name": "Fixture Mods", "description": "Game mods"},
    ]
    actions = []
    failures = {"install": "Fixture install failed", "disable": "Fixture disable failed"}

    def handle(route):
        request = route.request
        url = urlsplit(request.url)
        if request.method == "GET" and url.path == "/api/v1/hub/status":
            route.fulfill(json={"available": True})
        elif request.method == "GET" and url.path == "/api/v1/hub/catalogue":
            query = parse_qs(url.query).get("q", [""])[0].lower()
            items = [plugin for plugin in plugins if query in plugin["name"].lower()]
            route.fulfill(json={"items": items, "total": len(plugins)})
        elif request.method == "GET" and url.path == "/api/v1/hub/plugin/detail":
            slug = parse_qs(url.query)["slug"][0]
            plugin = next(item for item in plugins if item["slug"] == slug)
            route.fulfill(json={**plugin, "version": "1.0.0", "ok": True})
        elif request.method == "POST" and url.path == "/api/v1/hub/plugin":
            slug, action = (request.post_data_json[key] for key in ("slug", "action"))
            actions.append((slug, action))
            if action in failures:
                route.fulfill(status=409, json={"ok": False, "error": failures.pop(action)})
                return
            plugin = next(item for item in plugins if item["slug"] == slug)
            assert action in ("install", "enable", "disable")
            plugin.update(installed=True, enabled=action != "disable")
            route.fulfill(json={"ok": True})
        elif request.method == "GET":
            route.fallback()
        else:
            route.fulfill(status=405, json={"error": "Unexpected plugin fixture request"})

    page.route("**/api/v1/hub/**", handle)
    return actions


def test_general_save_failure_then_persisted_success(page, origin):
    writes = []

    def fail_first_save(route):
        if route.request.method == "PUT":
            writes.append(route.request.post_data_json)
            if len(writes) == 1:
                route.fulfill(status=409, json={"error": "Fixture save failed"})
                return
        route.fallback()

    page.route("**/api/v1/config", fail_first_save)
    page.goto(origin + "/#general")
    save = page.get_by_role("button", name="Save", exact=True)
    automatic = page.locator('[data-k="auto_import"]')
    daily_check = page.locator('[data-k="update_check"]')
    expect(save).to_be_visible()
    original = automatic.is_checked()
    unchanged = daily_check.is_checked()
    automatic.set_checked(not original)
    save.press("Enter")
    expect(page.get_by_text("Fixture save failed", exact=True)).to_be_visible()
    page.reload()
    expect(automatic).to_have_js_property("checked", original)
    automatic.set_checked(not original)
    save.click()
    expect(page.get_by_text("Saved", exact=True).last).to_be_visible()
    page.reload()
    expect(automatic).to_have_js_property("checked", not original)
    expect(daily_check).to_have_js_property("checked", unchanged)
    assert len(writes) == 2


def test_plugins_filter_install_and_recover_from_failed_actions(page, origin, plugin_catalogue):
    page.goto(origin + "/#hub")
    page.locator("#pq").fill("Guides")
    card = page.locator(".pcard").filter(has_text="Fixture Guides")
    expect(page.locator(".pcard")).to_have_count(1)
    install = card.get_by_role("button", name="Install", exact=True)
    install.click()
    expect(page.locator(".panel-warn").filter(has_text="Fixture install failed")).to_be_visible()
    expect(install).to_be_enabled()
    install.click()
    expect(page.get_by_role("heading", name="Fixture Guides", exact=True)).to_be_visible()
    toggle = page.locator("#pd-toggle")
    expect(toggle).to_have_text("Disable")
    toggle.click()
    expect(page.get_by_text("Fixture disable failed", exact=True)).to_be_visible()
    expect(toggle).to_have_text("Disable")
    toggle.click()
    expect(toggle).to_have_text("Enable")
    page.locator("#pd-back").press("Enter")
    expect(card.get_by_role("button", name="Enable", exact=True)).to_be_visible()
    assert plugin_catalogue == [("fixture-guides", action) for action in ("install", "install", "disable", "disable")]


QUEUE_ITEM = {"id": "fixture-queue-main", "game": "Fixture Game", "platform": "snes", "release": "Fixture Release",
              "seeders": 1, "state": "failed"}

PAGES = [
    pytest.param("general", "/api/v1/config", "#s-save", {"auto_import": True}, id="general"),
    pytest.param("hub", "/api/v1/hub/catalogue", "#pq",
                 {"items": [{"slug": "stale", "name": "Stale plugin"}]}, id="plugins"),
    pytest.param("queue", "/api/v1/queue", "#q-refresh", {"items": [QUEUE_ITEM]}, id="queue"),
]


def open_page(page, origin, slug):
    page.goto(f"{origin}/#{slug}")
    expect(page.locator(f"#nav-{slug}")).to_have_attribute("aria-current", "page")


def navigate(page, slug):
    page.evaluate("(slug) => { location.hash = slug; }", slug)
    expect(page.locator(f"#nav-{slug}")).to_have_attribute("aria-current", "page")


def settle_response(page):
    # Give promise callbacks and their immediate DOM work a render turn.
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


@pytest.mark.parametrize(("slug", "path", "control", "payload"), PAGES)
def test_late_page_response_does_not_replace_current_view(page, origin, slug, path, control, payload):
    open_page(page, origin, "library")
    held = []
    page.route(f"{origin}{path}*", lambda route: held.append(route))
    with page.expect_request(lambda request: request.url.startswith(origin + path)):
        navigate(page, slug)
    navigate(page, "reports")
    expect(page.get_by_role("heading", name="Send ROMarr feedback")).to_be_visible()
    title = page.get_by_role("textbox", name="Issue title")
    title.focus()
    assert len(held) == 1
    with page.expect_response(lambda response: response.url.startswith(origin + path)):
        held.pop().fulfill(json=payload)
    settle_response(page)
    expect(page.locator("#nav-reports")).to_have_attribute("aria-current", "page")
    expect(page.locator(control)).to_have_count(0)
    expect(title).to_be_focused()


ACTIONS = [
    pytest.param("general", "/api/v1/config", "PUT", "#s-save", None, id="general"),
    pytest.param("hub", "/api/v1/hub/plugin", "POST", '[data-slug="fixture-guides"][data-act="install"]',
                 {"slug": "fixture-guides", "action": "install"}, id="plugins"),
    pytest.param("queue", "/api/v1/queue/action", "POST", '[data-qretry="fixture-queue-main"]',
                 {"id": QUEUE_ITEM["id"], "action": "retry"}, id="queue"),
]


@pytest.mark.parametrize(("slug", "path", "method", "selector", "action"), ACTIONS)
def test_action_ignores_second_click_and_can_retry_after_failure(
    page, origin, plugin_catalogue, slug, path, method, selector, action,
):
    if slug == "queue":
        page.route(f"{origin}/api/v1/queue", lambda route: route.fulfill(json={"items": [QUEUE_ITEM]}))
    writes = []

    def intercept(route):
        if route.request.method == method:
            writes.append(route)
        else:
            route.fallback()

    page.route(f"{origin}{path}", intercept)
    open_page(page, origin, slug)
    button = page.locator(selector)
    expect(button).to_be_enabled()
    with page.expect_request(lambda request: request.url == origin + path and request.method == method):
        button.evaluate("(el) => { el.click(); el.click(); }")
    expect(button).to_be_disabled()
    settle_response(page)
    assert len(writes) == 1
    if action is not None:
        assert writes[0].request.post_data_json == action
    writes[0].fulfill(status=409, json={"error": "Fixture action failed"})
    expect(page.get_by_text("Fixture action failed").first).to_be_visible()
    expect(button).to_be_enabled()
    with page.expect_request(lambda request: request.url == origin + path and request.method == method):
        button.press("Enter")
    expect(button).to_be_disabled()
    assert len(writes) == 2
    if action is not None:
        assert writes[1].request.post_data_json == action
    if slug == "general":
        writes[1].fallback()
        expect(page.locator(".toast").last).to_have_text("Saved")
    else:
        writes[1].fulfill(json={"ok": True, "message": "Fixture retry succeeded"})
        if slug == "hub":
            expect(page.get_by_role("heading", name="Fixture Guides", exact=True)).to_be_visible()
        else:
            expect(page.locator(".toast").last).to_have_text("Fixture retry succeeded")
            expect(button).to_be_enabled()


@pytest.mark.parametrize(("slug", "path", "method", "selector", "action"), ACTIONS)
def test_late_write_response_does_not_redirect_or_redraw(page, origin, plugin_catalogue, slug,
                                                        path, method, selector, action):
    if slug == "queue":
        page.route(f"{origin}/api/v1/queue", lambda route: route.fulfill(json={"items": [QUEUE_ITEM]}))
    held = []

    def intercept(route):
        if route.request.method == method:
            held.append(route)
        else:
            route.fallback()

    page.route(f"{origin}{path}", intercept)
    open_page(page, origin, slug)
    with page.expect_request(lambda request: request.url == origin + path and request.method == method):
        page.locator(selector).click()
    navigate(page, "reports")
    title = page.get_by_role("textbox", name="Issue title")
    expect(title).to_be_visible()
    title.focus()
    assert len(held) == 1
    if action is not None:
        assert held[0].request.post_data_json == action
    with page.expect_response(lambda response: response.url == origin + path):
        held.pop().fulfill(json={"ok": True, "message": "Stale action finished"})
    settle_response(page)
    expect(page.locator("#nav-reports")).to_have_attribute("aria-current", "page")
    expect(title).to_be_focused()
    expect(page.locator(".toast")).to_have_count(0)


@pytest.mark.parametrize("slug", ["general", "hub", "queue"])
def test_keyboard_dismissal_restores_navigation_focus(page, origin, slug):
    page.set_viewport_size({"width": 390, "height": 844})
    open_page(page, origin, slug)
    menu = page.locator("#sidebar-menu")
    rail = page.locator("#rail")
    menu.focus()
    page.keyboard.press("Enter")
    expect(rail).to_have_attribute("aria-modal", "true")
    expect(rail.locator(".navgroup[open] .navhead")).to_be_focused()
    page.keyboard.press("Tab")
    expect(rail.locator(":focus")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(menu).to_have_attribute("aria-expanded", "false")
    expect(menu).to_be_focused()
    expect(page.locator(f"#nav-{slug}")).to_have_attribute("aria-current", "page")


def test_queue_row_action_works_after_import_preview_fails(page, origin):
    item = {**QUEUE_ITEM, "can_preview_import": True}
    page.route(f"{origin}/api/v1/queue", lambda route: route.fulfill(json={"items": [item]}))
    page.route(f"{origin}/api/v1/queue/import-plan?*", lambda route: route.fulfill(
        status=409, json={"error": "Fixture preview failed"}))
    page.route(f"{origin}/api/v1/queue/action", lambda route: route.fulfill(
        json={"ok": True, "message": "Fixture queue action succeeded"}))
    open_page(page, origin, "queue")
    with page.expect_response(f"{origin}/api/v1/queue"):
        page.get_by_role("button", name="Preview import").click()
    expect(page.locator(".toast").last).to_have_text("Fixture preview failed")
    with page.expect_request(f"{origin}/api/v1/queue/action") as action:
        page.get_by_role("button", name="Remove", exact=True).click()
    assert action.value.post_data_json == {"id": QUEUE_ITEM["id"], "action": "remove"}
    expect(page.locator(".toast").last).to_have_text("Fixture queue action succeeded")


def test_media_settings_save_finishing_off_page_updates_the_cache(page, origin):
    held = []

    def hold_save(route):
        if route.request.method == "PUT":
            held.append(route)
        else:
            route.fallback()

    page.route(f"{origin}/api/v1/config", hold_save)
    open_page(page, origin, "media")
    overwrite = page.locator('[data-k="overwrite_existing"]')
    original = overwrite.is_checked()
    with page.expect_request(lambda request: request.url == f"{origin}/api/v1/config" and request.method == "PUT"):
        # The setting lives in a collapsed advanced section.
        overwrite.evaluate("(input) => input.click()")
        page.get_by_role("button", name="Save", exact=True).click()
    assert len(held) == 1
    assert held[0].request.post_data_json["overwrite_existing"] is not original
    navigate(page, "reports")
    title = page.get_by_role("textbox", name="Issue title")
    expect(title).to_be_visible()
    title.focus()
    with page.expect_response(f"{origin}/api/v1/config"):
        held.pop().fallback()
    settle_response(page)
    expect(title).to_be_focused()
    expect(page.locator(".toast")).to_have_count(0)
    navigate(page, "media")
    expect(overwrite).to_have_js_property("checked", not original)


def test_saved_language_switch_applies_after_navigation(page, origin):
    held = []

    def hold_save(route):
        if route.request.method == "PUT":
            held.append(route)
        else:
            route.fallback()

    page.route(f"{origin}/api/v1/config", hold_save)
    open_page(page, origin, "general")
    page.locator('[data-k="ui_language"]').select_option("es")
    with page.expect_request(lambda request: request.url == f"{origin}/api/v1/config" and request.method == "PUT"):
        page.get_by_role("button", name="Save", exact=True).click()
    assert len(held) == 1
    navigate(page, "reports")
    title = page.locator("#issue-title")
    expect(title).to_have_accessible_name("Issue title")
    title.focus()
    held.pop().fallback()
    expect(page.locator("html")).to_have_attribute("lang", "es")
    expect(title).to_have_accessible_name("Título del problema")
    expect(title).to_be_focused()
    expect(page.locator(".toast")).to_have_count(0)
