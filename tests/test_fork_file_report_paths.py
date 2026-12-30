"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import os

import pytest
from test_file_report_paths import fixture as fixture
from test_file_report_paths import (
    link,
    review,
)

from romarr import file_reports as reports


@pytest.mark.parametrize("replace_root", [False, True])
@pytest.mark.usefixtures("secure_report_move")
def test_interrupted_recovery_never_hashes_a_replaced_path(fixture, monkeypatch, replace_root):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    assert row.get("sha256"), row
    service.quarantine(row["id"])
    row = service._read(row["id"])
    row["quarantine_state"] = "moving"
    service._save(row)
    if replace_root:
        root.rename(root.with_name("original-library"))
        link(root, outside, True)
    else:
        held = root / ".romarr-file-quarantine" / row["id"]
        held.rename(held.with_name("saved"))
        link(held, outside / "game.rom")
    def forbidden(source):
        """An unsafe recovery path must fail before reading any bytes."""
        raise AssertionError("Recovery attempted to hash a replaced path")
    monkeypatch.setattr(reports, "_digest", forbidden)
    assert service._read(row["id"])["quarantine_state"] == "moving"
    assert (outside / "game.rom").read_bytes() == b"outside private fixture"

@pytest.mark.skipif(os.name == "nt", reason="Android dirfd simulation requires POSIX filesystem APIs")
def test_android_private_anchor_never_opens_filesystem_root(tmp_path, monkeypatch):
    """Android's private native anchor works when SELinux denies opening '/'."""
    import json
    anchor = tmp_path / "app-files"
    root = anchor / "library"
    root.mkdir(parents=True)
    monkeypatch.setattr(reports.sys, "platform", "android")
    monkeypatch.setenv("ROMARR_ANDROID_FILES_ROOT", str(anchor))
    monkeypatch.setenv("ROMARR_ANDROID_FILES_ID", json.dumps([anchor.stat().st_dev, anchor.stat().st_ino]))
    from threading import get_ident

    original = os.open
    test_thread = get_ident()
    opened = []
    def guarded(path, *args, **kwargs):
        """Simulate Android policy only for the thread running this test."""
        if get_ident() == test_thread:
            opened.append(str(path))
            if str(path) == "/":
                raise PermissionError("SELinux filesystem root denied")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(os, "open", guarded)
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {guarded})
    with reports._PinnedLibrary(root) as pins:
        assert pins.root_id == [root.stat().st_dev, root.stat().st_ino]
    assert opened == [str(anchor), "library"]
