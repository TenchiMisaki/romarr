"""Check that the hosted plugin probe rejects missing starter plugins."""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from scripts import prove_platform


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
    monkeypatch.setitem(sys.modules, "rom_hub", hub)
    monkeypatch.setitem(sys.modules, "rom_hub.broker", ModuleType("rom_hub.broker"))
    monkeypatch.setitem(sys.modules, "rom_hub.broker.host", host)
    monkeypatch.setenv("ROM_HUB_HOME", str(tmp_path))
    monkeypatch.setattr(prove_platform, "install_starter_pack", lambda _server: expected)
    monkeypatch.setattr(prove_platform, "FAILURES", [])

    prove_platform.prove_plugins(SimpleNamespace(hub_home=tmp_path))

    assert prove_platform.FAILURES == ["the registry contains every starter plugin"]
