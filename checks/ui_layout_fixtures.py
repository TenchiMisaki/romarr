"""Stable data and view openers shared by layout and comparison tests."""


CAPTURE_VIEWS = {
    "general": ("general", "#s-save"),
    "hub": ("hub", ".pcard"),
    "queue": ("queue", "#q-refresh"),
    "status": ("status", "#status-dats"),
    "dialog": ("general", "#s-save"),
    "queue-compact-fr": ("queue", "#q-refresh"),
    "clients-compact-fr": ("clients", "table"),
}


QUEUE_ROWS = [
    {"game": "Fixture Game with a long title that needs to wrap on a phone",
     "platform": "snes", "release": "Fixture release with a long but ordinary filename.zip",
     "state": "failed", "seeders": 1},
    {"game": "Second Fixture Game", "platform": "nes", "release": "Second release",
     "state": "imported", "seeders": 12},
]
SYSTEM_STATUS = {
    "version": "1.8.1", "platforms": 24, "dats": 2, "dat_games": 1200,
    "events": 6, "uptime": "1 hour", "prowlarr": True,
    "prowlarr_url": "http://fixture-indexer.invalid:9696",
    "clients": [{"name": "Fixture torrent client", "protocol": "torrent", "ok": False,
                 "configured": True, "url": "http://fixture-client.invalid:8080"}],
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
              "url": "http://fixture-client.invalid:8080", "category": "fixture"}
    page.route(f"{origin}/api/v1/downloadclient", lambda route: route.fulfill(json={"items": [client]}))


def set_compact_french_view(page):
    page.set_viewport_size({"width": 700, "height": 900})
    page.set_extra_http_headers({"Accept-Language": "fr-FR,fr;q=0.9"})
