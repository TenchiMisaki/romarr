"""Persistent download ledger rows keep stable and distinct identities."""

from romarr.downloaders import _ledger_key


def test_persistent_id_survives_changes_to_download_metadata():
    first = {"id": 17, "url": "https://example.test/first", "at": "first"}
    updated = {**first, "url": "https://example.test/updated", "at": "later"}

    assert _ledger_key(first) == _ledger_key(updated)
    assert _ledger_key(first) != _ledger_key({**updated, "id": 18})


def test_legacy_rows_distinguish_repeated_downloads_from_the_same_url():
    first = {"url": "https://example.test/game", "at": "first"}
    second = {**first, "at": "second"}

    assert _ledger_key(first) != _ledger_key(second)
    assert _ledger_key(first) != _ledger_key({**first, "id": first["url"]})
