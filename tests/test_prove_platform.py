"""Regression tests for the cross-platform runtime probe."""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from scripts import prove_platform


def test_handheld_projection_probe_uses_real_projection_code(tmp_path, monkeypatch):
    monkeypatch.setattr(prove_platform, "FAILURES", [])
    monkeypatch.setattr(sys, "path", sys.path.copy())

    prove_platform.prove_handheld_projection(tmp_path)

    assert not prove_platform.FAILURES
    source = tmp_path / "projection-library" / "gba" / "Proof (World).gba"
    projected = tmp_path / "projection-device" / "gba" / source.name
    from romarr.handheld_sync import hardlinks_work

    assert projected.read_bytes() == source.read_bytes()
    assert projected.samefile(source) == hardlinks_work(projected.parent)


@pytest.mark.parametrize("installed_slugs", [[], ["first"]])
def test_plugin_probe_rejects_incomplete_registry(tmp_path, monkeypatch, installed_slugs):
    expected = ["first", "second"]
    installed = [SimpleNamespace(slug=slug) for slug in installed_slugs]
    hub = ModuleType("rom_hub")
    hub.registry = SimpleNamespace(
        Registry=lambda _home: SimpleNamespace(installed=lambda: installed))
    host = ModuleType("rom_hub.broker.host")

    def unexpected_handshake(*args, **kwargs):
        pytest.fail("a partial registry must fail before starting handshakes")

    host.PluginProcess = unexpected_handshake
    host.plugin_environment = lambda: {}
    monkeypatch.setitem(sys.modules, "rom_hub", hub)
    monkeypatch.setitem(sys.modules, "rom_hub.broker", ModuleType("rom_hub.broker"))
    monkeypatch.setitem(sys.modules, "rom_hub.broker.host", host)
    monkeypatch.setenv("ROM_HUB_HOME", str(tmp_path))
    monkeypatch.setattr(prove_platform, "install_starter_pack", lambda _server: expected)
    monkeypatch.setattr(prove_platform, "FAILURES", [])

    prove_platform.prove_plugins(SimpleNamespace(hub_home=tmp_path))

    assert prove_platform.FAILURES == ["the registry contains every starter plugin"]


def test_proof_server_isolates_database_and_authentication(tmp_path, monkeypatch):
    monkeypatch.setenv("ROMARR_DATABASE_URL", "postgresql://fixture.invalid/production")
    monkeypatch.setenv("ROMARR_AUTH", "disabled")
    monkeypatch.setenv("ROMARR_PASSWORD", "inherited-fixture")
    monkeypatch.setenv("QBITTORRENT_URL", "https://fixture.invalid")
    monkeypatch.setenv("PATH", "fixture-path")
    server = prove_platform.Server(tmp_path)
    env = server.env()
    assert "ROMARR_DATABASE_URL" not in env
    assert "ROMARR_PASSWORD" not in env
    assert "QBITTORRENT_URL" not in env
    assert env["PATH"] == "fixture-path"
    assert env["ROMARR_AUTH"] == "enabled"
    assert env["ROMARR_DATA"] == str(tmp_path / "config" / "romarr.json")
