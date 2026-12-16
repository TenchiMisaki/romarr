"""The Health report and its fixes.

Each test plants one specific fault in a real service object and asserts the
report names it in plain language with a recommended fix, and that the fix
behaves: safe ones run at once, destructive ones refuse without a confirmation
and a fresh backup.
"""

from __future__ import annotations

import dataclasses
import errno
from contextlib import contextmanager
import json
import os
import threading
import time
import urllib.error
import urllib.request
import zipfile
import io
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from romarr import health, health_fixes
from romarr.app import ROMarr, make_handler
from romarr.store import QueueItem


@pytest.fixture
def service(tmp_path, monkeypatch):
    lib = tmp_path / "roms"
    lib.mkdir()
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                  "LIBRARY_PATH": str(lib)})
    # A fresh test box has no helper tools and may have little disk; pin the
    # environment so each test controls exactly the fault it is about.
    monkeypatch.setattr(health, "_tool_path", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(health, "_free_bytes", lambda path: (500 * health.GIB, 1000 * health.GIB))
    monkeypatch.setattr(health, "_write_probe", lambda path: None)
    monkeypatch.setattr(health, "_read_probe", lambda path: None)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda service, env=None: None)
    monkeypatch.setattr(svc, "download_clients", lambda: [])
    monkeypatch.setattr(svc, "libraries_status", lambda: [])
    monkeypatch.setattr(svc, "ggrequestz", lambda: {"configured": False, "ok": False})
    return svc


def ids(report) -> set[str]:
    return {f["id"] for f in report["findings"]}


def by_id(report, fid) -> dict:
    return next(f for f in report["findings"] if f["id"] == fid)


def fix_ids(finding) -> set[str]:
    return {f["id"] for f in finding["fixes"]}


# --- report shape -----------------------------------------------------------

def test_every_finding_has_the_full_plain_language_shape(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": False,
         "detail": "could not reach qBittorrent (ConnectionError)"}]
    report = health.build_report(service)
    assert report["status"] == "error"
    assert report["counts"]["error"] >= 1
    for f in report["findings"]:
        assert set(f) >= {"id", "category", "severity", "title",
                          "explanation", "fix", "fixes", "detail"}
        assert f["severity"] in health.SEVERITIES
        assert f["explanation"] and f["fix"] and f["title"]


def test_a_clean_install_reports_ok_apart_from_info(service):
    report = health.build_report(service)
    assert report["status"] in ("ok", "warning")
    assert report["counts"]["error"] == 0
    assert "summary" in report and report["checks_run"] == len(health.CHECKS)


def test_findings_are_sorted_most_severe_first(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "A", "configured": True, "ok": False, "detail": ""}]
    report = health.build_report(service)
    assert len(report["findings"]) >= 2
    ranks = [health._RANK[f["severity"]] for f in report["findings"]]
    assert ranks == sorted(ranks)


# --- services and credentials ----------------------------------------------

def test_an_unreachable_client_is_explained_with_a_retest_fix(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": False,
         "detail": "could not reach qBittorrent (ConnectionError)"}]
    finding = by_id(health.build_report(service), "unreachable:client:c1")
    assert finding["category"] == "services" and finding["severity"] == "error"
    assert "qBittorrent" in finding["title"]
    assert fix_ids(finding) == {"retest-client:c1"}
    assert all(f["safe"] for f in finding["fixes"])


def test_rejected_client_credentials_are_a_credentials_finding(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": False,
         "detail": "qBittorrent rejected the username or password (401)"}]
    report = health.build_report(service)
    finding = by_id(report, "credentials:client:c1")
    assert finding["category"] == "credentials"
    assert "refused" in finding["title"]
    assert "unreachable:client:c1" not in ids(report)


def test_an_old_qbittorrent_is_an_incompatible_version(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": True,
         "detail": "qBittorrent v4.0.4, signed in"}]
    finding = by_id(health.build_report(service), "version:client:c1")
    assert finding["category"] == "versions"
    assert "4.1.0" in finding["explanation"]


def test_a_current_qbittorrent_is_fine(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "qBittorrent", "configured": True, "ok": True,
         "detail": "qBittorrent v5.0.2, signed in"}]
    assert "version:client:c1" not in ids(health.build_report(service))


def test_unconfigured_clients_are_not_failures(service):
    service.download_clients = lambda: [
        {"id": "c1", "name": "SABnzbd", "configured": False, "ok": False, "detail": ""}]
    assert not any(f["id"].endswith(":c1") for f in health.build_report(service)["findings"])


def test_unreachable_library_and_rejected_romm_credentials(service):
    service.libraries_status = lambda: [
        {"id": "l1", "name": "RomM", "type": "romm", "url": "http://romm:8080",
         "path": "/mnt/roms", "path_exists": True, "path_hint": "", "is_default": True,
         "ok": False, "readable": True, "detail": ""},
        {"id": "l2", "name": "Retrom", "type": "retrom", "url": "http://retrom",
         "path": "/mnt/retrom", "path_exists": True, "path_hint": "", "is_default": False,
         "ok": True, "readable": False, "detail": "401 Unauthorized: bad token"}]
    report = health.build_report(service)
    assert by_id(report, "unreachable:library:l1")["severity"] == "error"
    cred = by_id(report, "credentials:library:l2")
    assert cred["severity"] == "warning"
    assert "retest-library:l2" in fix_ids(cred)


def test_a_missing_library_folder_uses_the_existing_hint(service):
    service.libraries_status = lambda: [
        {"id": "l1", "name": "RomM", "type": "romm", "url": "u", "path": "/mnt/roms",
         "path_exists": False, "path_hint": "Mount your ROMs at /mnt/roms.",
         "is_default": True, "ok": True, "readable": True, "detail": ""}]
    finding = by_id(health.build_report(service), "path-missing:library:l1")
    assert finding["fix"] == "Mount your ROMs at /mnt/roms."


def test_prowlarr_with_a_rejected_key(service, monkeypatch):
    service.store.settings["_prowlarr_url"] = "http://prowlarr:9696"
    service.prowlarr._config = dataclasses.replace(
        service.prowlarr._config, api_key="k" * 32)
    monkeypatch.setattr(service, "test_indexer",
                        lambda cfg: {"ok": False, "message": "Rejected the API key"})
    finding = by_id(health.build_report(service), "credentials:indexer:prowlarr")
    assert "Prowlarr" in finding["title"]
    assert "retest-indexer:prowlarr" in fix_ids(finding)


def test_prowlarr_address_without_a_key_is_a_config_warning(service):
    service.store.settings["_prowlarr_url"] = "http://prowlarr:9696"
    service.prowlarr._config = dataclasses.replace(
        service.prowlarr._config, api_key="")
    assert "config:prowlarr-key" in ids(health.build_report(service))


def test_no_search_source_is_a_note_not_an_error(service, monkeypatch):
    monkeypatch.setattr("romarr.hub.available", lambda: False)
    finding = by_id(health.build_report(service), "config:no-search-source")
    assert finding["severity"] == "info"


def test_metadata_provider_without_credentials(service):
    service.store.settings["metadata_providers"] = [
        {"id": "m1", "type": "rawg", "enable": True, "api_key": ""},
        {"id": "m2", "type": "nonsense", "enable": True},
        {"id": "m3", "type": "rawg", "enable": False, "api_key": ""}]
    report = health.build_report(service)
    assert "credentials:metadata:m1" in ids(report)
    assert "config:metadata:m2" in ids(report)
    assert not any(i.endswith(":m3") for i in ids(report))
    assert "retest-metadata:m1" in fix_ids(by_id(report, "credentials:metadata:m1"))


def test_a_probe_that_hangs_is_reported_not_waited_for(service):
    release = threading.Event()
    service.download_clients = lambda: release.wait(5) or []
    started = time.monotonic()
    report = health.build_report(service, deadline=0.3)
    release.set()
    assert time.monotonic() - started < 3
    assert "slow:clients" in ids(report)


def test_a_probe_that_raises_becomes_a_finding(service):
    def boom():
        raise RuntimeError("secret-bearing text must not leak")
    service.libraries_status = boom
    finding = by_id(health.build_report(service), "check-failed:libraries")
    assert "secret-bearing" not in json.dumps(finding)


# --- tools -------------------------------------------------------------------

def test_missing_tools_are_named_with_their_consequence(service, monkeypatch):
    monkeypatch.setattr(health, "_tool_path", lambda name: "")
    report = health.build_report(service)
    assert by_id(report, "tool:bsdtar")["severity"] == "warning"
    assert "7z" in by_id(report, "tool:bsdtar")["explanation"]
    assert by_id(report, "tool:chdman")["severity"] == "info"
    assert not {"tool:7z", "tool:rar", "tool:rar-blocked"} & ids(report)


def test_optional_rar_reader_only_reported_for_blocked_import(service, monkeypatch):
    from romarr import library
    monkeypatch.setattr(library, "rar_tool", lambda: None)
    monkeypatch.setattr(health, "_tool_path", lambda name: "/usr/bin/bsdtar" if name == "bsdtar" else "")
    assert "tool:rar-blocked" not in ids(health.build_report(service))
    row = QueueItem(game="Game", platform="snes", release="Game.part1.rar",
                    seeders=0, state="import-failed", detail="Unrelated permission failure")
    service.queue = [row]
    assert "tool:rar-blocked" not in ids(health.build_report(service))
    with pytest.raises(library.MissingArchiveTool) as exc:
        library._rar_source(Path("Game.part1.rar"), [Path("Game.part1.rar"), Path("Game.part2.rar")])
    row.detail = f"could not preview import: {exc.value}"
    finding = by_id(health.build_report(service), "tool:rar-blocked")
    assert finding["severity"] == "warning"
    assert "retry" in finding["fix"] and "7-Zip" in finding["fix"]
    assert "split RAR" in finding["detail"]
    row.state = "imported"
    assert "tool:rar-blocked" not in ids(health.build_report(service))
    row.state = "import-failed"
    monkeypatch.setattr(library, "rar_tool", lambda: object())
    assert "tool:rar-blocked" not in ids(health.build_report(service))
    monkeypatch.setattr(library, "rar_tool", lambda: None)
    row.release_fault = True
    assert "tool:rar-blocked" not in ids(health.build_report(service))
    row.release_fault = False
    monkeypatch.setattr(library, "bsdtar_path", lambda: None)
    with pytest.raises(library.MissingArchiveTool) as exc:
        library._rar_source(Path("Game.rar"), [Path("Game.rar")])
    row.detail = f"could not preview import: {exc.value}"
    assert "tool:rar-blocked" not in ids(health.build_report(service))  # bsdtar available now
    monkeypatch.setattr(health, "_tool_path", lambda name: "")
    assert by_id(health.build_report(service), "tool:rar-blocked")["severity"] == "warning"
    # The mixed archive preview needs an optional reader even with bsdtar.
    monkeypatch.setattr(health, "_tool_path", lambda name: "/usr/bin/bsdtar" if name == "bsdtar" else "")
    with pytest.raises(library.UnsupportedNestedArchive) as exc:
        library._open_flat_archive(Path("nested.rar"))
    row.detail = f"could not preview import: {exc.value}"
    assert "restart ROMarr" in by_id(health.build_report(service), "tool:rar-blocked")["fix"]
    service.queue = []
    assert "tool:rar-blocked" not in ids(health.build_report(service))


