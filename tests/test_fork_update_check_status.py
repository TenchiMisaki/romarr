"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from test_update_check_status import _svc


def test_scheduled_giveaway_refresh_does_not_run_in_test_background(tmp_path, monkeypatch):
    """Keep unrelated giveaway requests out of update test mocks."""
    svc = _svc(tmp_path)
    refreshes = []
    monkeypatch.setattr(svc.free_game_collector, "_refresh", lambda: refreshes.append(True))
    job = next(job for job in svc.scheduler._jobs if job.name == "FreeGameCollector")

    svc.scheduler._run_scheduled(job)
    assert refreshes == []

    svc.scheduler.run_now("FreeGameCollector")
    assert refreshes == [True]
