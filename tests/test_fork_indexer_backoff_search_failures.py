"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from test_indexer_backoff_search_failures import (
    _Failing,
    _http_error,
    _Platform,
    _romarr,
)

from romarr.indexer_status import PERIODS


def test_the_second_term_is_not_sent_after_the_first_failed(tmp_path, monkeypatch):
    """Once one term has failed on an indexer, a queued term skips it."""
    from concurrent.futures import ThreadPoolExecutor

    # Queue both terms on a real single-worker executor so the second cannot
    # begin before the first failure is recorded. Delaying Prowlarr does not
    # order direct indexer tasks. The overlapping test above separately
    # exercises the case where both terms are already in flight.
    monkeypatch.setattr("romarr.app.ThreadPoolExecutor",
                        lambda **_kwargs: ThreadPoolExecutor(max_workers=1))
    service = _romarr(tmp_path)
    service.indexers = [_Failing("Direct", _http_error(503))]
    service._search_releases("Super Metroid", _Platform())

    assert service.indexer_status.blocked_for("Direct") == PERIODS[1]
    assert service.indexers[0].terms == ["Super Metroid"]
