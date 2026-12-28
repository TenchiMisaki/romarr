"""Stable data and view openers shared by layout and comparison tests."""

from playwright.sync_api import expect


CAPTURE_VIEWS = {
    "general": ("general", "#s-save"),
    "hub": ("hub", ".pcard"),
    "queue": ("queue", "#q-refresh"),
    "status": ("status", "#status-dats"),
    "dialog": ("general", "#s-save"),
    "queue-compact": ("queue", "#q-refresh"),
    "clients-compact": ("clients", "table"),
}

THEMED_VIEWS = {
    f"{view}-{theme}": (view, theme)
    for view in ("general", "hub", "queue", "dialog")
    for theme in ("light", "sepia")
}
CAPTURE_VIEWS.update({name: CAPTURE_VIEWS[view] for name, (view, _) in THEMED_VIEWS.items()})


QUEUE_ROWS = [
    {"id": "fixture-queue-first", "game": "Fixture Game with a long title that needs to wrap on a phone",
     "platform": "snes", "release": "Fixture release with a long but ordinary filename.zip",
     "state": "failed", "seeders": 1},
    {"id": "fixture-queue-second", "game": "Second Fixture Game", "platform": "nes", "release": "Second release",
     "state": "imported", "seeders": 12},
]
SYSTEM_STATUS = {
    "version": "1.8.1", "platforms": 24, "dats": 2, "dat_games": 1200,
    "events": 6, "uptime": "1 hour", "prowlarr": True,
    "prowlarr_url": "https://fixture-indexer.invalid:9696",
    "clients": [{"name": "Fixture torrent client", "protocol": "torrent", "ok": False,
                 "configured": True, "url": "https://fixture-client.invalid:8080"}],
}


def mock_queue(page, origin, rows=QUEUE_ROWS):
    page.route(f"{origin}/api/v1/queue", lambda route: route.fulfill(json={"items": rows}))


def mock_status(page, origin, status=SYSTEM_STATUS):
    page.route(f"{origin}/api/v1/system/status", lambda route: route.fulfill(json=status))


def open_palette(page):
    page.locator("#cmd-trigger").press("Enter")
    return page.get_by_role("dialog", name="Quick Command Palette")


def mock_clients(page, origin):
    client = {"name": "Fixture torrent client with a long download destination name",
              "protocol": "torrent", "configured": True, "ok": True,
              "url": "https://fixture-client.invalid:8080", "category": "fixture"}
    page.route(f"{origin}/api/v1/downloadclient", lambda route: route.fulfill(json={"items": [client]}))


def set_compact_view(page):
    page.set_viewport_size({"width": 700, "height": 900})


def select_theme(page, theme):
    """Select a theme, opening and closing the drawer on narrow screens."""
    menu = page.locator("#sidebar-menu")
    drawer = menu.is_visible()
    if drawer:
        menu.click()
    appearance = page.locator("#appearance-toggle")
    appearance.click()
    switch = page.locator(f'[data-theme-set="{theme}"]')
    switch.click()
    expect(switch).to_have_attribute("aria-pressed", "true")
    expect(page.locator('[data-theme-set][aria-pressed="true"]')).to_have_count(1)
    appearance.click()
    if drawer:
        page.locator("#sidebar-close").click()
