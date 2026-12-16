"""One-click repairs offered by the Health page.

The rule for what may be a button is deliberately narrow:

* **Safe** fixes only repeat something the operator could already do by hand
  and that changes nothing they would miss: test a connection again, run a
  scheduled task now, take a backup, clear an update lock that is *provably*
  stale. They run on one click.
* **Destructive** fixes (today: releasing an update lock that a failed update
  left on purpose) need two things before they do anything: an explicit
  `confirm`, and a backup of the settings file that is less than a day old.
  Neither is implied by the other.

Every fix answers `{"ok": bool, "message": str}` and may add keys. A refusal is
an ordinary answer, never an exception, because the page shows the message.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import selfupdate, update_safety
from .support_bundle import scrub_text
from .store import StateUnreadable

log = logging.getLogger(__name__)

#: An update lock with nothing in it, older than this, was never handed to a
#: worker: the process that took it died between creating the directory and
#: writing the claim. Younger than this it may simply be starting.
STALE_LOCK_SECONDS = 600
#: A backup older than this does not count as "existing" for a destructive fix.
BACKUP_MAX_AGE_SECONDS = 24 * 3600
BACKUPS_KEPT = 10
_backup_guard = threading.Lock()
_backup_generation = 0
_backup_instance = uuid.uuid4().hex
_backup_sequence = 0
_backup_retention_guard = threading.Lock()
_fix_guard = threading.Lock()
_backup_fix_guard = threading.Lock()
_connection_fix_guard = threading.Lock()
CONNECTION_RETESTS = frozenset({"retest-client", "retest-indexer", "retest-metadata"})

#: Fix kinds that need `confirm` and a fresh backup.
DESTRUCTIVE = frozenset({"release-update-lock"})
HEALTH_TASK_DENIED = frozenset({"ApplyUpdate", "PluginUpdate"})


def refusal(message: str, **extra) -> dict:
    return {"ok": False, "message": message, **extra}


def unknown_outcome(exc: Exception) -> dict:
    """Report a possibly changed operation using only its exception class."""
    return refusal(f"The Health repair outcome is unknown ({type(exc).__name__}). Check again.",
                   unknown_outcome=True)


# --- backups ----------------------------------------------------------------

def backup_dir(service) -> Path:
    """Where Health backups live: beside the settings file, owner-only."""
    return service.store.path.parent / "backups"


class _NotRegularBackup(OSError):
    pass


def _backup_mtime(path: Path) -> float:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise _NotRegularBackup("Not a regular backup file")
    return info.st_mtime


def latest_backup(service) -> Path | None:
    """The newest Health backup, or None."""
    newest = None
    mtime = float("-inf")
    observed = time.time()
    future_dated = False
    try:
        paths = list(backup_dir(service).iterdir())
    except FileNotFoundError:
        return None
    for path in paths:
        if not path.match("romarr-*.json.bak"):
            continue
        try:
            candidate_mtime = _backup_mtime(path)
        except (FileNotFoundError, _NotRegularBackup):
            continue
        if candidate_mtime > observed:
            future_dated = True
            continue
        if candidate_mtime > mtime:
            newest, mtime = path, candidate_mtime
    if newest is None and future_dated:
        raise OSError("Backup timestamps are ahead of the system clock")
    return newest


def _next_backup_order():
    """Called under the backup guard; wall clock adjustments cannot reorder events."""
    global _backup_sequence
    _backup_sequence += 1
    return {"instance": _backup_instance, "sequence": _backup_sequence}


def backup_age_observation(service, *, include_order=False):
    """Return age, measurement time and unchanged saved mtime from one observation."""
    # A slow filesystem observation must never hold the publication lock.
    # Retry once when a writer publishes during the observation; do not turn
    # a racing observation into evidence that a newly published backup is absent.
    for _ in range(2):
        with _backup_guard:
            generation = _backup_generation
        newest = latest_backup(service)
        try:
            mtime = _backup_mtime(newest) if newest is not None else None
        except (FileNotFoundError, _NotRegularBackup):
            # A candidate changed after selection. Re-observe rather than infer absence.
            continue
        with _backup_guard:
            if generation == _backup_generation:
                observed = time.time()
                if mtime is not None and mtime > observed:
                    raise OSError("Backup timestamp is ahead of the system clock")
                result = (None if mtime is None else observed - mtime), observed, mtime
                return (*result, _next_backup_order()) if include_order else result
    raise OSError("Backup publication changed during the observation")


def backup_age_seconds(service) -> float | None:
    try:
        return backup_age_observation(service)[0]
    except OSError:
        return None  # Uncertain freshness cannot authorize a destructive repair.


def create_backup(service, _arg: str = "") -> dict:
    """Save the current state without including any separate encryption key."""
    global _backup_generation
    source = Path(service.store.path)
    encrypted = getattr(service.store, "state_crypto", None) is not None
    try:
        snapshot = service.store.encrypted_snapshot() if encrypted else None
    except (OSError, StateUnreadable):
        return refusal("The encrypted state could not be read or authenticated; no backup was made.")
    if not (snapshot if encrypted else source.is_file()):
        return refusal("There is no persisted state yet, so there is nothing to back up.")
    target_dir = backup_dir(service)
    tmp = None
    retention_warning = ""
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(target_dir, 0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        # Unique names and a private staging file prevent concurrent snapshots
        # or interrupted copies from replacing the last known-good backup.
        target = target_dir / f"romarr-{stamp}-{uuid.uuid4().hex}.json.bak"
        fd, tmp = tempfile.mkstemp(dir=target_dir, prefix=".backup-")
        with os.fdopen(fd, "wb") as out:
            if encrypted:
                out.write(snapshot.encode("utf-8"))
            else:
                with source.open("rb") as original:
                    shutil.copyfileobj(original, out)
            out.flush()
            os.fsync(out.fileno())
        os.utime(tmp, None)
        saved_at = _backup_mtime(Path(tmp))
        os.chmod(tmp, 0o600)
        # Serialize backup writers while allowing age checks during retention.
        with _backup_retention_guard:
            with _backup_guard:
                os.replace(tmp, target)
                tmp = None
                _backup_generation += 1
                published_at = time.time()
                published_order = _next_backup_order()
            try:
                candidates = []
                retention_observed = time.time()
                for path in target_dir.iterdir():
                    if not path.match("romarr-*.json.bak"):
                        continue
                    try:
                        observed = _backup_mtime(path)
                        # A forged or badly skewed future mtime must not evict
                        # a usable backup. The just-published target is kept by
                        # its explicit publication marker, not by its clock.
                        rank_time = (observed if observed <= retention_observed
                                     else float("-inf"))
                        candidates.append((path == target, rank_time, path))
                    except (FileNotFoundError, _NotRegularBackup):
                        continue
                    except OSError:
                        retention_warning = " Older backups could not be removed. Check the backup folder permissions."
                candidates.sort(key=lambda item: item[:2], reverse=True)
                for *_, stale in candidates[BACKUPS_KEPT:]:
                    try:
                        _backup_mtime(stale)
                        stale.unlink(missing_ok=True)
                    except FileNotFoundError:
                        continue
            except OSError:
                retention_warning = " Older backups could not be removed. Check the backup folder permissions."
    except OSError as exc:
        return refusal(f"The backup could not be written ({exc.__class__.__name__}). "
                       "Check that the data folder is writable.")
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    note = (" This encrypted snapshot requires the original key, which is not included."
            if encrypted else "")
    return {"ok": True, "message": f"Backup saved as {target.name} in the data folder.{note}{retention_warning}",
            "backup": target.name, "backup_saved_at": saved_at, "backup_published_at": published_at,
            "backup_order": published_order, "encrypted": encrypted,
            "contains_encryption_key": False, "retention_warning": bool(retention_warning)}


# --- the update lock --------------------------------------------------------

def update_lock_dir(service, env=None) -> Path | None:
    """The self-update lock directory for this install, or None when this
    install is not updated through git (containers, Android, bare copies).
    `env` is the already-detected install, to avoid detecting it twice."""
    env = env or selfupdate.detect()
    if env.kind != "git" or not env.repo:
        return None
    try:
        gitdir = update_safety._cmd("git", "rev-parse", "--absolute-git-dir",
                                    cwd=Path(env.repo))
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(gitdir) / update_safety.LOCK_NAME


def unit_active(run_id: str) -> bool | None:
    """Whether the update worker for `run_id` is still running under systemd;
    None when that cannot be determined."""
    try:
        done = subprocess.run(
            ["systemctl", "is-active", "romarr-selfupdate-" + run_id[:16]],
            capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() in ("active", "activating", "reloading")


def inspect_update_lock(lock: Path | None, *, now: float | None = None,
                        active=None) -> dict:
    """What state the update lock is in.

    `absent`    nothing to do.
    `reserving` created moments ago, empty: an update is starting.
    `stale`     empty and older than STALE_LOCK_SECONDS: no worker was ever
                handed it, so removing it cannot interrupt anything.
    `running`   a worker holds it and systemd says it is alive.
    `recovery`  a worker claimed it and systemd says it is gone. The updater
                leaves the lock in place after a failure on purpose, so
                someone looks at the log before another update starts.
    `unknown`   a worker claimed the lock and systemd could not be asked. Never
                treated as gone: it is left alone.
    """
    active = active or unit_active
    if lock is None:
        return {"state": "absent"}
    try:
        info = lock.lstat()
    except FileNotFoundError:
        return {"state": "absent"}
    except OSError:
        return {"state": "recovery", "reason": "the lock cannot be read"}
    if not lock.is_dir():
        return {"state": "recovery", "reason": "the lock is not a directory"}
    age = (time.time() if now is None else now) - info.st_mtime
    try:
        names = {p.name for p in lock.iterdir()}
    except OSError:
        return {"state": "recovery", "reason": "the lock cannot be listed"}
    if not names:
        state = "stale" if age >= STALE_LOCK_SECONDS else "reserving"
        return {"state": state, "age_seconds": int(age)}
    run_id = ""
    try:
        run_id = (lock / "run_id").read_text(encoding="ascii").strip()
    except OSError:
        pass
    if not run_id:
        return {"state": "recovery", "age_seconds": int(age),
                "reason": "the lock holds files but no worker was ever recorded"}
    alive = active(run_id)
    if alive:
        return {"state": "running", "age_seconds": int(age)}
    if alive is None:
        return {"state": "unknown", "age_seconds": int(age),
                "reason": "the service manager could not be asked about the worker"}
    return {"state": "recovery", "age_seconds": int(age),
            "reason": "an update worker claimed the lock and is no longer running"}


def _clear_stale_lock(service, _arg: str = "") -> dict:
    lock = update_lock_dir(service)
    state = inspect_update_lock(lock)
    if state["state"] == "absent":
        return {"ok": True, "message": "There is no update lock to clear."}
    if state["state"] != "stale":
        return refusal(
            f"The update lock is not provably stale ({state['state']}); "
            "it was left alone.", state=state["state"])
    try:
        lock.rmdir()
    except OSError as exc:
        return refusal(f"The empty lock could not be removed ({exc.__class__.__name__}).")
    return {"ok": True, "message": "Cleared a stale update lock. Updates can run again."}


_release_guard = threading.Lock()


def _identity(path) -> tuple | None:
    """Which directory this is (device and inode) and which worker it names."""
    try:
        info = Path(path).lstat()
        run_id = (Path(path) / "run_id").read_text(encoding="ascii").strip() \
            if (Path(path) / "run_id").exists() else ""
    except OSError:
        return None
    return (info.st_dev, info.st_ino, run_id)


def _release_update_lock(service, _arg: str = "") -> dict:
    """Release a failed update's lock without racing a new updater.

    The directory is first renamed away, which is atomic: from that instant a
    new update can reserve a fresh lock under the old name, and nothing here
    can touch it. The renamed copy is then checked again, and put back if it
    turned out not to be a dead worker's.
    """
    if not _release_guard.acquire(blocking=False):
        return refusal("Another release is already in progress.")
    try:
        lock = update_lock_dir(service)
        inspected = _identity(lock)
        state = inspect_update_lock(lock)
        if state["state"] != "recovery":
            return refusal(f"Nothing to release: the update lock is {state['state']}.",
                           state=state["state"])
        claimed = lock.with_name(f"{lock.name}.releasing-{uuid.uuid4().hex[:8]}")
        try:
            os.rename(lock, claimed)
        except OSError as exc:
            return refusal(f"The lock could not be claimed ({exc.__class__.__name__}); "
                           "it may have just been released or restarted.")
        again = inspect_update_lock(claimed)
        if _identity(claimed) != inspected:
            # Not the directory that was inspected: someone else's claim took
            # the name between the check and the rename.
            again = {"state": "changed"}
        if again["state"] != "recovery":
            try:
                os.rename(claimed, lock)
            except OSError as exc:
                log.warning("update lock %s could not be put back", claimed.name)
                return unknown_outcome(exc)
            return refusal("The lock changed while it was being released, so it "
                           "was left alone.", state=again["state"])
        try:
            shutil.rmtree(claimed)
        except OSError as exc:
            return unknown_outcome(exc)
        return {"ok": True,
                "message": "Released the update lock. Read the update log before "
                           "updating again; the checkout may need attention."}
    finally:
        _release_guard.release()


# --- re-tests and retries ---------------------------------------------------

def _answer(result: dict, okay: str) -> dict:
    ok = bool(result.get("ok"))
    text = str(result.get("message") or (okay if ok else "The test failed."))
    return {"ok": ok, "message": scrub_text(text)}


def _retest_client(service, arg: str) -> dict:
    cfg = service.store.get_item("download_clients", arg)
    if not cfg:
        return refusal("That download client is no longer configured.")
    return _answer(service.test_client(cfg), "Connected.")


def _retest_library(service, arg: str) -> dict:
    for cfg, _backend in getattr(service, "game_libraries", []) or []:
        mine = str(cfg.get("id") or "")
        if mine == arg or (arg == "default" and cfg.get("is_default")):
            return _answer(service.test_library(cfg), "Connected.")
    return refusal("That library is no longer configured.")


def prowlarr_config(service) -> dict | None:
    cfg = getattr(service.prowlarr, "_config", None)
    url = str(service.store.settings.get("_prowlarr_url")
              or getattr(cfg, "base_url", "") or "")
    key = str(getattr(cfg, "api_key", "") or "")
    return {"type": "prowlarr", "url": url, "api_key": key} if url and key else None


def _retest_indexer(service, arg: str) -> dict:
    cfg = (prowlarr_config(service) if arg == "prowlarr"
           else service.store.get_item("indexers", arg))
    if not cfg:
        return refusal("That search source is no longer configured.")
    answer = _answer(service.test_indexer(cfg), "Connected.")
    # Transport exceptions can echo a bare secret stored only in the URL.
    from .support_bundle import known_secrets
    answer["message"] = scrub_text(answer["message"], literals=known_secrets(service))
    return answer


def _retest_metadata(service, arg: str) -> dict:
    from .metadata import PROVIDERS
    cfg = service.store.get_item("metadata_providers", arg)
    spec = PROVIDERS.get(str((cfg or {}).get("type") or "").lower())
    if not cfg or spec is None:
        return refusal("That metadata provider is no longer configured.")
    try:
        info = (spec["lookup"](cfg, "Chrono Trigger", {"platform": "snes"})
                if spec.get("context") else spec["lookup"](cfg, "Chrono Trigger"))
    except Exception as exc:  # noqa: BLE001 - the answer is the exception class
        return refusal(f"The lookup failed ({exc.__class__.__name__}).")
    if getattr(info, "found", False):
        return {"ok": True, "message": "The provider answered; the key works."}
    return refusal("The provider answered but found nothing; check the key.")


def health_task_allowed(service, name: str) -> bool:
    """Health may retry scheduled tasks, but never install code or plugins."""
    if name in HEALTH_TASK_DENIED:
        return False
    if name in {"UpdateCheck", "Decompress", "FailedDownloads"}:
        return True
    return any(row.get("name") == name for row in service.scheduler.status())


def _retry_task(service, arg: str) -> dict:
    """Run a task the way the Tasks page's Run button does.

    That path (`run_command`) gives `UpdateCheck` manual semantics, so a
    retry here can never install an update by itself. Tasks it does not know
    fall back to the scheduler's own run.
    """
    if not health_task_allowed(service, arg):
        return refusal("That task is not available through Health. Use the Tasks or Update page.")
    if arg == "Decompress":
        # The Tasks page only ever previews this one; a real extraction is
        # started by an API call that names its directory.
        result = service.decompress_batch("", delete_originals=False, dry_run=True)
    else:
        result = service.run_command(arg)
    if str(result.get("error", "")).startswith("unknown command"):
        if arg in {"UpdateCheck", "PluginUpdateCheck"}:
            return refusal("The update check is not available through Health.")
        described = service.scheduler.run_now(arg)
        if described is None:
            return refusal("That task does not exist.")
        if described.get("last_error"):
            return refusal(scrub_text(described["last_error"]))
        return {"ok": True, "message": scrub_text(described.get("last_result") or "Done.")}
    if result.get("error") or result.get("ok") is False:
        return refusal(scrub_text(str(result.get("error") or result.get("message")
                                      or "The task did not run.")))
    return {"ok": True, "message": scrub_text(str(result.get("message") or "Done."))}


HANDLERS = {
    "retest-client": _retest_client,
    "retest-library": _retest_library,
    "retest-indexer": _retest_indexer,
    "retest-metadata": _retest_metadata,
    "retry-task": _retry_task,
    "create-backup": create_backup,
    "clear-update-lock": _clear_stale_lock,
    "release-update-lock": _release_update_lock,
}


def repair_activity() -> tuple[bool, bool, bool]:
    """Report ordinary, backup and connection activity independently."""
    return _fix_guard.locked(), _backup_fix_guard.locked(), _connection_fix_guard.locked()


def repair_pending() -> bool:
    return any(repair_activity())


class HealthFixRequests:
    """Issue one-use repair IDs and replay completed attempts for one hour.

    The server owns the issuance clock; unknown or expired IDs can never
    execute a repair. Running requests are never evicted to admit new ones.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._attempts = {}
        self._issued = {}

    def _prune(self, now):
        """Expire unused issues and completed attempts under the same lock."""
        for key, expires in list(self._issued.items()):
            if expires <= now:
                del self._issued[key]
        for key, (_, result, expires) in list(self._attempts.items()):
            if result is not None and expires <= now:
                del self._attempts[key]

    def issue(self):
        """Reserve a random, five-minute ID on this running HTTP service."""
        with self._lock:
            now = time.monotonic()
            self._prune(now)
            if len(self._issued) + len(self._attempts) >= 512:
                return refusal("Too many recent Health repairs. Try again later.", busy=True)
            request_id = uuid.uuid4().hex
            self._issued[request_id] = now + 300
            return {"ok": True, "request_id": request_id}

    def run(self, service, fix_id, *, confirm=False, request_id=None, operation=None):
        operation = operation or apply_fix
        if request_id is None:
            return operation(service, fix_id, confirm=confirm)
        if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
            return refusal("Invalid Health repair request ID.")
        identity = (fix_id, confirm)
        with self._lock:
            now = time.monotonic()
            self._prune(now)
            if request_id in self._attempts:
                previous, result, _ = self._attempts[request_id]
                if previous != identity:
                    return refusal("This Health repair request ID belongs to another action.")
                if result is None:
                    return refusal("A Health repair is already running. Try again when it finishes.", busy=True)
                return dict(result)
            issued_until = self._issued.pop(request_id, None)
            if issued_until is None:
                return refusal("This Health repair request expired. Check again before starting a new action.", request_expired=True)
            self._attempts[request_id] = (identity, None, 0)
        try:
            result = operation(service, fix_id, confirm=confirm)
        except Exception as exc:
            # An escaped exception may follow a state change. Cache the
            # unknown outcome rather than running the operation a second time.
            result = unknown_outcome(exc)
        with self._lock:
            if result.get("busy") is True:
                # The operation guard refused this attempt before execution.
                del self._attempts[request_id]
                if issued_until > time.monotonic():
                    self._issued[request_id] = issued_until
            else:
                self._attempts[request_id] = (identity, dict(result), time.monotonic() + 3600)
        return result


