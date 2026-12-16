"""Indexer clients: the Torznab parser, and how privacy reaches a Release.

The parser is tested against bodies rather than a network because the shapes
that break it are the irregular ones -- a missing size, a bare infohash, several
category attributes on one item -- and those are exactly what a live indexer
will not reliably produce on demand.
"""

from contextlib import contextmanager

import pytest

from romarr.indexers import (
    Prowlarr, ProwlarrConfig, Torznab, TorznabConfig, build_indexer,
    indexer_categories, redact_indexer, sanitise_for_display,
)


TORZNAB_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
  <channel>
    <item>
      <title>Super Metroid (USA).smc</title>
      <guid>https://tracker.example/details.php?id=1</guid>
      <link>https://tracker.example/details.php?id=1</link>
      <enclosure url="https://tracker.example/download.php?id=1" type="application/x-bittorrent"/>
      <torznab:attr name="size" value="3145728"/>
      <torznab:attr name="seeders" value="4"/>
      <torznab:attr name="category" value="1000"/>
      <torznab:attr name="category" value="1090"/>
    </item>
    <item>
      <title>Chrono Trigger (USA)</title>
      <guid>abc123</guid>
      <torznab:attr name="infohash" value="ABCDEF0123456789ABCDEF0123456789ABCDEF01"/>
      <torznab:attr name="category" value="1090"/>
    </item>
  </channel>
