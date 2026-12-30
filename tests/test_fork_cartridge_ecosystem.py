"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import pytest

from romarr.cartridge import CartridgeHub


def test_cartridge_hub_launch_installed(tmp_path, monkeypatch):
    hub = CartridgeHub(tmp_path)
    cartridge_exe = tmp_path / "tools" / "cartridge" / "Cartridge.exe"
    cartridge_exe.parent.mkdir(parents=True, exist_ok=True)
    cartridge_exe.write_bytes(b"dummy exe")

    spawned = []
    def record_spawn(args, cwd, *, shell=False):
        spawned.append((args, cwd, shell))

    monkeypatch.setattr("subprocess.Popen", record_spawn)

    result = hub.launch(port=6868, game_id="super-mario-64")
    assert result["ok"] is True
    assert result["launched"] is True
    assert spawned == [
        ([str(cartridge_exe), "--game", "super-mario-64"], str(hub.root), False),
    ]

@pytest.mark.parametrize("game_id", [
    "--help", "game id", "game;whoami", 'game"extra', "game\nother",
    "game/path", "é", "a" * 65,
])
def test_cartridge_launch_rejects_unsafe_argument(tmp_path, monkeypatch, game_id):
    hub = CartridgeHub(tmp_path)
    binary = hub.root / "Cartridge.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"dummy exe")
    spawned = []
    monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: spawned.append(args))

    with pytest.raises(ValueError, match="Invalid game id"):
        hub.launch(game_id=game_id)
    assert spawned == []

@pytest.mark.parametrize("game_id", ["id:123", "game_1.0", "A" * 64])
def test_cartridge_launch_preserves_valid_identifier(tmp_path, monkeypatch, game_id):
    hub = CartridgeHub(tmp_path)
    binary = hub.root / "Cartridge.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"dummy exe")
    spawned = []
    monkeypatch.setattr(
        "subprocess.Popen", lambda args, cwd, *, shell=False: spawned.append((args, shell))
    )

    assert hub.launch(game_id=game_id)["ok"]
    assert spawned == [([str(binary), "--game", game_id], False)]