def apply_fix(service, fix_id: str, *, confirm: bool = False) -> dict:
    """Run one fix by id (`kind` or `kind:argument`)."""
    kind, _, arg = str(fix_id or "").partition(":")
    handler = HANDLERS.get(kind)
    if handler is None:
        return refusal("That fix is not one ROMarr offers.")
    # The HTTP client can time out while a repair still runs. Keep potentially
    # conflicting repairs serialized, but allow a local atomic backup to finish
    # even if a task is waiting on a remote library. A backup in progress does
    # not satisfy the destructive repair prerequisite until it is published.
    # Connection probes test saved configuration without writing library files.
    # Never release the mutating task guard while that task is still running.
    guard = (_backup_fix_guard if kind == "create-backup" else
             _connection_fix_guard if kind in CONNECTION_RETESTS else _fix_guard)
    if not guard.acquire(blocking=False):
        return refusal("A Health repair is already running. Try again when it finishes.", busy=True)
    try:
        if kind in DESTRUCTIVE:
            if not confirm:
                return refusal("This repair changes things that cannot be put back "
                               "automatically. Confirm it to continue.",
                               needs_confirmation=True)
            age = backup_age_seconds(service)
            if age is None or age > BACKUP_MAX_AGE_SECONDS:
                return refusal("Make a backup first (less than a day old). Use "
                               "\"Back up settings\" on this page, then confirm again.",
                               needs_backup=True)
        return handler(service, arg)
    except Exception as exc:  # noqa: BLE001 - a fix must answer, not crash the page
        log.warning("health fix %s failed: %s", kind, exc.__class__.__name__)
        return unknown_outcome(exc)
    finally:
        guard.release()
