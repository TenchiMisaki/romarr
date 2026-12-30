"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import pytest
from test_game_packages import BASE_PKG, PS4, download_with, make, plan_ps4

from romarr.library import import_rom


@pytest.mark.usefixtures("symlink_capability")
def test_plan_never_matches_a_linked_game_folder(tmp_path):
    make(tmp_path / "elsewhere", "base.pkg", BASE_PKG)
    (tmp_path / "ps4").mkdir()
    (tmp_path / "ps4" / "TLOU").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    routes = plan_ps4([("u.pkg", "update", "CUSA00552")], tmp_path / "ps4", "The Last of Us")
    assert routes == {"u.pkg": "The Last of Us/update"}

@pytest.mark.usefixtures("symlink_capability")
def test_import_never_writes_through_a_linked_game_folder(tmp_path):
    library = tmp_path / "library"
    (tmp_path / "elsewhere").mkdir()
    (library / "ps4").mkdir(parents=True)
    (library / "ps4" / "Game").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    download = download_with(tmp_path, {"base.pkg": BASE_PKG})
    result, = import_rom(download, PS4, library, package_folders=True, game_title="Game")
    assert result.ok and result.destination == library / "ps4" / "base.pkg"
    assert not any((tmp_path / "elsewhere").iterdir())
