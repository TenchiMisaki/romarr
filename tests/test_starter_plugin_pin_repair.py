"""An earlier managed release remains repairable after the starter pin moves."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from romarr import preinstalled_plugins as plugins


@pytest.mark.parametrize(
    ("registered_ref", "enabled", "expected"),
    [
        ("v0.4.1", True, "repaired"),
        ("v0.4.1", False, "offered"),
        ("v0.5.0", True, "offered"),
        (None, True, "offered"),
    ],
)
def test_moving_starter_pin_preserves_repair_and_operator_choices(
    monkeypatch, tmp_path, registered_ref, enabled, expected,
):
    slug = "archive-org"
    repository = "https://git.romarr.app/romarr/rom-hub-archive-org"
    old_ref = "v0.4.1"
    marker = tmp_path / plugins.MARKER_NAME
    marker.write_text(json.dumps({slug: old_ref}), encoding="utf-8")
    state = (
        {slug: {"source": repository, "ref": registered_ref, "enabled": enabled}}
        if registered_ref is not None
        else {}
    )
    installs = []

    def install(repo, *, ref):
        installs.append((repo, ref))

    registry = SimpleNamespace(Registry=lambda _home: SimpleNamespace(install=install))
    monkeypatch.setattr(plugins.hub, "available", lambda: True)
    monkeypatch.setattr(plugins.hub, "plugin_update_guard", lambda: nullcontext(True))
    monkeypatch.setattr(plugins.hub, "_import", lambda: (None, registry))
    monkeypatch.setattr(plugins.hub, "_read_plugin_state", lambda _home: state)

    outcome = plugins.preinstall(
        slug, repository, "v0.6.0", home=tmp_path,
        env={"ROMARR_BUNDLED_PLUGINS": str(tmp_path / "bundled")},
    )

    assert outcome == expected
    assert installs == ([(repository, old_ref)] if expected == "repaired" else [])
    assert json.loads(marker.read_text(encoding="utf-8")) == {slug: old_ref}
