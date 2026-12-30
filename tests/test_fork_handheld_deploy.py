"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import os

from romarr import handheld_deploy as hd


def test_secret_store_is_private(tmp_path):
    store = hd.SecretStore(tmp_path / "secrets.json")
    if os.name == "nt":
        store.set("deploy-rom:rg", "abc")
    else:
        previous_umask = os.umask(0o477)
        try:
            store.set("deploy-rom:rg", "abc")
        finally:
            os.umask(previous_umask)
    assert store.get("deploy-rom:rg") == "abc"
    if os.name == "posix":
        assert (tmp_path / "secrets.json").stat().st_mode & 0o777 == 0o600
    store.rename("deploy-rom:rg", "deploy-rom:rg2")
    assert not store.has("deploy-rom:rg") and store.has("deploy-rom:rg2")
