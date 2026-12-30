"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from romarr import file_reports as reports


def test_macos_fails_closed_when_a_secure_move_is_unavailable(tmp_path, monkeypatch):
    import ctypes

    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace())
    monkeypatch.setattr(reports, "sys", SimpleNamespace(platform="darwin"))
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_bytes(b"source")
    target.write_bytes(b"target")
    with pytest.raises(ValueError, match="Secure non-overwriting moves are unavailable"):
        reports._move_no_replace(source, target)
    assert source.read_bytes() == b"source"
    assert target.read_bytes() == b"target"
