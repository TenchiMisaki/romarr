"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import base64
import json
import secrets

import pytest
from test_auth_http import get
from test_auth_http import server as server

from romarr.app import ROMarr


@pytest.mark.parametrize("legacy", [False, True], ids=["redacted", "legacy"])
def test_credential_free_restore_preserves_auth_after_restart(server, tmp_path, legacy):
    base, service = server
    password = secrets.token_urlsafe(24)
    api_key = secrets.token_urlsafe(24)
    credentials = {
        "_password_hash": service.auth.hash_password(password),
        "_api_key": api_key,
        "_totp_secret": base64.b32encode(secrets.token_bytes(10)).decode("ascii"),
        "_totp_backup": [secrets.token_hex(8)],
    }
    service.store.settings.update(credentials, min_seeders=7)
    service.store.save(raise_on_error=True)
    status, raw, _ = get(base + "/api/v1/backup", key="testkey")
    assert status == 200
    backup = json.loads(raw)
    assert backup["contains_secrets"] is False
    assert all(backup["settings"][key] == "" for key in credentials)
    if legacy:
        del backup["contains_secrets"]
    service.store.settings["min_seeders"] = 1

    status, _, _ = get(base + "/api/v1/restore", key="testkey", method="POST",
                       body=backup)
    assert status == 200

    restarted = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    assert restarted.store.settings["min_seeders"] == 7
    assert restarted.auth.check_password(password)
    assert restarted.auth.check_key(api_key)
    assert {key: restarted.store.settings[key] for key in credentials} == credentials
