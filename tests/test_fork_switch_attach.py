"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import os

import pytest
from test_switch_attach import BASE, UPDATE, _library_with_base, make

from romarr.library import import_rom
from romarr.platforms import resolve
from romarr.switch_attach import attach_dir, is_real_directory_chain


@pytest.mark.usefixtures("symlink_capability")
def test_a_linked_game_folder_is_never_followed(tmp_path):
    outside = tmp_path / "outside"
    make(outside, "Bayonetta 2 [01007960049A0000][v0].nsz")
    shelf = tmp_path / "switch"
    shelf.mkdir()
    os.symlink(outside, shelf / "Bayonetta 2", target_is_directory=True)
    assert attach_dir(UPDATE, shelf) is None

@pytest.mark.usefixtures("symlink_capability")
def test_a_linked_update_folder_is_refused(tmp_path):
    make(tmp_path, BASE)
    elsewhere = tmp_path.parent / (tmp_path.name + "-elsewhere")
    elsewhere.mkdir()
    os.symlink(elsewhere, tmp_path / "Bayonetta 2" / "update", target_is_directory=True)
    assert attach_dir(UPDATE, tmp_path) is None
    assert not is_real_directory_chain(tmp_path, tmp_path / "Bayonetta 2" / "update")

@pytest.mark.usefixtures("symlink_capability")
def test_folder_swapped_for_a_link_before_publication_is_refused(tmp_path, monkeypatch):
    library, download = _library_with_base(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    import romarr.library as library_module
    real_attach = library_module.switch_attach_dir

    def attach_then_swap(name, platform_folder, *known):
        target = real_attach(name, platform_folder, *known)
        (target.parent / "update").symlink_to(outside, target_is_directory=True)
        return target

    monkeypatch.setattr(library_module, "switch_attach_dir", attach_then_swap)
    result, = import_rom(download, resolve("switch"), library, switch_extras=True)
    assert not result.ok and "link" in result.reason
    assert not any(outside.iterdir())
