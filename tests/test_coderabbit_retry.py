"""Test retry eligibility and durable write receipts without GitHub writes."""
import importlib.util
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


@pytest.mark.parametrize("ambiguous", [False, True])
def test_restart_does_not_repeat_attempt(tmp_path, monkeypatch, ambiguous):
    """Preserve the pre-write intent for successful and ambiguous comments."""
    args = SimpleNamespace(pr=25, head="a" * 40, epoch=0)
    attempts = []

    def post(path, *options):
        """Observe the persisted intent before simulating a comment result."""
        assert (tmp_path / "attempted").is_file()
        attempts.append((path, options))
        if ambiguous:
            raise OSError("connection lost")
        return {"html_url": "https://github.com/TenchiMisaki/romarr/pull/25#issuecomment-1"}

    monkeypatch.setattr(retry, "current", lambda _: True)
    monkeypatch.setattr(retry, "api", post)
    if ambiguous:
        with pytest.raises(OSError):
            retry.send(args, tmp_path)
    else:
        retry.send(args, tmp_path)
    retry.send(args, tmp_path)
    assert len(attempts) == 1
    assert (tmp_path / "sent").exists() != ambiguous
