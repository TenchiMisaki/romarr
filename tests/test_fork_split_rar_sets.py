"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from pathlib import Path

import pytest
from test_split_rar_sets import write_set

from romarr import library


@pytest.mark.usefixtures("symlink_capability")
def test_unar_links_for_a_numbered_set_are_removed_on_close(tmp_path):
    """The temporary RAR-named links unar needs for `.001` sets go away with the source."""
    paths = write_set(tmp_path, "num")
    source = library._RarToolSource(paths[0], library.RarTool("unar", "unar", "lsar"), paths)
    staged = Path(source.archive).parent
    assert source.archive.name == "set.rar"
    assert sorted(p.name for p in staged.iterdir()) == ["set.r00", "set.r01", "set.rar"]
    source.close()
    assert not staged.exists()

@pytest.mark.usefixtures("symlink_capability")
def test_a_volume_linked_outside_the_download_is_refused_before_reading(tmp_path, monkeypatch):
    """A later volume that is a symlink out of the download stops the import before any tool runs."""
    outside = tmp_path / "outside.part02.rar"
    paths = write_set(tmp_path / "download", "part")
    outside.write_bytes(paths[1].read_bytes())
    paths[1].unlink()
    paths[1].symlink_to(outside)
    opened = []
    monkeypatch.setattr(library, "rar_sets", lambda files: opened.append(files) or ({}, set()))
    with pytest.raises(ValueError, match="escapes download directory"):
        library._DirectorySource(tmp_path / "download")
    assert opened == []
