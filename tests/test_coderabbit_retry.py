"""Test retry eligibility and durable write receipts without GitHub writes."""
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "coderabbit_retry", Path(__file__).resolve().parents[1] / "scripts" / "coderabbit_retry.py")
retry = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(retry)


def test_stale_review_sends_nothing(tmp_path, monkeypatch):
    """Leave no attempt when the PR or the review status no longer matches."""
    monkeypatch.setattr(retry, "current", lambda _: False)
    retry.send(SimpleNamespace(epoch=0), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not hasattr(os, "O_DIRECTORY"), reason="Linux runner receipt uses directory fsync")
@pytest.mark.parametrize("ambiguous", [False, True])
def test_restart_does_not_repeat_attempt(tmp_path, monkeypatch, ambiguous):
    """Preserve the pre-write intent for successful and ambiguous comments."""
    args = SimpleNamespace(pr=25, head="a" * 40, epoch=0)
    attempts = []

    def post(pr):
        """Observe the persisted intent before simulating a comment result."""
        assert (tmp_path / "attempted").is_file()
        attempts.append(pr)
        if ambiguous:
            raise OSError("connection lost")
        return {"html_url": "https://github.com/TenchiMisaki/romarr/pull/25#issuecomment-1"}

    monkeypatch.setattr(retry, "current", lambda _: True)
    monkeypatch.setattr(retry, "post_comment", post)
    # This test exercises the receipt protocol, not Linux directory fsync.
    synced = []
    monkeypatch.setattr(retry, "sync_receipt_directory", synced.append)
    if ambiguous:
        with pytest.raises(OSError):
            retry.send(args, tmp_path)
    else:
        retry.send(args, tmp_path)
    retry.send(args, tmp_path)
    assert len(attempts) == 1
    assert synced == [tmp_path] * (1 if ambiguous else 2)
    assert (tmp_path / "sent").exists() != ambiguous


def test_metadata_retries_transient_failure(monkeypatch):
    """Retry a GitHub 503 and preserve the shared metadata request headers."""
    calls = []
    waits = []
    headers = {"Authorization": "Bearer synthetic"}

    def read(url, *, headers):
        """Fail one metadata read and then return a response."""
        calls.append((url, headers))
        if len(calls) == 1:
            raise retry.metadata.GitHubMetadataError("http_error", status_code=503)
        return {"ok": True}

    monkeypatch.setattr(retry.metadata, "read_json", read)
    monkeypatch.setattr(retry, "sleep", waits.append)
    assert retry.read_api("user", headers) == {"ok": True}
    assert calls == [("https://api.github.com/user", headers)] * 2
    assert waits == [5]