</rss>
"""


def torznab(**kw):
    defaults = dict(base_url="https://tracker.example/api", api_key="k",
                    name="Example")
    return Torznab(TorznabConfig(**{**defaults, **kw}))


# --- parsing -----------------------------------------------------------------

def test_parses_titles_sizes_seeders_and_every_category():
    releases = torznab().parse(TORZNAB_FEED)
    assert [r.title for r in releases] == [
        "Super Metroid (USA).smc", "Chrono Trigger (USA)"]

    first = releases[0]
    assert first.size == 3145728
    assert first.seeders == 4
    # Both category attributes are kept: is_game_release only needs one of them
    # to be in range, and discarding the others loses that chance.
    assert first.categories == (1000, 1090)
    assert first.indexer == "Example"


def test_an_enclosure_url_is_preferred_over_a_details_link():
    # <link> is frequently a details page. Handing that to a download client
    # fails in a way that looks like the release was bad.
    first = torznab().parse(TORZNAB_FEED)[0]
    assert first.download_url == "https://tracker.example/download.php?id=1"


def test_a_bare_infohash_becomes_a_magnet_for_a_public_indexer():
    second = torznab().parse(TORZNAB_FEED)[1]
    assert second.download_url.startswith("magnet:?xt=urn:btih:ABCDEF0123456789")
    assert "&tr=" in second.download_url


def test_a_private_indexer_never_rebuilds_a_magnet():
    second = torznab(private=True).parse(TORZNAB_FEED)[1]
    # Nothing to proxy through and no legal rebuild, so it reports honestly.
    assert second.download_url == ""
    assert second.private is True


def test_protocol_and_privacy_come_from_the_configuration():
    usenet = torznab(protocol="usenet", private=True).parse(TORZNAB_FEED)
    assert all(r.protocol == "usenet" and r.private for r in usenet)


def test_unparseable_body_is_empty_not_an_exception():
    # An indexer answering with an error page instead of a feed must not take
    # the whole search down; _search_releases logs and continues.
    assert torznab().parse("<html>not a feed</html>") == []
    assert torznab().parse("") == []


def test_missing_size_and_seeders_default_to_zero():
    feed = """<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
      <item><title>Thing</title><link>https://x/y.torrent</link></item>
    </channel></rss>"""
    only = torznab().parse(feed)[0]
    assert only.size == 0 and only.seeders == 0


def test_newznab_attributes_are_read_the_same_way():
    # Newznab uses a different namespace with the same name/value shape.
    feed = """<rss xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
      <channel><item>
        <title>Some Game</title>
        <link>https://usenet.example/x.nzb</link>
        <newznab:attr name="size" value="1048576"/>
        <newznab:attr name="category" value="4050"/>
      </item></channel></rss>"""
    only = torznab(protocol="usenet").parse(feed)[0]
    assert only.size == 1048576
    assert only.categories == (4050,)


# --- construction ------------------------------------------------------------

def test_build_indexer_ignores_prowlarr_entries():
    # Prowlarr aggregates many indexers rather than being one, so the service
    # holds it separately.
    assert build_indexer({"type": "prowlarr", "url": "http://x:9696"}) is None
    assert build_indexer({"type": "torznab", "url": ""}) is None
    assert build_indexer({"type": "nonsense", "url": "http://x"}) is None


def test_build_indexer_maps_type_to_protocol_and_carries_privacy():
    torrent = build_indexer({"type": "torznab", "url": "http://x/api",
                             "name": "T", "private": True})
    usenet = build_indexer({"type": "newznab", "url": "http://x/api", "name": "N"})
    assert torrent._config.protocol == "torrent" and torrent._config.private
    assert usenet._config.protocol == "usenet" and not usenet._config.private


def test_categories_fall_back_to_the_game_defaults_when_unset():
    built = build_indexer({"type": "torznab", "url": "http://x/api"})
    assert built._config.categories  # never empty, or the query matches nothing
    custom = build_indexer({"type": "torznab", "url": "http://x/api",
                            "categories": "1000, 1090, junk"})
    assert custom._config.categories == (1000, 1090)


def test_indexer_categories_ignores_anything_that_is_not_a_number():
    assert indexer_categories({"categories": "1000,,4050,abc"}) == [1000, 4050]
    assert indexer_categories({}) == []


# --- privacy from prowlarr ---------------------------------------------------

class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeSession:
    """Answers the indexer list once and records how often it was asked."""

    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def get(self, url, **kw):
        self.calls += 1
        return _FakeResponse(self.payload)


def test_privacy_is_read_from_prowlarr_and_cached():
    session = _FakeSession([
        {"id": 7, "name": "bitGAMER", "privacy": "private"},
        {"id": 8, "name": "Public Thing", "privacy": "public"},
    ])
    client = Prowlarr(ProwlarrConfig(base_url="http://p:9696", api_key="k"), session)

    assert client._private_ids() == {7: True, 8: False}
    client._private_ids()
    assert session.calls == 1, "the privacy map must be fetched once, not per search"


@pytest.mark.parametrize("invalid_id", [[], {}, True, 8.5, "bad", "0", -7])
def test_invalid_privacy_metadata_does_not_discard_valid_rows(invalid_id):
    session = _FakeSession([
        {"id": 7, "privacy": "private"},
        {"id": invalid_id, "privacy": "public"},
        {"id": "8", "privacy": "public"},
    ])
    client = Prowlarr(ProwlarrConfig(base_url="http://p:9696", api_key="k"), session)
    assert client._private_ids() == {7: True, 8: False}
    assert client._private_ids() == {7: True, 8: False}
    assert session.calls == 1


def test_a_result_is_marked_private_by_its_indexer_id():
    privacy = {7: True, 8: False}
    private = Prowlarr._to_release(
        {"title": "x", "indexerId": 7, "downloadUrl": "http://p/1?apikey=k",
         "infoHash": "AB" * 20}, privacy)
    public = Prowlarr._to_release(
        {"title": "x", "indexerId": 8, "infoHash": "AB" * 20}, privacy)

    assert private.private is True
    assert private.download_url == "http://p/1?apikey=k"
    assert public.private is False
    assert public.download_url.startswith("magnet:")


@pytest.mark.parametrize("invalid_id", [True, False, 8.5, 8.0, [], {}, "x", "０８", "0", -8, None])
def test_invalid_result_indexer_id_cannot_borrow_tracker_privacy(invalid_id):
    row = {"title": "x", "indexerId": invalid_id, "infoHash": "AB" * 20}
    privacy = {1: False, 8: False}
    result = Prowlarr._to_release(row, privacy)
    assert not result.download_url and result.privacy_lookup_incomplete
    assert Prowlarr._result_indexer_ids([row]) == frozenset()
    assert Prowlarr._result_indexer_ids([row], hash_only=True) == frozenset()
    supplied = Prowlarr._to_release({**row, "downloadUrl": "https://fixture.invalid/file"}, privacy)
    assert supplied.download_url == "https://fixture.invalid/file"
    assert not supplied.privacy_lookup_incomplete


@pytest.mark.parametrize("indexer_id", [8, "8"])
def test_valid_result_indexer_ids_keep_public_hash_download(indexer_id):
    row = {"title": "x", "indexerId": indexer_id, "infoHash": "AB" * 20}
    release = Prowlarr._to_release(row, {8: False})
    assert release.download_url.startswith("magnet:") and not release.privacy_lookup_incomplete
    assert Prowlarr._result_indexer_ids([row]) == frozenset({8})
    assert Prowlarr._result_indexer_ids([row], hash_only=True) == frozenset({8})


@pytest.mark.parametrize("privacy", [None, {}, {7: True}])
def test_unknown_indexer_privacy_does_not_invent_public_trackers(privacy):
    row = {"title": "x", "indexerId": 99, "infoHash": "AB" * 20}
    release = Prowlarr._to_release(row, privacy)
    assert release.download_url == ""
    assert release.privacy_lookup_incomplete
    assert not Prowlarr._to_release(row, {99: True}).privacy_lookup_incomplete
    assert not Prowlarr._to_release(row, {99: False}).privacy_lookup_incomplete
    assert Prowlarr._to_release({**row, "downloadUrl": "https://fixture.invalid/file"}, privacy).download_url == "https://fixture.invalid/file"
    assert Prowlarr._to_release({**row, "magnetUrl": "magnet:?xt=urn:btih:fixture"}, privacy).download_url == "magnet:?xt=urn:btih:fixture"


def test_details_guid_cannot_hide_incomplete_hash_privacy():
    row = {"title": "Fixture", "indexerId": 8, "infoHash": "AB" * 20,
           "guid": "https://fixture.invalid/details/1"}
    assert Prowlarr._result_indexer_ids([row], hash_only=True) == frozenset({8})
    unknown = Prowlarr._to_release(row, {})
    assert not unknown.download_url and unknown.privacy_lookup_incomplete
    public = Prowlarr._to_release(row, {8: False})
    assert public.download_url.startswith("magnet:") and not public.privacy_lookup_incomplete
    supplied = Prowlarr._to_release({**row, "downloadUrl": "https://fixture.invalid/file"}, {})
    assert supplied.download_url == "https://fixture.invalid/file"
    assert not supplied.privacy_lookup_incomplete


def test_privacy_failure_does_not_break_search():
    class _Broken:
        def get(self, *a, **kw):
            import requests
            raise requests.ConnectionError("nope")

    client = Prowlarr(ProwlarrConfig(base_url="http://p:9696", api_key="k"), _Broken())
    assert client._private_ids() == {}


@pytest.mark.parametrize("rows", [[], [{"id": 7, "privacy": "private"}]])
def test_privacy_lookup_retries_after_failure_and_caches_success(rows):
    """Verify privacy lookup retries transient failures and caches any valid response."""
    import requests

    class Session(_FakeSession):
        def get(self, url, **kwargs):
            """Fail the first GET request, then delegate to the fake session."""
            if self.calls == 0:
                self.calls += 1
                raise requests.ConnectionError("temporarily unavailable")
            return super().get(url, **kwargs)

    session = Session(rows)
    client = Prowlarr(ProwlarrConfig(base_url="http://p:9696", api_key="k"), session)
    expected = {row["id"]: True for row in rows}

    assert client._private_ids() == {}
    assert client._privacy is None
    assert client._private_ids() == expected
    assert client._private_ids() == expected
    assert session.calls == 2


# --- credential hygiene ------------------------------------------------------

def test_api_keys_are_stripped_before_display():
    assert "SECRET" not in sanitise_for_display(
        "http://prowlarr/1/download?apikey=SECRET&link=x")
    assert sanitise_for_display("") == ""


def test_a_private_tracker_password_is_never_returned_to_a_browser():
    redacted = redact_indexer({"type": "torznab", "name": "RetroWithin",
                               "api_key": "realkey", "private": True})
    assert redacted["api_key"] != "realkey"
    assert redacted["name"] == "RetroWithin"


def test_source_coverage_distinguishes_empty_feed_from_error_page(monkeypatch, tmp_path):
    from romarr.app import ROMarr
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "settings.json")})
    source = torznab()
    service.indexers = [source]
    monkeypatch.setattr("romarr.hub.searchable_plugins", lambda: [])
    monkeypatch.setattr(source, "_get", lambda **kw: "<html>Not a feed</html>")
    result = service.search("Fixture", "snes")
    assert not result["source_search_available"] and result["source_search_incomplete"]
    monkeypatch.setattr(source, "_get", lambda **kw: "<rss><channel/></rss>")
    result = service.search("Fixture", "snes")
    assert result["source_search_available"] and not result["source_search_incomplete"]


def test_nonempty_unusable_rss_is_not_success():
    from romarr.indexers import TorrentRss, TorrentRssConfig
    rss = TorrentRss(TorrentRssConfig(url="https://fixture.invalid"))
    for source in (torznab(), rss):
        result = source.parse("<rss><channel><item/></channel></rss>")
        assert (result.successful_queries, result.failed_queries) == (0, 1)
        empty = source.parse("<rss><channel/></rss>")
        assert (empty.successful_queries, empty.failed_queries) == (1, 0)
    result = rss.parse("<rss><channel><item><title>Missing link</title></item></channel></rss>")
    assert (result.successful_queries, result.failed_queries) == (0, 1)


def test_prowlarr_partial_query_coverage(monkeypatch):
    from romarr.indexers import OTHER_SEARCH_CATEGORIES
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"))
    def rows(term, categories, limit, **kwargs):
        if categories == OTHER_SEARCH_CATEGORIES:
            raise OSError("Fixture Other outage")
        return []
    monkeypatch.setattr(client, "_search_rows", rows)
    def unexpected_privacy_lookup(**kwargs):
        pytest.fail("No release rows require privacy classification")
    monkeypatch.setattr(client, "_private_ids", unexpected_privacy_lookup)
    result = client.search("Fixture")
    assert result == [] and result.successful_queries == 1 and result.failed_queries == 1


@pytest.mark.parametrize("games, other", [({"error": "invalid"}, [{"title": "valid Other"}]),
                                           ([{"title": "valid Games"}], [None]),
                                           (ValueError("invalid JSON"), [{"title": "valid Other"}]),
                                           ([{"title": "valid Games"}], [{"title": "corrupt Other", "size": "unknown"}]),
                                           ([{"title": "corrupt Games", "size": "unknown"}], [{"title": "valid Other"}])])
def test_prowlarr_malformed_category_preserves_other_results(games, other, monkeypatch):
    class Session:
        def get(self, url, **kwargs):
            body = other if "categories=8000" in url else games
            class Response(_FakeResponse):
                def json(self):
                    if isinstance(body, Exception):
                        raise body
                    return super().json()
            return Response(body)
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"), Session())
    monkeypatch.setattr(client, "_private_ids", lambda **kwargs: {})
    result = client.search("Fixture")
    assert len(result) == 1
    assert result[0].title.startswith("valid ")
    assert (result.successful_queries, result.failed_queries) == (1, 1)


@pytest.mark.parametrize("row", [{}, {"title": ""}, {"title": "   "}])
def test_prowlarr_empty_release_is_incomplete_coverage(monkeypatch, row):
    from romarr.indexers import SEARCH_CATEGORIES
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"))
    monkeypatch.setattr(client, "_private_ids", lambda **kwargs: {})
    monkeypatch.setattr(client, "_search_rows", lambda _term, categories, _limit, **kwargs:
                        [row] if categories == SEARCH_CATEGORIES else [])
    result = client.search("Fixture")
    assert result == [] and (result.successful_queries, result.failed_queries) == (1, 1)


def test_prowlarr_keeps_valid_rows_from_a_partially_malformed_category(monkeypatch):
    from romarr.indexers import OTHER_SEARCH_CATEGORIES
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"))
    monkeypatch.setattr(client, "_private_ids", lambda **kwargs: {})
    monkeypatch.setattr(client, "_search_rows", lambda _term, categories, _limit, **kwargs: [
        {"title": "valid Other"}, {"title": "corrupt", "size": "unknown"}, None
    ] if categories == OTHER_SEARCH_CATEGORIES else [{"title": "valid Games"}])
    result = client.search("Fixture")
    assert [r.title for r in result] == ["valid Games", "valid Other"]
    assert (result.successful_queries, result.failed_queries) == (1, 1)


def test_prowlarr_counts_preserved_rows_when_the_other_query_fails(monkeypatch):
    from romarr.indexers import OTHER_SEARCH_CATEGORIES
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"))
    monkeypatch.setattr(client, "_private_ids", lambda **kwargs: {})

    def rows(_term, categories, _limit, **kwargs):
        if categories == OTHER_SEARCH_CATEGORIES:
            raise OSError("fixture Other outage")
        return [{"title": "valid Games"}, {"title": "corrupt", "size": "unknown"}]

    monkeypatch.setattr(client, "_search_rows", rows)
    result = client.search("Fixture")
    assert [r.title for r in result] == ["valid Games"]
    assert result.successful_queries == 1
    assert result.failed_queries == 2

@pytest.mark.parametrize("failure", [503, 408, "timeout"])
def test_prowlarr_game_transport_failure_preserves_other_results(monkeypatch, failure):
    import requests
    from romarr.indexers import SEARCH_CATEGORIES, OTHER_SEARCH_CATEGORIES
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"))
    calls = []
    def rows(term, categories, limit, **kwargs):
        calls.append(categories)
        if categories == SEARCH_CATEGORIES:
            if failure == "timeout":
                raise requests.Timeout()
            response = requests.Response()
            response.status_code = failure
            raise requests.HTTPError(response=response)
        return [{"title": "valid Other"}]
    monkeypatch.setattr(client, "_search_rows", rows)
    monkeypatch.setattr(client, "_private_ids", lambda **kwargs: {})
    result = client.search("Fixture")
    assert calls == [SEARCH_CATEGORIES, OTHER_SEARCH_CATEGORIES]
    assert [release.title for release in result] == ["valid Other"]
    assert (result.successful_queries, result.failed_queries) == (1, 1)


@pytest.mark.parametrize("game_elapsed", [15, 45])
def test_prowlarr_uses_one_deadline_across_categories_and_privacy(monkeypatch, game_elapsed):
    from romarr import indexers
    import requests
    now = [100.0]
    monkeypatch.setattr(indexers.time, "monotonic", lambda: now[0])
    calls = []

    class Session:
        def get(self, url, **kwargs):
            calls.append((url, kwargs["timeout"]))
            if len(calls) == 1:
                now[0] += game_elapsed
                raise requests.Timeout()
            if "/search" in url:
                now[0] += 5
                return _FakeResponse([{"title": "Other release"}])
            return _FakeResponse([])

    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"), Session())
    result = client.search("Fixture")
    assert [timeout for _, timeout in calls] == [45, 60 - game_elapsed, 55 - game_elapsed]
    assert [release.title for release in result] == ["Other release"]
    assert (result.successful_queries, result.failed_queries) == (1, 1)


def test_prowlarr_active_body_deadline_preserves_completed_category():
    import threading
    import time

    started, release, finished = (threading.Event() for _ in range(3))
    calls = []
    class SlowResponse(_FakeResponse):
        def json(self):
            started.set()
            try:
                assert release.wait(5)
                return super().json()
            finally:
                finished.set()

    class Session:
        def get(self, url, **kwargs):
            calls.append(url)
            if "categories=8000" in url:
                return SlowResponse([{"title": "late Other"}])
            return _FakeResponse([{"title": "Game", "indexerId": 99,
                                   "infoHash": "AB" * 20,
                                   "downloadUrl": "https://fixture.invalid/game"}])

    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid",
                                    api_key="fixture", timeout=0.3), Session())
    try:
        before = time.monotonic()
        result = client.search("Fixture")
        assert time.monotonic() - before < 2
        assert started.is_set() and not finished.is_set()
        assert [r.download_url for r in result] == ["https://fixture.invalid/game"]
        assert (result.successful_queries, result.failed_queries) == (1, 1)
        assert len(calls) == 2
    finally:
        release.set()
    assert finished.wait(2)


@pytest.mark.parametrize("other_category", [False, True])
def test_prowlarr_expired_requests_retain_bounded_slots(other_category):
    import threading
    import time
    import requests
    from copy import copy

    release = threading.Event()
    started = []
    class Session:
        def get(self, url, **kwargs):
            started.append(url)
            assert release.wait(5)
            return _FakeResponse([])

    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid",
                                    api_key="fixture"), Session())
    try:
        for _ in range(2):
            with pytest.raises(requests.Timeout, match="deadline"):
                client._requests.json_until(client._session, "http://fixture.invalid",
                                            deadline=time.monotonic() + 0.2,
                                            other_category=other_category)
        other = copy(client)
        with pytest.raises(requests.Timeout, match="still in flight"):
            other._requests.json_until(other._session, "http://fixture.invalid",
                                       deadline=time.monotonic() + 1,
                                       other_category=other_category)
        assert len(started) == 2
    finally:
        release.set()


def test_two_expired_game_workers_leave_capacity_for_both_other_queries():
    import threading
    from copy import copy
    from concurrent.futures import ThreadPoolExecutor

    release = threading.Event()
    game_started = threading.Barrier(2)
    calls = []

    class Session:
        def get(self, url, **kwargs):
            if "categories=1000" in url:
                calls.append("game")
                game_started.wait(3)
                assert release.wait(5)
                return _FakeResponse([])
            if "categories=8000" in url:
                calls.append("other")
                return _FakeResponse([{"title": "Fixture Other",
                                       "downloadUrl": "https://fixture.invalid/other"}])
            return _FakeResponse([])

    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid",
                                    api_key="fixture", timeout=0.8), Session())
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(copy(client).search, term) for term in ("Fixture", "Fixture SNES")]
            results = [job.result(timeout=3) for job in jobs]
        assert calls.count("game") == 2 and calls.count("other") == 2
        assert not release.is_set()
        for result in results:
            assert [r.download_url for r in result] == ["https://fixture.invalid/other"]
            assert (result.successful_queries, result.failed_queries) == (1, 1)
    finally:
        release.set()


def test_hash_only_game_resolves_public_privacy_before_slow_other(monkeypatch):
    """A slow Other category cannot erase a usable public Game result."""
    from romarr import indexers
    import requests
    now = [100.0]
    monkeypatch.setattr(indexers.time, "monotonic", lambda: now[0])
    calls = []

    class Session:
        def get(self, url, **kwargs):
            if "categories=1000" in url:
                calls.append("game")
                now[0] += 35
                return _FakeResponse([{"title": "Game", "indexerId": 11,
                                       "infoHash": "AB" * 20}])
            if "categories=8000" in url:
                calls.append("other")
                now[0] += kwargs["timeout"]
                raise requests.Timeout()
            calls.append("privacy")
            now[0] += 1
            return _FakeResponse([{"id": 11, "privacy": "public"}])

    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid",
                                    api_key="fixture"), Session())
    result = client.search("Fixture")
    assert calls == ["game", "privacy", "other"]
    assert result[0].download_url.startswith("magnet:?xt=urn:btih:")
    assert (result.successful_queries, result.failed_queries) == (1, 1)



@contextmanager
def _local_http_server(handler, *, stop=None):
    import threading
    from http.server import ThreadingHTTPServer
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        if stop is not None:
            stop.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_prowlarr_trickling_json_releases_worker_slots():
    """Real HTTP body activity must not indefinitely occupy either JSON slot."""
    import threading
    import time
    from http.server import BaseHTTPRequestHandler
    import requests

    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if self.path == "/ready":
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"[]")
                return
            self.send_header("Content-Length", "100000")
            self.end_headers()
            try:
                while not stop.wait(0.015):
                    self.wfile.write(b" ")
                    self.wfile.flush()
            except OSError:
                pass

        def log_message(self, *_args):
            pass

    with _local_http_server(Handler, stop=stop) as url:
        client = Prowlarr(ProwlarrConfig(base_url=url, api_key="fixture"))
        for _ in range(2):
            with pytest.raises(requests.Timeout):
                client._requests.json_until(client._session, url + "/slow",
                                            deadline=time.monotonic() + 0.15)
        # Give each expired worker a bounded opportunity to finish its active
        # socket read, without allowing an unbounded replacement worker.
        limit = time.monotonic() + 2
        while True:
            try:
                assert client._requests.json_until(
                    client._session, url + "/ready", deadline=time.monotonic() + 0.5) == []
                break
            except requests.Timeout:
                if time.monotonic() >= limit:
                    pytest.fail("Expired active response did not release a worker slot")
                time.sleep(0.03)


@pytest.mark.parametrize("visibility", ["public", "private", "missing", "failed"])
def test_warm_privacy_refresh_is_bounded_and_does_not_guess(visibility):
    import requests
    calls = []

    class Session:
        def get(self, url, **kwargs):
            if url.endswith("/api/v1/indexer"):
                calls.append("privacy")
                if visibility == "failed":
                    raise requests.ConnectionError("fixture")
                return _FakeResponse([{"id": 7, "privacy": "private"}] +
                                     ([{"id": 11, "privacy": visibility}]
                                      if visibility != "missing" else []))
            if "categories=8000" in url:
                calls.append("other")
                return _FakeResponse([])
            calls.append("game")
            return _FakeResponse([{"title": "New", "indexerId": 11,
                                   "infoHash": "AB" * 20}])

    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"), Session())
    client._privacy = {7: True}
    result = client.search("Fixture")
    assert calls == ["game", "privacy", "other"]
    assert len(result) == 1
    assert result[0].download_url.startswith("magnet:") == (visibility == "public")
    assert client._privacy[7] is True
    if visibility in ("missing", "failed"):
        assert 11 not in client._privacy


@pytest.mark.parametrize("compressed", [False, True])
def test_prowlarr_json_byte_limit_preserves_other_and_releases_slot(monkeypatch, compressed):
    import gzip
    from http.server import BaseHTTPRequestHandler
    from romarr import indexers
    payload = b"[" + b" " * 4096 + b"]"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"[]" if "categories=8000" in self.path else payload
            if compressed:
                body = gzip.compress(body)
            self.send_response(200)
            if compressed:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    monkeypatch.setattr(indexers, "MAX_PROWLARR_JSON_BYTES", 64)
    with _local_http_server(Handler) as url:
        client = Prowlarr(ProwlarrConfig(base_url=url, api_key="fixture", timeout=2))
        try:
            for _ in range(3):
                result = client.search("Fixture")
                assert result == []
                assert (result.successful_queries, result.failed_queries) == (1, 1)
        finally:
            client._session.close()


def test_prowlarr_json_cap_also_applies_to_requests_adapter(monkeypatch):
    import time
    import requests
    from romarr import indexers
    monkeypatch.setattr(indexers, "MAX_PROWLARR_JSON_BYTES", 16)

    class Session:
        def get(self, url, **kwargs):
            response = requests.Response()
            response.status_code = 200
            response._content = b"[" + b" " * 64 + b"]"
            response._content_consumed = True
            return response

    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"), Session())
    with pytest.raises(ValueError, match="size limit"):
        client._requests.json_until(client._session, "http://fixture.invalid",
                                    deadline=time.monotonic() + 1)


@pytest.mark.parametrize("code", [301, 302, 307, 308])
def test_prowlarr_json_redirect_is_not_read_or_followed(monkeypatch, code):
    """Reject a redirect before Requests can buffer its body or send the key."""
    import time
    from http.server import BaseHTTPRequestHandler
    import requests

    paths = []
    original_content = requests.Response.content
    def guarded_content(response):
        if response.status_code == code:
            pytest.fail("Requests tried to consume the redirect body")
        return original_content.fget(response)
    monkeypatch.setattr(requests.Response, "content", property(guarded_content))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            if self.path == "/redirect":
                self.send_response(code)
                self.send_header("Location", "/target")
                self.send_header("Content-Length", "65536")
                self.end_headers()
                try:
                    self.wfile.write(b"x" * 65536)
                except OSError:
                    pass
            else:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"[]")

        def log_message(self, *_args):
            pass

    with _local_http_server(Handler) as url:
        with requests.Session() as session:
            session.trust_env = False
            client = Prowlarr(ProwlarrConfig(base_url=url, api_key="fixture"), session)
            with pytest.raises(requests.HTTPError, match="Prowlarr JSON redirect"):
                client._requests.json_until(session, url + "/redirect",
                                            deadline=time.monotonic() + 3)
            assert paths == ["/redirect"]
            assert client._requests.json_until(session, url + "/target",
                                               deadline=time.monotonic() + 3) == []
            assert paths == ["/redirect", "/target"]


def test_other_new_tracker_can_use_remaining_privacy_budget():
    """An early Game lookup failure must not suppress a distinct Other ID."""
    import requests
    calls = []
    class Session:
        def get(self, url, **kwargs):
            if "/indexer" in url:
                calls.append("privacy")
                if calls.count("privacy") == 1:
                    raise requests.Timeout("first lookup")
                return _FakeResponse([{"id": 12, "privacy": "public"}])
            if "categories=8000" in url:
                calls.append("other")
                return _FakeResponse([{"title": "Other", "indexerId": 12, "infoHash": "AB" * 20}])
            calls.append("game")
            return _FakeResponse([{"title": "Game", "indexerId": 11, "infoHash": "CD" * 20}])
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"), Session())
    game, other = client.search("Fixture")
    assert calls == ["game", "privacy", "other", "privacy"]
    assert game.privacy_lookup_incomplete and not game.download_url
    assert other.download_url.startswith("magnet:") and not other.privacy_lookup_incomplete


@pytest.mark.parametrize("game_usable", [False, True])
def test_category_duplicate_retains_usable_link_and_own_categories(game_usable):
    class Session:
        def get(self, url, **kwargs):
            if "/indexer" in url:
                return _FakeResponse([])
            common = {"title": "Fixture", "guid": "same", "indexerId": 11, "infoHash": "AB" * 20}
            if "categories=8000" in url:
                return _FakeResponse([{**common, "downloadUrl": "https://fixture.invalid/other",
                                       "categories": [{"id": 8000}]}])
            return _FakeResponse([{**common, "downloadUrl": "https://fixture.invalid/game" if game_usable else "",
                                   "categories": [{"id": 1000}]}])
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"), Session())
    result = client.search("Fixture")
    assert len(result) == 1
    assert result[0].download_url == "https://fixture.invalid/" + ("game" if game_usable else "other")
    assert result[0].categories == ((1000,) if game_usable else (8000,))


@pytest.mark.parametrize("visibility", ["private", "missing", "failed", "public"])
@pytest.mark.parametrize("other_only", [False, True])
def test_search_does_not_synthesize_magnet_from_stale_public_cache(visibility, other_only):
    import requests
    calls = []
    class Session:
        def get(self, url, **kwargs):
            if "/indexer" in url:
                calls.append("privacy")
                if visibility == "failed":
                    raise requests.ConnectionError("fixture failure")
                return _FakeResponse([] if visibility == "missing" else
                                     [{"id": 11, "privacy": visibility}])
            if ("categories=8000" in url) == other_only:
                return _FakeResponse([{"title": "Fixture", "indexerId": 11, "infoHash": "AB" * 20}])
            return _FakeResponse([])
    client = Prowlarr(ProwlarrConfig(base_url="http://fixture.invalid", api_key="fixture"), Session())
    client._privacy = {11: False}
    result = client.search("Fixture")
    assert calls == ["privacy"]
    assert len(result) == 1
    assert bool(result[0].download_url) == (visibility == "public")
    assert result[0].private == (visibility == "private")
