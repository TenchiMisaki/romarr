"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from types import SimpleNamespace

import requests
from test_update_controls_http import endpoint as endpoint

from romarr import app as app_module
from romarr import lxc_update


def test_lxc_apply_rejects_a_matching_receipt_at_expiry(endpoint, monkeypatch):
    """Reject an expired matching receipt without launching the LXC updater."""
    target = lxc_update.Target("beta", "v1.22.0-beta.1", "a" * 40)
    clock = SimpleNamespace(now=1000)
    monkeypatch.setattr(app_module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(lxc_update, "supported", lambda _: True)
    monkeypatch.setattr(lxc_update, "reserved", lambda: False)
    monkeypatch.setattr(lxc_update, "find_target_details", lambda _: (target, ""))
    started = []
    monkeypatch.setattr(
        lxc_update, "launch", lambda target, *, attempt_id: started.append((target, attempt_id)),
    )
    base = endpoint + "/api/v1/update/lxc/"
    headers = {"X-Api-Key": "test-update-owner"}

    def post(action, payload):
        """Send an authenticated updater request to the fixture server."""
        return requests.post(base + action, headers=headers, json=payload, timeout=5)

    check = post("check", {"channel": "beta"})
    assert check.status_code == 200
    offer = check.json()
    assert offer["expires_in"] == 300

    clock.now += offer["expires_in"]
    expired = post("apply", {**offer, "confirm": True})
    assert expired.status_code == 409
    assert "Check now again" in expired.json()["error"]
    assert started == []

    check = post("check", {"channel": "beta"})
    assert check.status_code == 200
    fresh = check.json()
    assert fresh["receipt"] != offer["receipt"]
    assert post("apply", {**fresh, "confirm": True}).status_code == 200
    assert started == [(target, fresh["receipt"])]
