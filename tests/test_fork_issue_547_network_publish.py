"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

import pytest

from romarr import library


@pytest.mark.skipif(os.name == "nt", reason="Linux /proc/self/mountinfo paths")
def test_mountinfo_detects_nfs_and_fuse_user_shares(tmp_path, monkeypatch):
    info = (
        "22 1 8:1 / / rw - ext4 /dev/sda1 rw\n"
        "40 22 0:50 / /roms rw - nfs4 tower:/mnt/user/roms rw\n"
        "41 22 0:51 / /mnt/user rw - fuse.shfs shfs rw\n"
        "42 22 0:52 / /mnt/my\\040games rw - cifs //nas/games rw\n"
    )
    real_read = Path.read_text

    def fake_read(self, *a, **kw):
        if self.as_posix() == "/proc/self/mountinfo":
            return info
        return real_read(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", fake_read)
    monkeypatch.setattr(library.os.path, "realpath", lambda p: str(p))
    assert library.network_filesystem(PurePosixPath("/roms/gba"))
    assert library.network_filesystem(PurePosixPath("/mnt/user/share/gba"))
    assert library.network_filesystem(PurePosixPath("/mnt/my games/snes"))
    assert not library.network_filesystem(PurePosixPath("/romsets/gba"))
    assert not library.network_filesystem(PurePosixPath("/data/gba"))
