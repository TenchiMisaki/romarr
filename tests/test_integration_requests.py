"""The integration request API, over HTTP.

Every route here was unreachable or crashed: the POST handler read
`route.method`, which a ParseResult does not have, so every request was a 500;
the GET routes lived inside the POST handler, where no GET reaches; and the
two status calls `grab` made for an external request did not match the
store's signatures, so a request that got as far as a download client raised
a TypeError instead of being handed off.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from romarr.app import ROMarr, make_handler
from romarr.selection import Release
from romarr.store import SeerrRequest


class FakeProwlarr:
    def __init__(self, releases):
        self._releases = releases
        self._config = type("C", (), {"base_url": "http://prowlarr", "api_key": "k"})()
        self.searches = 0

    def search(self, *a, **kw):
        self.searches += 1
        return list(self._releases)


class FakeClient:
    name = "fake"
    protocol = "torrent"
    configured = True

    def __init__(self, accept=True):
        self.added = []
        self._accept = accept

    def add(self, url, **kw):
        self.added.append(url)
        return self._accept


METROID = Release(title="Super Metroid (USA) [!].smc", size=3_000_000, seeders=20,
                  categories=(1030,), download_url="magnet:?xt=urn:btih:" + "a" * 40,
                  protocol="torrent", indexer="Test")


@pytest.fixture
def server(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    service.prowlarr = FakeProwlarr([METROID])
    service.indexers = []
    service.clients = [FakeClient()]
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def call(method, path, body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_port}{path}", method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Api-Key": "k", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    yield service, call
    httpd.shutdown()


def test_info_answers_a_get(server):
    _, call = server
    status, body = call("GET", "/api/v1/integration/info")
    assert status == 200 and body["supports_resume"] is True


def test_a_request_is_handed_off_and_can_be_polled(server):
    service, call = server
    status, body = call("POST", "/api/v1/integration/requests",
                        {"name": "Super Metroid", "platform": "snes",
                         "externalRequestId": "peer-1"})
    assert (status, body["request_id"], body["status"]) == (202, "peer-1", "downloading")
    assert service.clients[0].added == [METROID.download_url]
    assert [q.external_request_id for q in service.queue] == ["peer-1"]

    assert call("GET", "/api/v1/integration/requests")[1]["requests"][0]["status"] == "downloading"
    assert call("GET", "/api/v1/integration/requests/current")[1]["request_id"] == "peer-1"


def test_a_retried_post_is_the_same_request(server):
    service, call = server
    for _ in range(2):
        call("POST", "/api/v1/integration/requests",
             {"name": "Super Metroid", "platform": "snes", "externalRequestId": "peer-1"})
    assert len(service.clients[0].added) == 1


def test_an_id_is_issued_when_the_peer_sends_none(server):
    _, call = server
    status, body = call("POST", "/api/v1/integration/requests",
                        {"name": "Super Metroid", "platform": "snes"})
    assert status == 202 and body["request_id"]


def test_failures_are_reported_not_left_searching(server):
    service, call = server
    _, body = call("POST", "/api/v1/integration/requests",
                   {"name": "Super Metroid", "platform": "no-such-console",
                    "externalRequestId": "peer-2"})
    assert body["status"] == "failed" and "unknown platform" in body["error"]

    # A client that refuses the release: the status call that used to raise.
    service.clients = [FakeClient(accept=False)]
    _, body = call("POST", "/api/v1/integration/requests",
                   {"name": "Super Metroid", "platform": "snes",
                    "externalRequestId": "peer-3"})
    assert body["status"] == "failed" and "rejected" in body["error"]


def test_a_cancelled_request_is_not_handed_off(server):
    service, _ = server
    service.store.put_seerr_request(SeerrRequest("peer-4", "snes", game="Super Metroid",
                                                 status="cancelled"))
    result = service.grab(METROID, "Super Metroid", "snes", external_request_id="peer-4")
    assert result == {"ok": False, "error": "the request was cancelled"}
    assert service.clients[0].added == []



def test_a_claim_is_won_once_under_concurrency(tmp_path):
    """Two POSTs with one id racing must not both reach a download client."""
    import threading
    from romarr.store import SeerrRequest, Store
    store = Store(tmp_path / "romarr.json")
    wins = []
    barrier = threading.Barrier(8)

    def claim():
        barrier.wait()
        wins.append(store.claim_seerr_request(
            SeerrRequest("same-id", "snes", game="Chrono Trigger", status="searching")))

    threads = [threading.Thread(target=claim) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert wins.count(True) == 1


def test_an_over_long_id_is_refused_not_truncated(server):
    """Truncating would fold two different peer ids into one request."""
    service, call = server
    status, _ = call("POST", "/api/v1/integration/requests",
                     {"name": "Super Metroid", "platform": "snes",
                      "externalRequestId": "x" * 65})
    assert status == 400 and service.clients[0].added == []


def test_the_list_skips_a_row_that_vanished(server):
    service, call = server
    service.store.settings.setdefault("integration_requests", []).append({"id": "ghost"})
    real = service.store.get_seerr_request
    service.store.get_seerr_request = lambda i: None if i == "ghost" else real(i)
    status, body = call("GET", "/api/v1/integration/requests")
    assert status == 200 and body["requests"] == []



@pytest.mark.parametrize("privacy_failure", [False, True, "linkless"])
def test_transient_search_can_retry_same_external_request_without_duplicate(server, monkeypatch, privacy_failure):
    from dataclasses import replace
    from romarr.selection import SearchResults
    service, call = server
    if privacy_failure:
        failed = SearchResults([replace(METROID, download_url="",
                                        privacy_lookup_incomplete=privacy_failure is True)],
                               successful_queries=2, failed_queries=1)
    else:
        failed = SearchResults([], failed_queries=2)
    monkeypatch.setattr(service, "_search_releases", lambda *a: failed)
    body = {"name": "Super Metroid", "platform": "snes", "externalRequestId": "transient-peer"}
    _, row = call("POST", "/api/v1/integration/requests", body)
    assert row["status"] == "failed"
    if privacy_failure == "linkless":
        assert row["error"] == "Search incomplete; no usable release found yet"
    else:
        assert "try again" in row["error"]
    assert service.clients[0].added == []
    assert not service.store.wanted
    assert not service.queue[-1].release_fault

    monkeypatch.setattr(service, "_search_releases",
                        lambda *a: SearchResults([METROID], successful_queries=1))
    # A mismatched payload must not take the saved retry slot.
    _, row = call("POST", "/api/v1/integration/requests", {**body, "name": "Another game"})
    assert row["name"] == "Super Metroid" and row["status"] == "failed"
    barrier = threading.Barrier(4)
    results = []
    def retry():
        barrier.wait()
        results.append(call("POST", "/api/v1/integration/requests", body))
    threads = [threading.Thread(target=retry) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(results) == 4 and all(status == 202 for status, _ in results)
    assert service.clients[0].added == [METROID.download_url]
    assert service.store.get_seerr_request("transient-peer").status == "downloading"
    assert service.queue[-1].external_request_id == "transient-peer"


def test_minerva_resolution_failure_keeps_peer_request_retryable(server, monkeypatch):
    from romarr import hub

    service, call = server
    service.prowlarr = FakeProwlarr([])
    row = {"title": METROID.title, "plugin": "minerva-archive",
           "source_id": "minerva-row:example",
           "extra": {"path": "./SNES/Super Metroid.smc",
                     "torrent_magnet": METROID.download_url}}
    monkeypatch.setattr(service, "_hub_enabled", lambda: True)
    monkeypatch.setattr(hub, "search", lambda *a, **k: ([row], ""))
    # A resolver refusal leaves the exact-file row unresolved; never grab
    # its raw collection magnet. Search coverage remains incomplete.
    monkeypatch.setattr(hub, "resolve_torrents", lambda rows, **kwargs: rows)
    body = {"name": "Super Metroid", "platform": "snes",
            "externalRequestId": "minerva-peer"}
    status, result = call("POST", "/api/v1/integration/requests", body)
    assert status == 202 and result["status"] == "failed"
    assert result["retryable_search"] is True
    assert not service.store.wanted
    assert not service.clients[0].added
    # A later retry can dispatch a usable independent result, once, with
    # the same external identity even though MiNERVA is still unavailable.
    service.prowlarr = FakeProwlarr([METROID])
    status, result = call("POST", "/api/v1/integration/requests", body)
    assert status == 202 and result["status"] == "downloading"
    assert service.clients[0].added == [METROID.download_url]
    assert service.queue[-1].external_request_id == "minerva-peer"


def test_unknown_tracker_privacy_does_not_charge_or_retire_release(server, monkeypatch):
    from dataclasses import replace
    from romarr.selection import SearchResults
    service, _ = server
    unavailable = replace(METROID, download_url="", privacy_lookup_incomplete=True)
    monkeypatch.setattr(service, "_search_releases",
                        lambda *a: SearchResults([unavailable], successful_queries=2, failed_queries=1))
    result = service.request("Super Metroid", "snes")
    assert result["search_incomplete"] and "privacy" in result["error"]
    assert service.store.wanted[0].attempts == 0
    assert not service.queue[-1].release_fault
    assert service.clients[0].added == []
    # A usable alternative must win even while a higher-ranked hash-only row
    # is waiting for privacy verification.
    monkeypatch.setattr(service, "_search_releases",
                        lambda *a: SearchResults([unavailable, METROID], successful_queries=2, failed_queries=1))
    assert service.request("Super Metroid", "snes")["ok"]
    assert service.clients[0].added == [METROID.download_url]


@pytest.mark.parametrize("incomplete", [True, False])
def test_activity_retry_preserves_external_id_and_peer_cannot_duplicate(server, monkeypatch, incomplete):
    from romarr.selection import SearchResults
    service, call = server
    body = {"name": "Super Metroid", "platform": "snes", "externalRequestId": "activity-peer"}
    monkeypatch.setattr(service, "_search_releases", lambda *args: SearchResults(
        [], failed_queries=int(incomplete), successful_queries=int(not incomplete)))
    _, row = call("POST", "/api/v1/integration/requests", body)
    assert row["status"] == "failed" and row["retryable_search"] is incomplete
    monkeypatch.setattr(service, "_search_releases",
                        lambda *args: SearchResults([METROID], successful_queries=1))
    if not incomplete:
        # A complete miss is not a reason for an automatic peer retry.
        _, row = call("POST", "/api/v1/integration/requests", body)
        assert row["status"] == "failed" and not service.clients[0].added
    assert service.queue_action(0, "retry")["ok"]
    assert service.queue[-1].external_request_id == "activity-peer"
    _, row = call("POST", "/api/v1/integration/requests", body)
    assert row["status"] == "downloading" and row["retryable_search"] is False
    assert service.clients[0].added == [METROID.download_url]


def test_pre_dispatch_exception_settles_peer_claim_and_can_retry(server, monkeypatch):
    service, call = server
    def fail_search(*_):
        raise RuntimeError("indexer failed")
    monkeypatch.setattr(service, "_search_releases", fail_search)
    body = {"name": "Super Metroid", "platform": "snes", "externalRequestId": "exception-peer"}
    status, row = call("POST", "/api/v1/integration/requests", body)
    assert status == 202 and row["status"] == "failed" and row["retryable_search"]
    assert not service.clients[0].added
    monkeypatch.setattr(service, "_search_releases", lambda *_: [METROID])
    status, row = call("POST", "/api/v1/integration/requests", body)
    assert status == 202 and row["status"] == "downloading"
    assert service.clients[0].added == [METROID.download_url]


def test_dispatching_exception_cannot_be_changed_to_retryable_search(server, monkeypatch):
    service, call = server
    def uncertain(*_, external_request_id):
        assert service.store.mark_seerr_dispatching(external_request_id)
        raise RuntimeError("handoff outcome unknown")
    monkeypatch.setattr(service, "request", uncertain)
    body = {"name": "Super Metroid", "platform": "snes", "externalRequestId": "uncertain-peer"}
    status, _ = call("POST", "/api/v1/integration/requests", body)
    assert status == 500
    status, row = call("POST", "/api/v1/integration/requests", body)
    assert status == 202 and row["status"] == "dispatching" and not row["retryable_search"]


def test_late_fallback_cannot_settle_new_peer_attempt(server, monkeypatch):
    service, _ = server
    row = SeerrRequest("racing-peer", "snes", game="Super Metroid", status="searching")
    first = service.store.claim_seerr_search_attempt(row)
    assert first
    later = []
    def finish_and_reclaim(*_, external_request_id):
        assert external_request_id == row.external_request_id
        assert service.store.settle_seerr_search_attempt(
            external_request_id, first, error="temporarily unavailable", retryable=True)
        second = service.store.claim_seerr_search_attempt(row)
        assert second and second != first
        later.append(second)
        return {"ok": False, "error": "stale failure"}
    monkeypatch.setattr(service, "request", finish_and_reclaim)
    result = service._run_claimed_integration_request(
        row.game, row.platform, row.external_request_id, first)
    assert not result["ok"]
    current = service.store.get_seerr_request(row.external_request_id)
    assert current.status == "searching" and current.search_attempt == later[0]
    assert service.store.settle_seerr_search_attempt(
        row.external_request_id, later[0], error="still unavailable", retryable=True)
    assert not service.store.settle_seerr_search_attempt(
        row.external_request_id, first, error="stale failure")
    assert service.store.get_seerr_request(row.external_request_id).retryable_search


def test_auto_linkless_exact_title_chooses_cartridge_not_compilation(server, monkeypatch):
    from dataclasses import replace
    from romarr.platforms import resolve
    from romarr.selection import SearchResults, best_release
    service, _ = server
    exact = replace(METROID, title="Phantasy Star IV (USA).smd", size=2_300_000, download_url="")
    alternate = replace(METROID, title="Phantasy Star IV - Mega Drive - Genesis", size=2_300_000)
    compilation = replace(METROID, title="SEGA Genesis Classics Phantasy Star IV",
                          size=17_500_000, download_url="magnet:?xt=urn:btih:" + "b" * 40)
    rows = [compilation, alternate, exact]
    platform = resolve("genesis-slash-megadrive")
    profile = service.profile_for(platform)
    assert best_release(rows, "Phantasy Star IV", platform, profile=profile) is exact
    assert best_release([compilation, alternate], "Phantasy Star IV", platform, profile=profile) is alternate
    monkeypatch.setattr(service, "_search_releases", lambda *args: SearchResults(rows, successful_queries=1))
    assert service.request("Phantasy Star IV", platform.slug)["ok"]
    assert service.clients[0].added == [alternate.download_url]


def test_linkless_search_result_does_not_hide_usable_release(server, monkeypatch):
    from dataclasses import replace
    from romarr.selection import SearchResults
    service, _ = server
    linkless = replace(METROID, download_url="")
    monkeypatch.setattr(service, "_search_releases", lambda *args: SearchResults(
        [linkless, METROID], successful_queries=2, failed_queries=1))
    assert service.request("Super Metroid", "snes")["ok"]
    assert service.clients[0].added == [METROID.download_url]
