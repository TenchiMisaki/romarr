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