# --- jobs and queue ----------------------------------------------------------

def test_a_failed_job_offers_to_run_it_again(service):
    job = service.scheduler._jobs[0]
    job.last_error = "RuntimeError: indexer exploded"
    finding = by_id(health.build_report(service), f"job-failed:{job.name}")
    assert f"retry-task:{job.name}" in fix_ids(finding)
    assert "indexer exploded" in finding["detail"]


def test_a_job_that_stopped_running_is_stalled(service, monkeypatch):
    job = service.scheduler._jobs[0]
    job.last_error = ""
    monkeypatch.setattr(service.scheduler, "status", lambda: [{
        "name": job.name, "label": job.label, "interval_seconds": 900, "enabled": True,
        "last_run": (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(),
        "last_result": "ok", "last_error": ""}])
    assert f"job-stalled:{job.name}" in ids(health.build_report(service))


def test_a_dead_scheduler_thread_is_an_error(service):
    class Dead:
        def is_alive(self):
            return False
    service.scheduler._thread = Dead()
    finding = by_id(health.build_report(service), "jobs:scheduler-dead")
    assert finding["severity"] == "error"


def test_stalled_downloads_are_found_and_the_sweep_is_offered(service):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    service.queue = [
        QueueItem(game="Sonic", platform="genesis", release="Sonic.zip", seeders=0,
                  state="grabbed", at=old),
        QueueItem(game="Fresh", platform="snes", release="Fresh.zip", seeders=3,
                  state="grabbed")]
    finding = by_id(health.build_report(service), "queue:stalled")
    assert "1 download" in finding["title"]
    assert "retry-task:FailedDownloads" in fix_ids(finding)


def test_a_stall_timeout_of_zero_never_reports_stalls(service):
    service.store.settings["stalled_timeout_minutes"] = 0
    old = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    service.queue = [QueueItem(game="G", platform="snes", release="G.zip", seeders=0,
                               state="grabbed", at=old)]
    assert "queue:stalled" not in ids(health.build_report(service))


# --- disk, permissions, configuration ---------------------------------------

def test_low_disk_space_warns_then_errors(service, monkeypatch):
    monkeypatch.setattr(health, "_free_bytes", lambda p: (5 * health.GIB, 100 * health.GIB))
    report = health.build_report(service)
    assert any(f["category"] == "disk" and f["severity"] == "warning"
               for f in report["findings"])
    monkeypatch.setattr(health, "_free_bytes", lambda p: (1 * health.GIB, 100 * health.GIB))
    assert any(f["category"] == "disk" and f["severity"] == "error"
               for f in health.build_report(service)["findings"])


def test_an_unwritable_folder_is_a_permission_error(service, monkeypatch):
    monkeypatch.setattr(health, "_write_probe", lambda p: PermissionError(errno.EACCES, "Permission denied"))
    report = health.build_report(service)
    finding = next(f for f in report["findings"] if f["category"] == "permissions")
    assert finding["severity"] == "error"
    assert "test file" in finding["explanation"]


def test_real_probe_does_not_depend_on_access_flags(tmp_path, monkeypatch):
    """A filesystem that denies ACCESS can still let this process write."""
    monkeypatch.setattr(health.os, "access", lambda *args, **kwargs: False)
    original = tmp_path / "original.txt"
    original.write_text("unchanged")
    assert health._write_probe(tmp_path) is None
    assert list(tmp_path.iterdir()) == [original]
    assert original.read_text() == "unchanged"


def test_real_probe_cleans_up_after_write_error(tmp_path, monkeypatch):
    """A failed write leaves no new entry and preserves the actual errno."""
    original = health.NamedTemporaryFile

    @contextmanager
    def failing_file(**kwargs):
        with original(**kwargs):
            class Failing:
                def write(self, _data):
                    raise OSError(errno.ENOSPC, "No space left")
            yield Failing()

    monkeypatch.setattr(health, "NamedTemporaryFile", failing_file)
    assert health._write_probe(tmp_path).errno == errno.ENOSPC
    assert not list(tmp_path.iterdir())


def test_directory_read_denied_is_not_reported_as_write_denied(service, monkeypatch, tmp_path):
    """An account can be allowed to write and still be unable to list files."""
    monkeypatch.setattr(health, "_watched_paths", lambda _, **kwargs: {"library 1": tmp_path})
    monkeypatch.setattr(health, "_read_probe", lambda _: PermissionError(errno.EACCES, "Permission denied"))
    monkeypatch.setattr(health, "_write_probe", lambda _: None)
    report = health.build_report(service)
    assert "permission:read:library-1" in ids(report)
    assert "permission:library-1" not in ids(report)


def test_duplicate_paths_are_probed_once_and_storage_errors_are_precise(service, monkeypatch, tmp_path):
    """Multiple clients can share a path, and space errors are not permission errors."""
    monkeypatch.setattr(health, "_watched_paths", lambda _, **kwargs: {"download folder 1": tmp_path,
                                                         "download folder 2": tmp_path})
    attempts = []

    def full(path):
        attempts.append(path)
        return OSError(errno.ENOSPC, "No space left")

    monkeypatch.setattr(health, "_write_probe", full)
    report = health.build_report(service)
    assert attempts == [tmp_path]
    assert {"storage:write-check:download-folder-1", "storage:write-check:download-folder-2"} <= ids(report)
    assert not any(f["category"] == "permissions" for f in report["findings"])


def test_slow_storage_does_not_block_the_health_report(service, monkeypatch):
    """An unresponsive share consumes one slot across report requests."""
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow(path):
        calls.append(path)
        started.set()
        release.wait(5)
        return None

    monkeypatch.setattr(health, "_write_probe", slow)
    monkeypatch.setattr(health, "_free_bytes", lambda _: (health.GIB, 100 * health.GIB))
    try:
        for expected in ("slow:storage", "pending-check:storage"):
            report = health.build_report(service, deadline=.1)
            assert expected in ids(report)
            assert any(f["id"].startswith("disk:") and f["severity"] == "error"
                       for f in report["findings"])
        assert started.is_set()
        assert len(calls) == 1
    finally:
        release.set()
        service._health_inflight["storage"].join(5)


def test_invalid_configuration_is_reported(service):
    service.store.settings["download_clients"] = [
        {"id": "c1", "type": "qbittorrent", "enable": True, "url": "localhost:8080"},
        {"id": "c1", "type": "qbittorrent", "enable": True, "url": "http://ok:8080"}]
    service.store.settings["stalled_timeout_minutes"] = -5
    report = health.build_report(service)
    assert "config:url:download_clients:c1" in ids(report)
    assert by_id(report, "config:url:download_clients:c1")["affected"] == "Download Client 1: qbittorrent"
    assert "config:duplicate:download_clients:c1" in ids(report)
    assert "config:stall-timeout" in ids(report)


def test_a_check_that_crashes_does_not_hide_the_others(service, monkeypatch):
    def broken(service, probes):
        raise ValueError("kaboom")
    monkeypatch.setattr(health, "CHECKS", (("jobs", broken),) + tuple(
        c for c in health.CHECKS if c[0] == "tools"))
    monkeypatch.setattr(health, "_tool_path", lambda name: "")
    report = health.build_report(service)
    assert "check-failed:jobs" in ids(report)
    assert "tool:bsdtar" in ids(report)


# --- the update path and its lock -------------------------------------------

def make_lock(tmp_path, *, files=(), age=0):
    lock = tmp_path / "romarr-selfupdate.lock"
    lock.mkdir()
    for name in files:
        (lock / name).write_text("x" if name != "run_id" else "abc123def456abc123")
    stamp = time.time() - age
    os.utime(lock, (stamp, stamp))
    return lock


def test_lock_states(tmp_path):
    inspect = health_fixes.inspect_update_lock
    assert inspect(None)["state"] == "absent"
    assert inspect(tmp_path / "nope")["state"] == "absent"
    (tmp_path / "a").mkdir()
    assert inspect(make_lock(tmp_path / "a", age=5))["state"] == "reserving"
    (tmp_path / "b").mkdir()
    assert inspect(make_lock(tmp_path / "b", age=3600))["state"] == "stale"
    (tmp_path / "c").mkdir()
    claimed = make_lock(tmp_path / "c", files=("run_id", "run.sh"), age=3600)
    assert inspect(claimed, active=lambda run_id: True)["state"] == "running"
    assert inspect(claimed, active=lambda run_id: False)["state"] == "recovery"
    assert inspect(claimed, active=lambda run_id: None)["state"] == "unknown"


def test_a_stale_lock_is_found_and_cleared_by_a_safe_fix(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, age=3600)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr("romarr.selfupdate.detect", lambda *a, **k: type(
        "E", (), {"kind": "git", "repo": str(tmp_path), "detail": ""})())
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    report = health.build_report(service)
    finding = by_id(report, "update:stale-lock")
    assert fix_ids(finding) == {"clear-update-lock"}
    assert finding["fixes"][0]["safe"] is True
    assert health.apply_fix(service, "clear-update-lock")["ok"] is True
    assert not lock.exists()


def test_a_lock_that_is_not_provably_stale_is_never_cleared(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    result = health.apply_fix(service, "clear-update-lock")
    assert result["ok"] is False and lock.exists()


def test_releasing_a_failed_updates_lock_needs_confirmation_and_a_backup(
        service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "unit_active", lambda run_id: False)
    monkeypatch.setattr(health_fixes, "inspect_update_lock",
                        lambda l, **k: {"state": "recovery"})
    # 1. No confirmation: refused, and says so.
    refused = health.apply_fix(service, "release-update-lock")
    assert refused["ok"] is False and refused["needs_confirmation"] is True
    # 2. Confirmed but no backup exists: refused.
    refused = health.apply_fix(service, "release-update-lock", confirm=True)
    assert refused["ok"] is False and refused["needs_backup"] is True
    assert lock.exists()
    # 3. Back up, then confirm: released.
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"] is True
    done = health.apply_fix(service, "release-update-lock", confirm=True)
    assert done["ok"] is True
    assert not lock.exists()


def test_an_old_backup_does_not_count(service, tmp_path, monkeypatch):
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    backup = health_fixes.latest_backup(service)
    stamp = time.time() - 3 * 86400
    os.utime(backup, (stamp, stamp))
    lock = make_lock(tmp_path, files=("run_id",), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "unit_active", lambda run_id: False)
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["needs_backup"] is True and lock.exists()


def test_future_dated_backup_cannot_authorize_repair_or_hide_new_backup(service, tmp_path, monkeypatch):
    Path(service.store.path).write_text("{}")
    created = health_fixes.create_backup(service)
    old = health_fixes.backup_dir(service) / created["backup"]
    stamp = time.time() + 86400
    os.utime(old, (stamp, stamp))
    lock = make_lock(tmp_path, files=("run_id",), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "unit_active", lambda run_id: False)
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["needs_backup"] and lock.exists()
    new = health_fixes.create_backup(service)
    assert new["ok"] and health_fixes.latest_backup(service).name == new["backup"]
    assert health._backup_state(service)["saved_at"] == new["backup_saved_at"]


def test_backup_is_private_and_pruned(service):
    Path(service.store.path).write_text('{"secret": "kept-locally"}')
    for n in range(health_fixes.BACKUPS_KEPT + 3):
        time.sleep(0.01)
        saved = health_fixes.create_backup(service)
        assert saved["ok"]
        stamp = time.time() + n
        os.utime(health_fixes.backup_dir(service) / saved["backup"], (stamp, stamp))
    files = list(health_fixes.backup_dir(service).glob("romarr-*.json.bak"))
    assert len(files) <= health_fixes.BACKUPS_KEPT
    if os.name == "posix":
        assert (files[0].stat().st_mode & 0o777) == 0o600


def test_the_failed_update_log_is_surfaced(service, monkeypatch, tmp_path):
    env = type("E", (), {"kind": "git", "repo": str(tmp_path), "detail": ""})()
    monkeypatch.setattr("romarr.selfupdate.detect", lambda *a, **k: env)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("romarr.update_safety.read_log",
                        lambda e, n=40: "STATUS: CODE ROLLED BACK; RECOVERY REQUIRED")
    assert "update:last-failed" in ids(health.build_report(service))


def test_an_install_that_cannot_update_itself_says_so(service, monkeypatch):
    env = type("E", (), {"kind": "none", "repo": "", "detail": "no git checkout"})()
    monkeypatch.setattr("romarr.selfupdate.detect", lambda *a, **k: env)
    assert by_id(health.build_report(service), "update:unknown-install")["severity"] == "info"


# --- the other safe fixes ----------------------------------------------------

def test_unknown_fixes_are_refused(service):
    assert health.apply_fix(service, "format-disk")["ok"] is False
    assert health.apply_fix(service, "")["ok"] is False


def test_retest_client_runs_the_real_test(service, monkeypatch):
    service.store.settings["download_clients"] = [
        {"id": "c1", "type": "qbittorrent", "enable": True, "url": "http://x:1",
         "password": "pw-never-echoed"}]
    seen = {}
    monkeypatch.setattr(service, "test_client",
                        lambda cfg: seen.update(cfg=cfg) or {"ok": True, "message": "Connected"})
    result = health.apply_fix(service, "retest-client:c1")
    assert result == {"ok": True, "message": "Connected"}
    assert seen["cfg"]["id"] == "c1"
    assert health.apply_fix(service, "retest-client:gone")["ok"] is False


def test_retest_messages_are_scrubbed(service, monkeypatch):
    service.store.settings["download_clients"] = [{"id": "c1", "type": "qbittorrent"}]
    monkeypatch.setattr(service, "test_client", lambda cfg: {
        "ok": False, "message": "failed http://u:hunter2pass@host/x?apikey=ABCDEF123456"})
    message = health.apply_fix(service, "retest-client:c1")["message"]
    assert "hunter2pass" not in message and "ABCDEF123456" not in message


def test_retest_indexer_and_library(service, monkeypatch):
    service.store.settings["indexers"] = [
        {"id": "i1", "type": "torznab", "url": "http://x", "api_key": "k"}]
    monkeypatch.setattr(service, "test_indexer", lambda cfg: {"ok": True, "message": "Connected"})
    assert health.apply_fix(service, "retest-indexer:i1")["ok"] is True
    assert health.apply_fix(service, "retest-indexer:nope")["ok"] is False
    monkeypatch.setattr(service, "test_library", lambda cfg: {"ok": True, "message": "ok"})
    service.game_libraries = [({"id": "l1", "is_default": True}, object())]
    assert health.apply_fix(service, "retest-library:l1")["ok"] is True
    assert health.apply_fix(service, "retest-library:default")["ok"] is True
    assert health.apply_fix(service, "retest-library:zzz")["ok"] is False


def test_retry_task_reports_the_task_outcome(service):
    job = service.scheduler._jobs[0]
    job.run = lambda: "did the thing"
    assert health.apply_fix(service, f"retry-task:{job.name}") == {
        "ok": True, "message": "did the thing"}
    job.run = lambda: (_ for _ in ()).throw(RuntimeError("still broken"))
    again = health.apply_fix(service, f"retry-task:{job.name}")
    assert again["ok"] is False and "still broken" in again["message"]
    assert health.apply_fix(service, "retry-task:NoSuchTask")["ok"] is False


# --- over HTTP ---------------------------------------------------------------

@pytest.fixture
def served(service):
    service.auth.api_key = "test-key-health-0123456789"
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield service, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()
    _wait_health_logs()


def _wait_health_logs():
    """Synchronize asynchronous diagnostic delivery without arbitrary sleeps."""
    from romarr import health_logging
    done = threading.Event()
    if not health_logging._enqueue(done.set):
        health_logging._LOG_QUEUE.put(done.set, timeout=5)
    assert done.wait(5), "Health diagnostic delivery did not drain"


def _call(url, *, method="GET", body=None, key=None):
    request = urllib.request.Request(url, method=method)
    if body is not None:
        request.add_header("Content-Type", "application/json")
        request.data = json.dumps(body).encode()
    if key:
        request.add_header("X-Api-Key", key)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


KEY = "test-key-health-0123456789"


def test_http_report_needs_a_credential_and_answers_json(served):
    _service, url = served
    assert _call(url + "/api/v1/health/report")[0] in (401, 302)
    status, body, _ = _call(url + "/api/v1/health/report", key=KEY)
    report = json.loads(body)
    assert status == 200 and report["status"] in ("ok", "warning", "error")


def test_http_fix_endpoint_statuses(served):
    _service, url = served
    assert _call(url + "/api/v1/health/fix", method="POST", body={}, key=KEY)[0] == 400
    status, body, _ = _call(url + "/api/v1/health/fix", method="POST",
                            body={"id": "release-update-lock"}, key=KEY)
    assert status == 409 and json.loads(body)["needs_confirmation"] is True
    status, _b, _h = _call(url + "/api/v1/health/fix", method="POST",
                           body={"id": "create-backup"}, key=KEY)
    assert status in (200, 409)


def test_http_support_bundle_is_a_zip_download(served):
    _service, url = served
    assert _call(url + "/api/v1/health/support-bundle")[0] in (401, 302)
    status, body, headers = _call(url + "/api/v1/health/support-bundle", key=KEY)
    assert status == 200 and headers["Content-Type"] == "application/zip"
    assert "attachment" in headers["Content-Disposition"]
    assert "romarr-support-" in headers["Content-Disposition"]
    names = zipfile.ZipFile(io.BytesIO(body)).namelist()
    assert "report.json" in names and "README.txt" in names
    assert KEY.encode() not in body


# --- plugins and the metadata re-test ----------------------------------------

def test_plugin_problems_are_reported(service, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(hub, "sandbox_state", lambda: (False, "pyseccomp is not installed"))
    monkeypatch.setattr(hub, "plugins", lambda: {
        "error": "catalogue offline",
        "items": [{"slug": "good", "installed": True},
                  {"slug": "bad", "installed": True, "error": "manifest invalid"},
                  {"slug": "away", "installed": False, "error": "ignored"}]})
    report = health.build_report(service)
    assert {"plugins:unconfined", "plugins:catalogue", "plugin:bad"} <= ids(report)
    assert "plugin:good" not in ids(report) and "plugin:away" not in ids(report)
    assert "manifest invalid" in by_id(report, "plugin:bad")["detail"]


def test_an_unreadable_plugin_list_is_a_finding(service, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(hub, "sandbox_state", lambda: (True, ""))

    def boom():
        raise OSError("disk")
    monkeypatch.setattr(hub, "plugins", boom)
    assert "plugins:unreadable" in ids(health.build_report(service))


def test_without_the_hub_there_are_no_plugin_findings(service, monkeypatch):
    from romarr import hub
    monkeypatch.setattr(hub, "available", lambda: False)
    assert not any(f["category"] == "plugins" for f in health.build_report(service)["findings"])


def test_retest_metadata_reports_found_empty_and_error(service, monkeypatch):
    from romarr import metadata
    service.store.settings["metadata_providers"] = [
        {"id": "m1", "type": "rawg", "enable": True, "api_key": "k"}]
    spec = metadata.PROVIDERS["rawg"]
    found = type("Info", (), {"found": True})()
    empty = type("Info", (), {"found": False})()
    monkeypatch.setitem(spec, "lookup", lambda cfg, term: found)
    assert health.apply_fix(service, "retest-metadata:m1")["ok"] is True
    monkeypatch.setitem(spec, "lookup", lambda cfg, term: empty)
    assert "found nothing" in health.apply_fix(service, "retest-metadata:m1")["message"]

    def boom(cfg, term):
        raise RuntimeError("down")
    monkeypatch.setitem(spec, "lookup", boom)
    assert "RuntimeError" in health.apply_fix(service, "retest-metadata:m1")["message"]
    assert health.apply_fix(service, "retest-metadata:zzz")["ok"] is False


def test_a_fix_that_raises_is_an_answer_not_a_crash(service, monkeypatch):
    monkeypatch.setitem(health_fixes.HANDLERS, "retry-task",
                        lambda s, a: (_ for _ in ()).throw(ValueError("nope")))
    result = health.apply_fix(service, "retry-task:x")
    assert result["ok"] is False and "ValueError" in result["message"]
    assert result["unknown_outcome"] is True


def test_backup_with_no_settings_file_is_refused(service):
    path = Path(service.store.path)
    if path.exists():
        path.unlink()
    assert health.apply_fix(service, "create-backup")["ok"] is False


# --- review fixes ------------------------------------------------------------

def test_every_displayed_field_is_scrubbed_of_url_credentials(service):
    service.libraries_status = lambda: [
        {"id": "l1", "name": "RomM", "type": "romm",
         "url": "http://admin:s3cretpw@library:8080", "path": "/mnt/roms",
         "path_exists": True, "path_hint": "", "is_default": True,
         "ok": False, "readable": True, "detail": ""}]
    blob = json.dumps(health.build_report(service))
    assert "s3cretpw" not in blob


def test_a_failed_gg_requestz_probe_is_reported(service):
    def boom():
        raise RuntimeError("down")
    service.ggrequestz = boom
    assert "check-failed:ggrequestz" in ids(health.build_report(service))


def test_a_hung_probe_is_not_restarted_by_the_next_report(service):
    release = threading.Event()
    calls = []

    def hang():
        calls.append(1)
        release.wait(5)
        return []
    service.download_clients = hang
    health.build_report(service, deadline=0.2)
    second = health.build_report(service, deadline=0.2)
    release.set()
    assert len(calls) == 1
    assert "pending-check:clients" in ids(second)


def test_a_download_the_client_says_is_alive_is_not_stalled(service, monkeypatch):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    row = QueueItem(game="Big", platform="psx", release="Big.zip", seeders=3,
                    state="grabbed", at=old)
    service.queue = [row]
    monkeypatch.setattr(service, "_download_liveness", lambda r: True)
    assert "queue:stalled" not in ids(health.build_report(service))


def test_time_spent_waiting_in_the_client_queue_does_not_count(service):
    service.store.settings["stalled_timeout_minutes"] = 60
    now = datetime.now(timezone.utc)
    row = QueueItem(game="Queued", platform="psx", release="Queued.zip", seeders=3,
                    state="grabbed", at=(now - timedelta(hours=5)).isoformat())
    row.waited_at = (now - timedelta(minutes=5)).isoformat(timespec="seconds")
    service.queue = [row]
    assert "queue:stalled" not in ids(health.build_report(service))


def test_the_stall_probe_leaves_the_row_as_it_found_it(service, monkeypatch):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    row = QueueItem(game="G", platform="psx", release="G.zip", seeders=1,
                    state="grabbed", at=old)
    service.queue = [row]

    def noting(r):
        assert r is not row, "the probe must work on a detached copy"
        r.waited_at = "2020-01-01T00:00:00+00:00"
        return False
    monkeypatch.setattr(service, "_download_liveness", noting)
    health.build_report(service)
    assert getattr(row, "waited_at", "") == ""


def test_an_unanswered_service_manager_never_makes_a_lock_releasable(
        service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "unit_active", lambda run_id: None)
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False and lock.exists()


def test_a_lock_that_changes_during_release_is_put_back(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    answers = iter([{"state": "recovery"}, {"state": "running"}])
    monkeypatch.setattr(health_fixes, "inspect_update_lock", lambda l, **k: next(answers))
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False and result["state"] == "running"
    assert lock.exists(), "a live worker's lock must be restored"
    assert not list(tmp_path.glob("*.releasing-*"))


def test_a_new_lock_taken_during_release_is_never_deleted(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    state = {"calls": 0}

    def inspect(path, **kwargs):
        state["calls"] += 1
        if state["calls"] == 2:
            lock.mkdir()          # a new update reserved the freed name
            (lock / "run_id").write_text("new-worker")
            return {"state": "running"}
        return {"state": "recovery"}
    monkeypatch.setattr(health_fixes, "inspect_update_lock", inspect)
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False and result["unknown_outcome"] is True
    assert (lock / "run_id").read_text() == "new-worker"


def test_failed_lock_cleanup_after_claim_has_unknown_outcome(service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    monkeypatch.setattr(health_fixes, "inspect_update_lock", lambda l, **k: {"state": "recovery"})
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    def fail_cleanup(path):
        raise OSError("fixture cleanup failure")
    monkeypatch.setattr(health_fixes.shutil, "rmtree", fail_cleanup)
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False and result["unknown_outcome"] is True
    assert not lock.exists() and len(list(tmp_path.glob("*.releasing-*"))) == 1


def test_a_backup_of_an_old_settings_file_counts_as_fresh(service):
    source = Path(service.store.path)
    source.write_text("{}")
    stamp = time.time() - 5 * 86400
    os.utime(source, (stamp, stamp))
    assert health.apply_fix(service, "create-backup")["ok"]
    assert health_fixes.backup_age_seconds(service) < 60


def test_retrying_the_update_check_never_installs(service, monkeypatch):
    seen = {}
    monkeypatch.setattr(service, "check_update",
                        lambda manual=False: seen.update(manual=manual) or {"message": "up to date"})
    result = health.apply_fix(service, "retry-task:UpdateCheck")
    assert result == {"ok": True, "message": "up to date"}
    assert seen["manual"] is True


def test_http_fix_rejects_a_non_object_body(served):
    _service, url = served
    for payload in ([], None, "x", 5):
        status, _b, _h = _call(url + "/api/v1/health/fix", method="POST",
                               body=payload, key=KEY)
        assert status == 400, payload


def test_an_unreachable_client_is_not_evidence_of_a_stall(service, monkeypatch):
    service.store.settings["stalled_timeout_minutes"] = 60
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    service.queue = [QueueItem(game="G", platform="psx", release="G.zip", seeders=1,
                               state="grabbed", at=old)]

    class Down:
        configured = True
        protocol = "torrent"

        def completed(self, **kw):
            raise ConnectionError("down")

        def torrents(self):
            raise ConnectionError("down")
    service.clients = [Down()]
    assert service._download_liveness(service.queue[0]) is None
    assert service._is_download_active_or_complete(service.queue[0]) is False
    assert "queue:stalled" not in ids(health.build_report(service))


def test_retrying_decompress_is_only_a_dry_run(service, monkeypatch):
    seen = {}
    monkeypatch.setattr(service, "decompress_batch",
                        lambda directory="", delete_originals=False, dry_run=False:
                        seen.update(dry=dry_run, delete=delete_originals) or {"message": "preview"})
    assert health.apply_fix(service, "retry-task:Decompress")["ok"] is True
    assert seen == {"dry": True, "delete": False}


def test_a_busy_task_refusal_is_a_failure_not_a_success(service, monkeypatch):
    monkeypatch.setattr(service, "check_update",
                        lambda manual=False: {"ok": False, "busy": True,
                                              "message": "an update check is already running"})
    result = health.apply_fix(service, "retry-task:UpdateCheck")
    assert result["ok"] is False and "already running" in result["message"]


def test_a_lock_swapped_for_a_new_claim_before_the_rename_is_not_deleted(
        service, tmp_path, monkeypatch):
    lock = make_lock(tmp_path, files=("run_id", "run.sh"), age=7200)
    monkeypatch.setattr(health_fixes, "update_lock_dir", lambda s, env=None: lock)
    real = health_fixes.inspect_update_lock

    def swap_after_inspection(path, **kwargs):
        verdict = real(path, **kwargs) if path == lock else {"state": "recovery"}
        if path == lock and not swap_after_inspection.done:
            swap_after_inspection.done = True
            verdict = {"state": "recovery"}
            import shutil
            shutil.rmtree(lock)            # the old lock goes away...
            lock.mkdir()                   # ...and a new update claims the name
            (lock / "run_id").write_text("brand-new-worker")
        return verdict
    swap_after_inspection.done = False
    monkeypatch.setattr(health_fixes, "inspect_update_lock", swap_after_inspection)
    Path(service.store.path).write_text("{}")
    assert health.apply_fix(service, "create-backup")["ok"]
    result = health.apply_fix(service, "release-update-lock", confirm=True)
    assert result["ok"] is False
    assert (lock / "run_id").read_text() == "brand-new-worker"

def test_health_refuses_arbitrary_install_commands(service, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "run_command", lambda name: calls.append(name) or {"ok": True})
    for command in ("ApplyUpdate", "PluginUpdate", "NoSuchTask"):
        assert health.apply_fix(service, "retry-task:" + command)["ok"] is False
    assert calls == []


def test_health_clamav_and_plugins_share_deadline(service, monkeypatch):
    release = threading.Event()
    def slow():
        release.wait(5)
        return {"configured": False}

    monkeypatch.setattr(service, "clamav_status", slow)
    try:
        start = time.monotonic()
        report = health.build_report(service, deadline=0.15)
        assert "slow:clamav" in ids(report)
        assert time.monotonic() - start < 2
    finally:
        release.set()
        service._health_inflight["clamav"].join(5)


def test_fallback_library_not_explicitly_default_is_critical(service):
    service.libraries_status = lambda: [{"id": "fallback", "name": "Folder",
                                         "ok": False, "is_default": False, "catches_rest": True}]
    result = health.build_report(service)
    assert by_id(result, "unreachable:library:fallback")["severity"] == "error"


def test_backup_creates_distinct_atomic_snapshots(service):
    Path(service.store.path).write_text('{"example": 1}')
    first = health_fixes.create_backup(service)
    second = health_fixes.create_backup(service)
    assert first["ok"] and second["ok"] and first["backup"] != second["backup"]
    for result in (first, second):
        assert (health_fixes.backup_dir(service) / result["backup"]).read_text() == '{"example": 1}'
    assert not list(health_fixes.backup_dir(service).glob(".backup-*"))

def test_enabled_optional_scanners_and_dat_configuration(service, monkeypatch):
    from romarr import scanners

    service.store.settings.update(scanner_defender_enabled=True, scanner_mwm_enabled=True,
                                  scanner_vt_enabled=True, dat_path="/missing-dat-fixture")
    monkeypatch.setattr(scanners, "defender_path", lambda: "")
    monkeypatch.setattr(service, "dats_status", lambda: {"loading": False, "loaded": 0})
    result = health.build_report(service)
    assert {"scanner:defender", "scanner:mwm", "scanner:virustotal", "dats:empty"} <= ids(result)
    monkeypatch.setattr(service, "dats_status", lambda: {"loading": True, "loaded": 0})
    assert "dats:loading" in ids(health.build_report(service))


def test_configured_playback_host_failure_is_not_a_missing_optional_host(service, monkeypatch):
    monkeypatch.setattr(service, "retroarch_nci", object())
    monkeypatch.setattr(service, "retroarch_nci_status", lambda: {"configured": True, "ok": False})
    result = health.build_report(service)
    assert "unreachable:retroarch" in ids(result)
    assert "unreachable:moonlight" not in ids(result)

def test_mwm_configuration_check_does_not_contact_service(monkeypatch):
    from romarr import scanners
    monkeypatch.setattr(
        scanners.requests, "post",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("configuration validation contacted MWM")),
    )
    assert scanners.mwm_configuration_problem({"scanner_mwm_url": "https://example.invalid"}, {})
    assert scanners.mwm_configuration_problem({"scanner_mwm_url": "http://remote.invalid"},
                                              {"ROMARR_MWM_TOKEN": "dummy"})
    assert not scanners.mwm_configuration_problem({"scanner_mwm_url": "https://example.invalid"},
                                                  {"ROMARR_MWM_TOKEN": "dummy"})


def test_health_operation_diagnostics_logs_and_bundle(served, monkeypatch, caplog):
    import logging
    from romarr import app
    service, url = served
    caplog.set_level(logging.INFO)
    root = str(service.library)
    report = {"status": "error", "checks_run": 14, "counts": {"error": 1, "warning": 0},
              "findings": [{"severity": "error", "title": "Download Client Connection Failed",
                            "detail": "HTTP 503: Service unavailable; password=" + KEY}]}
    monkeypatch.setattr(health, "build_report", lambda _svc: report)
    monkeypatch.setattr(health, "apply_fix", lambda *_a, **_k: {
        "ok": False, "message": "Permission denied at " + root + "; token=" + KEY})
    monkeypatch.setattr(app, "scan_configured_libraries", lambda *_a, **_k: {
        "ok": True, "partial": True, "files_checked": 42, "files_skipped": 1,
        "coverage_errors": [{"path": root + "/private", "reason": "PermissionError"}],
        "summary": {"broken_cues": 1, "empty_files": 2, "duplicate_groups": 3}})
    monkeypatch.setattr(app, "scan_cached_library", lambda _svc: {
        "ok": False, "cache_state": "unavailable", "error": "Library catalogue unavailable"})
    logurl = url + "/api/v1/log/tail?limit=1000"
    since = service.logring.tail()["latest"]
    for _ in range(2):
        assert _call(url + "/api/v1/health/report", key=KEY)[0] == 200
        assert _call(url + "/api/v1/health/fix", method="POST",
                     body={"id": "retest-client:private-client"}, key=KEY)[0] == 409
    assert _call(url + "/api/v1/health/fix", method="POST",
                 body={"id": "create-backup"}, key=KEY)[0] == 409
    monkeypatch.setattr(health, "apply_fix", lambda *_a, **_k: {"ok": True, "message": "Backup saved"})
    assert _call(url + "/api/v1/health/fix", method="POST",
                 body={"id": "create-backup"}, key=KEY)[0] == 200
    assert _call(url + "/api/v1/doctor/scan?token=private-query-secret", key=KEY)[0] == 200
    assert _call(url + "/api/v1/doctor/scan;v=1?token=private-query-secret", key=KEY)[0] == 200
    assert _call(url + "/api/v1/upgrades/revisions", key=KEY)[0] == 200
    report = {"status": "ok", "checks_run": 14, "counts": {}, "findings": []}
    assert _call(url + "/api/v1/health/report", key=KEY)[0] == 200
    _wait_health_logs()
    # The bundle really collects sections and recent logs, including collection failures.
    def fail_status():
        raise RuntimeError(KEY)
    monkeypatch.setattr(service, "status", fail_status)
    status, data, _headers = _call(url + "/api/v1/health/support-bundle", key=KEY)
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        bundle_log = z.read("logs.txt").decode()
        assert json.loads(z.read("status.json"))["error"] == "RuntimeError: could not be collected"
    _wait_health_logs()
    rows = json.loads(_call(logurl, key=KEY)[1])["items"]
    records = [r for r in rows if r["seq"] > since and r["name"] in
               ("romarr.health_logging", "romarr.support_bundle")]
    messages = [r["message"] for r in records]
    assert sum("Health Check found errors" in m for m in messages) == 1
    assert sum("Download Client Retest failed" in m and "HTTP 409" in m for m in messages) == 2
    for fragment in ("Settings Backup failed", "Settings Backup completed", "Request rejected",
                     "Library Scan incomplete", "Revision Scan failed", "Library data unavailable",
                     "Health Check completed", "Support Bundle incomplete",
                     "Support Bundle prepared", "duration_ms="):
        assert any(fragment in m for m in messages), fragment
    for fragment in ("Download Client Retest failed", "Library Scan incomplete",
                     "Revision Scan failed", "Support Bundle incomplete"):
        assert fragment in bundle_log, fragment
    for sensitive in (KEY, "private-client", "private-query-secret", root):
        assert not any(sensitive in m for m in messages), sensitive
        assert sensitive not in bundle_log, sensitive
    assert not any("private-query-secret" in r["message"] for r in rows)
    assert any(r["level"] == "WARNING" and "HTTP 409" in r["message"] for r in records)
    assert any(r["level"] == "ERROR" and "Revision Scan failed" in r["message"] for r in records)
    warnings = json.loads(_call(logurl + "&level=WARNING", key=KEY)[1])["items"]
    assert any(r["name"] == "romarr.health_logging" and "HTTP 409" in r["message"] for r in warnings)
    assert not any(r["level"] == "INFO" for r in warnings)


def test_health_http_exception_and_rate_limit_diagnostics(served, monkeypatch, caplog):
    import logging
    from romarr import app
    service, url = served
    caplog.set_level(logging.INFO)
    def fail(*_a, **_k):
        raise RuntimeError("private-exception-value " + KEY)
    monkeypatch.setattr(app, "scan_configured_libraries", fail)
    status, body, _ = _call(url + "/api/v1/doctor/scan", key=KEY)
    assert status == 500 and KEY.encode() not in body
    with monkeypatch.context() as m:
        m.setattr(service.limiter, "check", lambda *_a: (False, 1))
        assert _call(url + "/api/v1/health/report", key=KEY)[0] == 429
    _wait_health_logs()
    records = [r for r in service.logring.tail(limit=1000)["items"] if r["name"] == "romarr.health_logging"]
    assert any(r["level"] == "ERROR" and "HTTP 500" in r["message"] and "Unexpected server exception" in r["message"] for r in records)
    assert any("RuntimeError" in r["message"] and "test_health.py:" in r["message"] for r in records)
    assert any(r["level"] == "WARNING" and "HTTP 429" in r["message"] for r in records)
    assert not any("private-exception-value" in r["message"] or KEY in r["message"] for r in records)


def _captured_health_audit(caplog):
    import logging
    from romarr import health_logging
    caplog.set_level(logging.INFO, logger="romarr.health_logging")
    return health_logging.HealthAudit()


def test_health_log_shape_validation_and_report_repeat_window(monkeypatch, caplog):
    from romarr import health_logging
    audit = _captured_health_audit(caplog)
    fix = "/api/v1/health/fix"
    audit.record(fix, 409, {"ok": False, "message": "Connection refused: private-id"},
                 action="retest-client")
    report = "/api/v1/health/report"
    doctor = "/api/v1/doctor/scan"
    revision = "/api/v1/upgrades/revisions"
    audit.record(report, 200, {"status": "ok"})
    audit.record(doctor, 200, {"ok": True, "roots": "invalid"})
    audit.record(revision, 200, {"ok": True, "scanned": 2, "upgradeable_count": 1, "opportunities": []})
    audit.record(doctor, 200, {"ok": True, "files_checked": 42, "summary": {}})
    audit.record(revision, 200, {"ok": True, "scanned": 2, "upgradeable_count": 0, "opportunities": []})
    now = [1000.0]
    from types import SimpleNamespace
    monkeypatch.setattr(health_logging, "time", SimpleNamespace(monotonic=lambda: now[0]))
    ok = {"status": "ok", "findings": [], "checks_run": 14}
    audit.record(report, 200, ok)
    audit.record(report, 200, ok)
    now[0] += health_logging.REPEAT_SECONDS
    audit.record(report, 200, ok)
    _wait_health_logs()
    records = [r for r in caplog.records if r.name == "romarr.health_logging"]
    for expected in ("Download Client Retest failed", "Invalid health report", "Invalid library scan response",
                     "Invalid revision scan response", "Library Scan completed", "Revision Scan completed"):
        assert any(expected in r.message for r in records), expected
    assert sum("Health Check completed" in r.message for r in records) == 2
    assert not any("private-id" in r.message or "arbitrary-input" in r.message for r in records)


def test_health_affected_instances_preserve_repair_identity(service, monkeypatch):
    """Same-named clients get distinct safe labels without changing finding IDs."""
    original = service.store.list_items
    monkeypatch.setattr(service.store, "list_items", lambda key: [
        {"id": "first", "name": "qBittorrent"},
        {"id": "second", "name": "qBittorrent"},
    ] if key == "download_clients" else original(key))
    service.download_clients = lambda: [
        {"id": ident, "name": "qBittorrent", "configured": True, "ok": False,
         "detail": "Connection refused"} for ident in ("first", "second")]
    report = health.build_report(service)
    for number, ident in enumerate(("first", "second"), 1):
        finding = by_id(report, f"unreachable:client:{ident}")
        assert finding["affected"] == f"Download Client {number}: qBittorrent"
        assert fix_ids(finding) == {f"retest-client:{ident}"}


def test_health_audit_log_failure_does_not_replace_operation_result(monkeypatch):
    """Even a failing fallback log sink must not turn a repair into an HTTP failure."""
    from romarr import health_logging

    def broken(*args, **kwargs):
        raise OSError("fixture log sink unavailable")

    audit = health_logging.HealthAudit()
    monkeypatch.setattr(audit, "_emit", broken)
    monkeypatch.setattr(health_logging.log, "warning", broken)
    audit.record("/api/v1/health/fix", 200, {"ok": True})
    _wait_health_logs()


def test_health_rejects_overlapping_repairs(service, monkeypatch):
    started, release = threading.Event(), threading.Event()
    results = []

    def slow(*args):
        started.set()
        assert release.wait(5)
        return {"ok": True, "message": "done"}

    monkeypatch.setitem(health_fixes.HANDLERS, "retest-client", slow)
    thread = threading.Thread(target=lambda: results.append(
        health.apply_fix(service, "retest-client:one")))
    thread.start()
    try:
        assert started.wait(2)
        result = health.apply_fix(service, "retest-client:one")
        assert not result["ok"] and result["busy"]
    finally:
        release.set()
        thread.join(5)
    assert results == [{"ok": True, "message": "done"}]


def test_health_backup_is_independent_of_a_blocked_import(service, monkeypatch):
    started, release = threading.Event(), threading.Event()
    results = []

    def blocked_import(name):
        assert name == "ImportCompleted"
        started.set()
        assert release.wait(5)
        return {"ok": True, "message": "done"}

    monkeypatch.setattr(service, "run_command", blocked_import)
    Path(service.store.path).write_text("{}")
    monkeypatch.setitem(health_fixes.HANDLERS, "retest-client", lambda *_: {"ok": True})
    thread = threading.Thread(target=lambda: results.append(
        health.apply_fix(service, "retry-task:ImportCompleted")))
    thread.start()
    try:
        assert started.wait(2)
        duplicate = health.apply_fix(service, "retry-task:ImportCompleted")
        assert not duplicate["ok"] and duplicate["busy"]
        assert health.apply_fix(service, "retest-client:one")["ok"]
        assert health_fixes._fix_guard.locked()
        backup = health.apply_fix(service, "create-backup")
        assert backup["ok"] and health_fixes.latest_backup(service).read_text() == "{}"
    finally:
        release.set()
        thread.join(5)
    assert results == [{"ok": True, "message": "done"}]


def test_health_audit_scrubs_bare_indexer_credentials(served, monkeypatch):
    service, url = served
    credential = "fixture-private-indexer-key-928"
    service.store.settings["indexers"] = [
        {"id": "fixture", "name": "Fixture", "type": "torznab",
         "url": f"https://fixture.invalid/api?apikey={credential}"}]
    monkeypatch.setattr(service, "test_indexer", lambda cfg: {
        "ok": False, "message": f"Connection refused: {credential} apikey={credential}"})
    status, response, _ = _call(url + "/api/v1/health/fix", method="POST",
                                 body={"id": "retest-indexer:fixture"}, key=KEY)
    assert status == 409
    assert credential.encode() not in response
    assert "Connection refused" in json.loads(response)["message"]
    _wait_health_logs()
    records = [r["message"] for r in service.logring.tail(limit=1000)["items"]
               if r["name"] == "romarr.health_logging"]
    assert any("Search Source Retest failed" in msg for msg in records)
    assert all("Connection refused" not in msg for msg in records)
    assert all(credential not in msg for msg in records)


def _assert_hub_search_source(service, monkeypatch):
    monkeypatch.setattr("romarr.hub.available", lambda: True)
    monkeypatch.setattr("romarr.hub.plugins", lambda: {"items": []})
    monkeypatch.setattr("romarr.hub.searchable_plugins", lambda: ["fixture"])
    assert "config:no-search-source" in ids(health.build_report(service))
    monkeypatch.setattr(service, "_hub_enabled", lambda: True)
    assert "config:no-search-source" not in ids(health.build_report(service))


def test_searchable_hub_plugin_is_a_search_source(service, monkeypatch):
    _assert_hub_search_source(service, monkeypatch)


def test_missing_read_then_successful_write_is_not_a_missing_folder(service, monkeypatch):
    monkeypatch.setattr(health, "_watched_paths", lambda _, **kwargs: {"download folder": Path("fixture")})
    monkeypatch.setattr(health, "_read_probe", lambda _: FileNotFoundError())
    monkeypatch.setattr(health, "_write_probe", lambda _: None)
    assert health._storage_findings(service) == []


def test_backup_reader_ignores_disappearing_old_backups(service, monkeypatch):
    Path(service.store.path).write_text("{}")
    assert health_fixes.create_backup(service)["ok"]
    fresh = health_fixes.latest_backup(service)
    stale = fresh.parent / "romarr-old.json.bak"
    stale.write_text("{}")
    original = Path.lstat

    def missing(self, *args, **kwargs):
        if self == stale:
            raise FileNotFoundError()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", missing)
    assert health_fixes.latest_backup(service) == fresh
    assert health_fixes.backup_age_seconds(service) < 60


def test_published_backup_survives_retention_failure(service, monkeypatch):
    Path(service.store.path).write_text("{}")
    assert health_fixes.create_backup(service)["ok"]
    original = Path.unlink
    monkeypatch.setattr(health_fixes, "BACKUPS_KEPT", 1)

    def refuse(self, *args, **kwargs):
        if self.suffix == ".bak":
            raise PermissionError()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)
    result = health_fixes.create_backup(service)
    assert result["ok"] and result["retention_warning"]
    assert (health_fixes.backup_dir(service) / result["backup"]).is_file()


def test_blocked_affected_config_read_obeys_shared_deadline(service, monkeypatch):
    release = threading.Event()
    entered = threading.Event()
    original = health._affected_configs

    def blocking(target):
        entered.set()
        release.wait(5)
        return original(target)

    monkeypatch.setattr(health, "_affected_configs", blocking)
    start = time.monotonic()
    try:
        report = health.build_report(service, deadline=0.2)
        assert entered.wait(1)
        assert report["checks_run"] == len(health.CHECKS)
        assert time.monotonic() - start < 2
    finally:
        release.set()


def test_reused_worker_cannot_publish_old_observation(service):
    release = threading.Event()
    started = threading.Event()

    def old():
        started.set()
        release.wait(5)
        return [{"id": "old", "name": "Old", "configured": True, "ok": False}]

    service.download_clients = old
    try:
        health.build_report(service, deadline=0.1)
        assert started.is_set()
        # While an old worker is held, a new report must not consume that
        # worker's observation even if it finishes during other probes.
        def later():
            release.set()
            return []
        service.libraries_status = later
        result = health.build_report(service, deadline=0.5)
        assert "pending-check:clients" in ids(result)
        assert "unreachable:client:old" not in ids(result)
    finally:
        release.set()


def test_report_marks_outstanding_repair(service):
    assert health_fixes._fix_guard.acquire(blocking=False)
    try:
        assert health.build_report(service)["repair_pending"] is True
    finally:
        health_fixes._fix_guard.release()
    assert health.build_report(service)["repair_pending"] is False


def test_mdm_remote_client_does_not_require_local_executable(service, monkeypatch, tmp_path):
    from romarr import mdm
    remote = mdm.MdmTorrentClient(mdm.MdmTorrentConfig(
        mode="remote", remote_url="https://mdm.example:8463",
        cli_path="unused-remote-path", data_dir=str(tmp_path)))
    service.clients = [remote]
    calls = []

    def availability(path, **kwargs):
        calls.append(path)
        return {"available": False, "reason": "Executable not installed"}

    monkeypatch.setattr(mdm, "availability", availability)
    assert "capability:mdm" not in ids(health.build_report(service))
    assert not calls
    local = mdm.MdmDirectClient(mdm.MdmDirectConfig(
        cli_path="local-path", data_dir=str(tmp_path), save_path=str(tmp_path)))
    service.clients.append(local)
    assert "capability:mdm" in ids(health.build_report(service))
    assert calls == ["local-path"]


def test_backup_ignores_nonregular_entries(service, monkeypatch):
    import stat
    from types import SimpleNamespace
    folder = health_fixes.backup_dir(service)
    folder.mkdir()
    (folder / "romarr-directory.json.bak").mkdir()
    link = folder / "romarr-link.json.bak"
    link.touch()
    original = Path.lstat

    def entry_info(self):
        if self == link:
            return SimpleNamespace(st_mode=stat.S_IFLNK, st_mtime=9e12)
        return original(self)

    monkeypatch.setattr(Path, "lstat", entry_info)
    assert health_fixes.latest_backup(service) is None
    assert health_fixes.backup_age_seconds(service) is None
    Path(service.store.path).write_text("{}")
    monkeypatch.setattr(health_fixes, "BACKUPS_KEPT", 1)
    saved = health_fixes.create_backup(service)
    assert saved["ok"]
    assert health_fixes.latest_backup(service).name == saved["backup"]
    assert link.exists() and (folder / "romarr-directory.json.bak").is_dir()


def test_mwm_uses_the_same_url_for_validation_and_dispatch():
    from unittest.mock import MagicMock
    from romarr.scanners import mwm_call

    settings = MagicMock()
    settings.get.side_effect = ["https://example.invalid", "http://other.invalid"]
    session = MagicMock()
    response = session.post.return_value.__enter__.return_value
    response.status_code = 200
    response.json.return_value = {"ok": True}
    assert mwm_call(settings, {"ROMARR_MWM_TOKEN": "dummy"}, "scan", {}, session) == {"ok": True}
    settings.get.assert_called_once_with("scanner_mwm_url")
    assert session.post.call_args.args[0] == "https://example.invalid/api/scan"
    assert session.post.call_args.kwargs["allow_redirects"] is False


def test_report_marks_backup_and_ordinary_repairs_independently(service):
    for guard, ordinary, backup, connection in (
        (health_fixes._fix_guard, True, False, False),
        (health_fixes._backup_fix_guard, False, True, False),
        (health_fixes._connection_fix_guard, False, False, True),
    ):
        assert guard.acquire(blocking=False)
        try:
            result = health.build_report(service)
            assert result["repair_pending"]
            assert result["nonbackup_repair_pending"] is (ordinary or connection)
            assert result["ordinary_repair_pending"] is ordinary
            assert result["connection_pending"] is connection
            assert result["backup_pending"] is backup
        finally:
            guard.release()

def test_health_audit_rejects_empty_non_list_fixes():
    from romarr.health_logging import _valid_report
    finding = {"title": "Fixture", "severity": "warning"}
    assert _valid_report({"status": "warning", "findings": [finding]})
    assert _valid_report({"status": "warning", "findings": [{**finding, "fixes": []}]})
    for invalid in ("", None, {}, False):
        assert not _valid_report({"status": "warning", "findings": [{**finding, "fixes": invalid}]})


def test_disabled_or_unaddressed_indexers_do_not_hide_missing_search(service, monkeypatch):
    service.store.settings["indexers"] = [
        {"id": "disabled", "enable": False, "url": "https://fixture.invalid"},
        {"id": "unaddressed", "enable": True}]
    monkeypatch.setattr("romarr.hub.available", lambda: False)
    assert "config:no-search-source" in ids(health.build_report(service))
    _assert_hub_search_source(service, monkeypatch)


def test_backup_retention_continues_when_a_candidate_disappears(service, monkeypatch):
    folder = health_fixes.backup_dir(service)
    folder.mkdir()
    stale = folder / "romarr-stale.json.bak"
    vanished = folder / "romarr-vanished.json.bak"
    stale.touch()
    vanished.touch()
    original = health_fixes._backup_mtime
    calls = 0

    def mtime(path):
        nonlocal calls
        if path == vanished:
            calls += 1
            if calls == 2:
                vanished.unlink()
                raise FileNotFoundError()
            return original(path) + 1
        return original(path)

    monkeypatch.setattr(health_fixes, "_backup_mtime", mtime)
    monkeypatch.setattr(health_fixes, "BACKUPS_KEPT", 1)
    Path(service.store.path).write_text("{}")
    result = health_fixes.create_backup(service)
    assert result["ok"] and not result["retention_warning"]
    assert not stale.exists() and not vanished.exists()

def test_http_delayed_duplicate_repair_replays_the_same_attempt(served, monkeypatch):
    service, url = served
    calls = []

    def fake_operation(service, fix_id, *, confirm=False):
        calls.append((fix_id, confirm))
        return {"ok": True, "message": "Sweep completed"}

    monkeypatch.setattr(health, "apply_fix", fake_operation)
    assert _call(url + "/api/v1/health/attempt")[0] in (401, 302)
    status, issued, headers = _call(url + "/api/v1/health/attempt", key=KEY)
    assert status == 200
    body = {"id": "retry-task:FailedDownloads", "confirm": False, "request_id": json.loads(issued)["request_id"]}
    # The retry arrives first, the original proxy-delayed POST later.
    for _ in range(2):
        status, response, _ = _call(url + "/api/v1/health/fix", method="POST", body=body, key=KEY)
        assert status == 200 and json.loads(response)["message"] == "Sweep completed"
    assert calls == [("retry-task:FailedDownloads", False)]
    assert _call(url + "/api/v1/health/fix", method="POST",
                 body={**body, "id": "create-backup"}, key=KEY)[0] == 409
    assert len(calls) == 1
    new_id = json.loads(_call(url + "/api/v1/health/attempt", key=KEY)[1])["request_id"]
    assert _call(url + "/api/v1/health/fix", method="POST",
                 body={**body, "request_id": new_id}, key=KEY)[0] == 200
    assert len(calls) == 2

def test_backup_replay_retains_saved_file_timestamp(service):
    Path(service.store.path).write_text('{"example": 1}')
    requests = health_fixes.HealthFixRequests()
    request_id = requests.issue()["request_id"]
    first = requests.run(service, "create-backup", request_id=request_id)
    assert first["ok"]
    saved = health_fixes.backup_dir(service) / first["backup"]
    assert first["backup_saved_at"] == saved.stat().st_mtime
    observed = health._backup_state(service)
    assert first["backup_order"]["instance"] == observed["backup_order"]["instance"]
    assert first["backup_order"]["sequence"] < observed["backup_order"]["sequence"]
    replay = requests.run(service, "create-backup", request_id=request_id)
    assert replay == first
    assert list(health_fixes.backup_dir(service).glob("romarr-*.json.bak")) == [saved]

def test_expired_health_repair_id_cannot_start_another_sweep(service, monkeypatch):
    requests = health_fixes.HealthFixRequests()
    clock = [time.time()]
    monotonic = [100.0]
    monkeypatch.setattr(health_fixes.time, "time", lambda: clock[0])
    monkeypatch.setattr(health_fixes.time, "monotonic", lambda: monotonic[0])
    calls = []
    def sweep(*args, **kwargs):
        calls.append(args)
        return {"ok": True, "message": "Done"}
    request_id = requests.issue()["request_id"]
    assert requests.run(service, "retry-task:FailedDownloads", request_id=request_id, operation=sweep)["ok"]
    clock[0] += 3599
    monotonic[0] += 3599
    assert requests.run(service, "retry-task:FailedDownloads", request_id=request_id, operation=sweep)["ok"]
    clock[0] += 2
    monotonic[0] += 2
    expired = requests.run(service, "retry-task:FailedDownloads", request_id=request_id, operation=sweep)
    assert not expired["ok"] and expired["request_expired"]
    assert len(calls) == 1
    new_id = requests.issue()["request_id"]
    assert requests.run(service, "retry-task:FailedDownloads", request_id=new_id, operation=sweep)["ok"]
    assert len(calls) == 2

def test_health_attempts_use_the_server_clock_and_never_retry_after_restart(service, monkeypatch):
    requests = health_fixes.HealthFixRequests()
    mono = [100.0]
    monkeypatch.setattr(health_fixes.time, "monotonic", lambda: mono[0])
    first = requests.issue()["request_id"]
    calls = []
    def operation(*args, **kwargs):
        calls.append(args)
        return {"ok": True}
    # No timestamp from the browser is trusted; even a radically different
    # wall clock cannot affect the reservation window.
    monkeypatch.setattr(health_fixes.time, "time", lambda: -900000)
    assert requests.run(service, "retry-task:FailedDownloads", request_id=first, operation=operation)["ok"]
    assert not health_fixes.HealthFixRequests().run(service, "retry-task:FailedDownloads", request_id=first, operation=operation)["ok"]
    unused = requests.issue()["request_id"]
    mono[0] += 301
    assert not requests.run(service, "retry-task:FailedDownloads", request_id=unused, operation=operation)["ok"]
    assert len(calls) == 1


@pytest.mark.parametrize("escaped", [False, True])
def test_health_http_unknown_after_dispatch_replays_once(served, monkeypatch, escaped):
    """Exceptions after possible state changes are not ordinary refusals."""
    service, url = served
    calls = []
    def fail_after_mutation(*args, **kwargs):
        calls.append("changed")
        raise OSError("fixture storage failure")
    if escaped:
        monkeypatch.setattr(health, "apply_fix", fail_after_mutation)
    else:
        monkeypatch.setitem(health_fixes.HANDLERS, "retry-task", fail_after_mutation)
    request_id = json.loads(_call(url + "/api/v1/health/attempt", key=KEY)[1])["request_id"]
    body = {"id": "retry-task:FailedDownloads", "confirm": False, "request_id": request_id}
    observed = []
    for _ in range(2):
        status, response, _ = _call(url + "/api/v1/health/fix", method="POST", body=body, key=KEY)
        assert status == 409
        result = json.loads(response)
        assert result["ok"] is False and result["unknown_outcome"] is True
        assert "fixture storage failure" not in result["message"]
        observed.append(result)
    assert observed[0] == observed[1] and calls == ["changed"]
    if not escaped:
        status, response, _ = _call(url + "/api/v1/health/fix", method="POST",
                                    body={"id": "not-a-fix"}, key=KEY)
        assert status == 409 and "unknown_outcome" not in json.loads(response)


def test_health_audit_sanitises_untrusted_exception_details():
    from romarr import health_logging

    assert health_logging._safe_exception("ValueError at app.py:12 (handler)") == (
        "ValueError at app.py:12 (handler)")
    assert health_logging._safe_exception(
        "ValueError: failed for /private/library?api_key=secret") == "UnexpectedError"


def test_health_http_audit_sink_failure_does_not_change_response(served, monkeypatch):
    from romarr import health_logging
    service, url = served
    def broken(*args, **kwargs):
        raise OSError("fixture audit sink unavailable")
    monkeypatch.setattr(health_logging.HealthAudit, "_emit", broken)
    monkeypatch.setattr(health_logging.log, "warning", broken)
    assert _call(url + "/api/v1/health/report", key=KEY)[0] == 200
    assert _call(url + "/api/v1/health/fix", method="POST", body={"id": "not-a-fix"}, key=KEY)[0] == 409
    _wait_health_logs()


def test_backup_probe_records_when_age_is_measured(service, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(health_fixes, "latest_backup", lambda _: Path("fixture"))
    monkeypatch.setattr(health_fixes, "_backup_mtime", lambda _: 1200.5)
    monkeypatch.setattr(health_fixes, "time", SimpleNamespace(time=lambda: 1234.5))
    result = health._backup_state(service)
    assert result["age_seconds"] == 34
    assert datetime.fromisoformat(result["observed_at"]).timestamp() == 1234.5
    assert result["saved_at"] == 1200.5
    assert result["observed_timestamp"] == 1234.5
    monkeypatch.setattr(health_fixes, "time", SimpleNamespace(time=lambda: 1100.0))
    with pytest.raises(OSError, match="ahead"):
        health._backup_state(service)
    assert health_fixes.backup_age_seconds(service) is None


def test_health_download_paths_follow_import_mapping(service, tmp_path):
    service.store.settings["download_clients"] = [
        {"id": "own", "save_path": "/downloads/roms", "remote_path": "/downloads",
         "local_path": str(tmp_path / "own")},
        {"id": "global", "save_path": "/downloads/roms"}]
    service.store.settings["remote_path_mappings"] = [
        {"remote": "/downloads/roms", "local": str(tmp_path / "shared")}]
    paths = health._watched_paths(service)
    assert paths["download folder 1"] == tmp_path / "own" / "roms"
    assert paths["download folder 2"] == tmp_path / "shared"
    service.store.settings["remote_path_mappings"].extend([None, {"remote": None, "local": "/tmp"}])
    service.store.settings["download_clients"].append({"id": "unmapped", "save_path": "/other"})
    assert health._watched_paths(service) == paths
    report = health.build_report(service)
    assert "config:remote-path-mappings" in ids(report)
    assert "storage:mapping:download-folder-3" in ids(report)
    assert not {"check-failed:storage", "check-failed:disk"} & ids(report)
    service.store.settings["remote_path_mappings"] = [None]
    paths = health._watched_paths(service)
    assert paths["the data folder"] == Path(service.store.path).parent
    assert paths["download folder 1"] == tmp_path / "own" / "roms"
    assert "download folder 2" not in paths and "download folder 3" not in paths


def test_relative_client_override_cannot_hide_valid_global_mapping(service, tmp_path):
    from types import SimpleNamespace
    service.store.settings["download_clients"] = [
        {"id": "legacy", "save_path": "/remote/Game", "remote_path": "/remote", "local_path": "relative"}]
    service.store.settings["remote_path_mappings"] = [
        {"remote": "/remote", "local": str(tmp_path)}]
    legacy = SimpleNamespace(romarr_path_mapping={"remote": "/remote", "local": "relative"})
    assert service._path_mappings_for(legacy, "/remote/Game") == service.store.settings["remote_path_mappings"]
    assert health._watched_paths(service)["download folder 1"] == tmp_path / "Game"
    service.store.settings["remote_path_mappings"] = []
    assert "download folder 1" not in health._watched_paths(service)


def test_health_nested_windows_mapping_matches_import(service, tmp_path):
    service.store.settings["download_clients"] = [
        {"id": "own", "save_path": r"D:\Downloads\Complete\NES",
         "remote_path": r"D:\Downloads", "local_path": str(tmp_path)}]
    paths = health._watched_paths(service)
    assert paths["download folder 1"] == tmp_path / "Complete" / "NES"


def test_health_audit_deduplicates_each_report_outcome_and_logs_uncertainty(caplog):
    import logging
    audit = _captured_health_audit(caplog)
    path = "/api/v1/health/report"
    warning = {"status": "warning", "checks_run": 2, "findings": [{"severity": "warning", "title": "Fixture warning"}]}
    error = {"status": "error", "checks_run": 2, "findings": [{"severity": "error", "title": "Fixture error"}]}
    for result in (warning, warning, error, warning, error, error):
        audit.record(path, 200, result)
    audit.record(path, 500)
    audit.record(path, 500)
    audit.record(path, 200, error)
    audit.record("/api/v1/health/fix", 409,
                 {"unknown_outcome": True, "message": "private fixture"}, action="backup")
    _wait_health_logs()
    lines = [r for r in caplog.records if r.name == "romarr.health_logging"]
    assert len(lines) == 7
    assert "HTTP 500" in lines[-3].message
    assert "HTTP 200" in lines[-2].message
    assert lines[-1].levelno == logging.ERROR and "outcome unknown" in lines[-1].message
    assert "private fixture" not in lines[-1].message


def test_missing_library_storage_retained_when_status_unavailable(service, monkeypatch):
    path = service.library / "absent"
    monkeypatch.setattr(health, "_read_probe", lambda _: FileNotFoundError())
    monkeypatch.setattr(health, "_write_probe", lambda _: FileNotFoundError())
    monkeypatch.setattr(health, "_watched_paths", lambda _, **kwargs: {"library Fixture": path})
    storage = health._storage_findings(service)
    probes = {"storage": {"value": storage}, "libraries": {"timed_out": True}}
    # Use the actual probe result contract.
    assert any(f["id"] == "storage:missing:library-Fixture" for f in storage)
    assert health._check_disk_and_permissions(service, probes) == [
        {k: v for k, v in issue.items() if k != "_storage_path"} for issue in storage
    ]
    probes["libraries"] = {"value": [{"path": str(path), "path_exists": False}]}
    assert not health._check_disk_and_permissions(service, probes)


def test_indexer_probe_keeps_tested_identity_after_settings_change(service, monkeypatch):
    service.store.settings["indexers"] = [{"id": "fixture", "name": "Before", "url": "http://example.test"}]
    def test(_):
        service.store.settings["indexers"] = [{"id": "fixture", "name": "After", "url": "http://other.test"}]
        return {"ok": False, "message": "Connection refused"}
    monkeypatch.setattr(service, "test_indexer", test)
    result = health._indexer_probes(service)
    assert result["fixture"]["tested_name"] == "Before"
    findings = health._check_search_sources(service, {"indexers": {"value": result}})
    assert any("Before" in f["title"] and "Before" in f["affected"] for f in findings)


def test_health_audit_fingerprints_changed_findings_without_logging_private_data(caplog):
    """Same severity with a changed diagnostic is logged; ordering is immaterial."""
    audit = _captured_health_audit(caplog)
    def report(*names):
        return {"status": "warning", "findings": [
            {"id": name, "title": name, "severity": "warning", "detail": "private path"} for name in names]}
    for payload in (report("private A", "private B"), report("private B", "private A"),
                    report("private A", "private C"), report("private A", "private C")):
        audit.record("/api/v1/health/report", 200, payload)
    _wait_health_logs()
    lines = [r.message for r in caplog.records if r.name == "romarr.health_logging"]
    assert len(lines) == 2
    assert all("found warnings" in line and "private" not in line for line in lines)


def test_health_audit_retries_failed_reservation(monkeypatch):
    """An older failed emission cannot erase a newer successful reservation."""
    from romarr import health_logging
    audit = health_logging.HealthAudit()
    clock = [1.0]
    monkeypatch.setattr(health_logging.time, "monotonic", lambda: clock[0])
    report = {"status": "ok", "findings": []}
    path = "/api/v1/health/report"
    calls = []

    def emit(*args):
        calls.append(args)
        if len(calls) == 1:
            raise OSError("sink unavailable")
        if len(calls) == 2:
            clock[0] += health_logging.REPEAT_SECONDS + 1
            audit.record(path, 200, report)
            raise OSError("old emission failed")

    monkeypatch.setattr(health_logging.log, "log", emit)
    audit.record(path, 200, report)
    _wait_health_logs()
    assert not audit._last
    audit.record(path, 200, report)
    audit.record(path, 200, report)
    _wait_health_logs()
    _wait_health_logs()  # The sink may enqueue the newer reservation itself.
    assert len(calls) == 3 and len(audit._last) == 1


def test_missing_probe_file_does_not_mean_parent_is_missing(service, monkeypatch, tmp_path):
    """A disappearing temp file is a write-check warning, not a missing folder."""
    paths = {"library 1": tmp_path, "library 2": tmp_path / "absent"}
    monkeypatch.setattr(health, "_watched_paths", lambda _, **kwargs: paths)
    monkeypatch.setattr(health, "_read_probe", lambda p: None if p == tmp_path else FileNotFoundError())
    monkeypatch.setattr(health, "_write_probe", lambda _: FileNotFoundError())
    findings = {row["id"] for row in health._storage_findings(service)}
    assert findings == {"storage:write-check:library-1", "storage:missing:library-2"}


def test_backup_age_remains_available_during_retention(service, monkeypatch):
    Path(service.store.path).write_text("{}")
    assert health_fixes.create_backup(service)["ok"]
    monkeypatch.setattr(health_fixes, "BACKUPS_KEPT", 1)
    entered, release = threading.Event(), threading.Event()
    original = Path.unlink
    result = []

    def blocked(self, *args, **kwargs):
        if self.suffix == ".bak":
            entered.set()
            assert release.wait(5)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", blocked)
    worker = threading.Thread(target=lambda: result.append(health_fixes.create_backup(service)))
    worker.start()
    try:
        assert entered.wait(3)
        start = time.monotonic()
        assert health_fixes.backup_age_seconds(service) is not None
        assert time.monotonic() - start < 2
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive() and result[0]["ok"]


def test_health_rejects_mapped_parent_traversal_without_probing_escape(service, tmp_path, monkeypatch):
    local = tmp_path / "mapped"
    local.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    service.store.settings["download_clients"] = [
        {"id": "escape", "save_path": "/downloads/../outside"},
        {"id": "windows", "save_path": "/downloads/..\\outside"},
        {"id": "safe", "save_path": "/downloads/safe"}]
    service.store.settings["remote_path_mappings"] = [{"remote": "/downloads", "local": str(local)}]
    probed = []
    monkeypatch.setattr(health, "_read_probe", lambda path: probed.append(path))
    monkeypatch.setattr(health, "_write_probe", lambda path: probed.append(path))
    findings = health._storage_findings(service)
    resolved = {Path(path).resolve() for path in probed}
    assert outside.resolve() not in resolved
    assert (local / "safe").resolve() in resolved
    assert {f["id"] for f in findings} >= {"storage:mapping:download-folder-1", "storage:mapping:download-folder-2"}


def test_storage_path_dedupe_does_not_match_redacted_home_names(service, monkeypatch):
    # Redaction intentionally maps two distinct homes to the same display text.
    path = Path("C:/Users/alice/roms")
    other = Path("C:/Users/bob/roms")
    monkeypatch.setattr(health, "_watched_paths", lambda _, **kwargs: {"library 1": path})
    monkeypatch.setattr(health, "_read_probe", lambda _: FileNotFoundError())
    monkeypatch.setattr(health, "_write_probe", lambda _: FileNotFoundError())
    original_stat = Path.stat
    def fake_stat(self, *args, **kwargs):
        if self == path:
            raise FileNotFoundError()
        return original_stat(self, *args, **kwargs)
    monkeypatch.setattr(Path, "stat", fake_stat)
    storage = health._storage_findings(service)
    probes = {"storage": {"value": storage}, "libraries": {"value": [{"path": str(other), "path_exists": False}]}}
    found = health._check_disk_and_permissions(service, probes)
    assert len(found) == 1 and "_storage_path" not in found[0]
    probes["libraries"]["value"][0]["path"] = str(path)
    assert not health._check_disk_and_permissions(service, probes)



def test_backup_publication_does_not_wait_for_a_stalled_observation(service, monkeypatch):
    """A racing probe retries and observes a backup published while it waited."""
    Path(service.store.path).write_text("{}")
    entered, release = threading.Event(), threading.Event()
    original = health_fixes.latest_backup
    observations, writes = [], []
    scanned = []

    def stalled(svc):
        if not scanned:
            scanned.append(True)
            entered.set()
            assert release.wait(5)
            return None
        return original(svc)

    monkeypatch.setattr(health_fixes, "latest_backup", stalled)
    reader = threading.Thread(target=lambda: observations.append(health_fixes.backup_age_observation(service)))
    writer = threading.Thread(target=lambda: writes.append(health_fixes.create_backup(service)))
    reader.start()
    try:
        assert entered.wait(3)
        writer.start()
        writer.join(3)
        assert not writer.is_alive() and writes[0]["ok"]
    finally:
        release.set()
        reader.join(5)
        if writer.ident is not None:
            writer.join(5)
    assert not reader.is_alive()
    published = health_fixes.backup_dir(service) / writes[0]["backup"]
    assert observations[0][0] is not None
    assert observations[0][2] == published.stat().st_mtime
    assert health_fixes.latest_backup(service) == published


def test_stalled_health_log_does_not_block_http_or_grow_queue(served, monkeypatch):
    """A blocked diagnostic sink cannot delay a Health response or grow without bound."""
    from romarr import health_logging
    _, url = served
    _wait_health_logs()
    entered, release = threading.Event(), threading.Event()
    response = []

    def blocked(*args):
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(health_logging.log, "log", blocked)
    worker = threading.Thread(target=lambda: response.append(_call(url + "/api/v1/health/report", key=KEY)[0]))
    worker.start()
    try:
        assert entered.wait(5)
        worker.join(3)
        assert not worker.is_alive() and response == [200]
        audit = health_logging.HealthAudit()
        for _ in range(health_logging._LOG_QUEUE.maxsize + 1):
            audit.record("/api/v1/health/fix", 200, {"ok": True})
        assert health_logging._LOG_QUEUE.full()
        audit.record("/api/v1/health/report", 200, {"status": "ok", "findings": []})
        assert not audit._last  # A dropped report must not suppress a future poll.
    finally:
        release.set()
        worker.join(5)
        _wait_health_logs()



def test_health_report_uses_end_of_scan_activity(service, monkeypatch):
    """A repair completing during probes must not leave its lane disabled."""
    pending = [True, True, True]
    original = health.run_probes

    def probes(*args):
        result = original(*args)
        pending[:] = [False, False, False]
        return result

    monkeypatch.setattr(health_fixes, "repair_activity", lambda: tuple(pending))
    monkeypatch.setattr(health, "run_probes", probes)
    report = health.build_report(service)
    assert not report["repair_pending"]
    assert not report["backup_pending"] and not report["nonbackup_repair_pending"]


def test_backup_unknown_metadata_never_means_absent_or_fresh(service, monkeypatch):
    folder = health_fixes.backup_dir(service)
    folder.mkdir()
    unreadable = folder / "romarr-unreadable.json.bak"
    unreadable.touch()
    original = Path.lstat

    def fail(self, *args, **kwargs):
        if self == unreadable:
            raise PermissionError()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", fail)
    with pytest.raises(PermissionError):
        health_fixes.backup_age_observation(service)
    assert health_fixes.backup_age_seconds(service) is None
    Path(service.store.path).write_text("{}")
    result = health_fixes.create_backup(service)
    assert result["ok"] and result["retention_warning"]
    assert unreadable.exists()


def test_incomplete_per_client_mapping_is_not_probed(service):
    service.store.settings["download_clients"] = [
        {"id":"fixture", "save_path":"/downloads", "remote_path":"/downloads", "local_path":""}]
    rejected = []
    assert "download folder 1" not in health._watched_paths(service, rejected=rejected)
    assert rejected == [1]


def test_incomplete_global_mapping_is_not_probed(service):
    service.store.settings["download_clients"] = [{"id": "fixture", "save_path": "/downloads/jobs"}]
    service.store.settings["remote_path_mappings"] = [{"remote": "/downloads"}]
    rejected = []
    assert "download folder 1" not in health._watched_paths(service, rejected=rejected)
    assert rejected == [1]


def test_mwm_configuration_rejects_invalid_ports():
    from romarr import scanners
    for port in ("invalid", "65536", "-1", "0"):
        assert scanners.mwm_configuration_problem({"scanner_mwm_url": "https://example.invalid:" + port},
                                                  {"ROMARR_MWM_TOKEN": "fixture"})
    assert not scanners.mwm_configuration_problem({"scanner_mwm_url": "https://example.invalid:443"},
                                                  {"ROMARR_MWM_TOKEN": "fixture"})


@pytest.mark.parametrize("future_seconds", [30, 86400])
def test_future_backups_cannot_displace_usable_backups(service, monkeypatch, future_seconds):
    Path(service.store.path).write_text("{}")
    monkeypatch.setattr(health_fixes, "BACKUPS_KEPT", 2)
    normal = health_fixes.create_backup(service)
    future = health_fixes.create_backup(service)
    directory = health_fixes.backup_dir(service)
    stamp = time.time() + future_seconds
    os.utime(directory / future["backup"], (stamp, stamp))
    newest = health_fixes.create_backup(service)
    assert normal["ok"] and future["ok"] and newest["ok"]
    assert {p.name for p in directory.glob("romarr-*.json.bak")} == {
        normal["backup"], newest["backup"]}
