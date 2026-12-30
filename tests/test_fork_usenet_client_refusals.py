"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import base64
import hashlib

from romarr.downloaders import (
    NZBVortex,
    NzbVortexConfig,
)


def test_nzbvortex_login_uses_protocol_challenge_and_fresh_client_nonce(monkeypatch):
    client = NZBVortex(NzbVortexConfig(base_url="https://vortex:4321", api_key="KEY"))
    generated = iter(["a" * 32, "b" * 32])
    calls = []

    def nonce_value(size):
        assert size == 16
        return next(generated)

    def fetch(path, **kwargs):
        if path == "auth/nonce":
            return {"authNonce": "server-nonce"}
        assert path == "auth/login"
        calls.append(kwargs["params"])
        return {"sessionID": "session"}

    monkeypatch.setattr("romarr.downloaders.secrets.token_hex", nonce_value)
    monkeypatch.setattr(client, "_fetch", fetch)
    assert client._login()
    assert client._login()
    assert client._sid == "session"
    for params, nonce in zip(calls, ("a" * 32, "b" * 32), strict=True):
        expected = base64.b64encode(
            hashlib.sha256(f"server-nonce:{nonce}:KEY".encode()).digest()
        ).decode()
        assert params == {"nonce": "server-nonce", "cnonce": nonce, "hash": expected}
    assert calls[0]["hash"] != calls[1]["hash"]
