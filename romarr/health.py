"""The Health report: what is wrong with this install, in plain language.

Everything here *extends* what ROMarr already measures instead of measuring it
a second time: `status()` and `libraries_status()` for connected services,
`test_indexer()` for search sources, `scheduler.status()` for background jobs,
`hub` for plugins, the queue rows for stalled downloads, `selfupdate` and
`update_safety` for the update path. This module only reads those answers,
decides whether each one is a problem, and attaches an explanation and a fix.

Every finding has the same shape so a page, a script and a support request can
all use it:

    id           stable, e.g. "unreachable:client:abc" (also the dedupe key)
    category     services | credentials | versions | tools | plugins | jobs |
                 queue | disk | permissions | config | update
    severity     error (something is broken) | warning (will bite soon) |
                 info (worth knowing)
    title        one line
    explanation  what is happening and why it matters, with no jargon
    fix          what to do about it
    fixes        zero or more one-click actions (see health_fixes)
    detail       the raw message behind it, scrubbed of credentials

A check that itself fails becomes a finding rather than breaking the report:
the page that explains failures must not be the thing that fails.
"""

from __future__ import annotations

import copy
import errno
import logging
import os
import stat
import re
import shutil
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile

from . import health_fixes as fixes
from . import romm_compat
from .support_bundle import scrub_text

log = logging.getLogger(__name__)

SEVERITIES = ("error", "warning", "info")
_RANK = {name: n for n, name in enumerate(SEVERITIES)}

#: Wall-clock budget for the probes that touch the network. A slow server must
#: show up as "did not answer in time", not as a Health page that never loads.
PROBE_DEADLINE_SECONDS = 25.0
LOW_DISK_ERROR_BYTES = 2 * 1024 ** 3
LOW_DISK_WARNING_BYTES = 10 * 1024 ** 3
#: A job that has not run for this many intervals has stopped being scheduled.
STALL_INTERVALS = 3
GIB = 1024 ** 3

#: Upstream versions ROMarr cannot work with, from what the code relies on.
#: qBittorrent 4.1 introduced the v2 Web API every call here uses.
UPSTREAM_FLOORS = {
    "qBittorrent": ((4, 1, 0), "the v2 Web API ROMarr talks to arrived in 4.1"),
}
_QBIT_VERSION = re.compile(r"qBittorrent v?(\d+(?:\.\d+){1,3})")

_AUTH_WORDS = re.compile(
    r"\b(401|403|unauthori[sz]ed|forbidden|rejected|invalid (?:api )?key|"
    r"bad credentials|wrong password|login failed|sign.?in|authenticat\w*|"
    r"denied|api key)\b", re.I)


def failure_kind(message: str) -> str:
    """`credentials` when the text says a sign-in was refused, else `unreachable`."""
    return "credentials" if _AUTH_WORDS.search(str(message or "")) else "unreachable"


def finding(fid: str, category: str, severity: str, title: str,
            explanation: str, fix: str, *, fixes_: list | tuple = (),
            detail: str = "") -> dict:
    """One finding, in the shared shape."""
    # Every displayed field is scrubbed: a service address typed with
    # credentials in it ends up in an explanation as readily as in a detail.
    return {"id": fid, "category": category, "severity": severity,
            "title": scrub_text(title), "explanation": scrub_text(explanation),
            "fix": scrub_text(fix), "fixes": list(fixes_),
            "detail": scrub_text(detail)}


def action(fid: str, label: str, *, destructive: bool = False,
           confirm: str = "") -> dict:
    """A one-click fix descriptor the page turns into a button."""
    out = {"id": fid, "label": label, "safe": not destructive,
           "destructive": destructive}
    if destructive:
        out["confirm"] = confirm
        out["requires_backup"] = True
    return out


def _retest(kind: str, ident: str) -> dict:
    return action(f"retest-{kind}:{ident}", "Test the connection again")


# --- probes (services and potentially remote storage) ------------------------

def _indexer_probes(service) -> dict:
    """Result of testing Prowlarr and every enabled direct indexer."""
    results = {}
    main = fixes.prowlarr_config(service)
    if main:
        results["prowlarr"] = {**service.test_indexer(main), "tested_name": "Prowlarr", "affected": ""}
    for position, cfg in enumerate(service.store.list_items("indexers"), 1):
        cfg = dict(cfg)
        if cfg.get("enable", True) and cfg.get("url"):
            results[str(cfg.get("id") or cfg.get("name") or cfg.get("url"))] = (
                {**service.test_indexer(cfg), "tested_name": str(cfg.get("name") or cfg.get("type") or "An indexer"),
                 "affected": _affected_label("indexers", position, cfg)})
    return results


def _mdm_local_capability(service, clients) -> dict:
    from . import mdm
    # Each CLI client may have a different configured binary.
    for client in clients:
        info = mdm.availability(getattr(client, "_cli_path", ""),
                                data_dir=getattr(client, "_data_dir", "") or service.store.path.parent)
        if not info.get("available"):
            return {**info, "configured": True}
    return {"configured": True, "available": True}


def _stalled_probe(service) -> list[str]:
    """Titles of grabs past the stall timeout that no client says is alive.

    Same rule the dead-download sweep applies: effective age (time spent
    queued or paused does not count) and the client's own word on whether the
    download is transferring or finished. When a client cannot say, the row is
    given the benefit of the doubt.
    """
    stall = _stall_minutes(service)
    if stall <= 0:
        return []
    now = datetime.now(timezone.utc)
    found = []
    for row in list(service.queue):
        if getattr(row, "state", "") != "grabbed":
            continue
        age = service._row_age_minutes(row, now)
        if age is None or age < stall:
            continue
        try:
            # A detached copy: the liveness check records "waiting in the
            # client's queue" on the row it is given, and a report must not
            # write to (or overwrite the sweep's writes on) the live queue.
            alive = service._download_liveness(copy.copy(row))
        except Exception:  # noqa: BLE001 - cannot tell, so do not accuse
            alive = None
        # Only an explicit "clients answered and it is not there" is a stall;
        # a client that could not be asked says nothing.
        if alive is False:
            found.append(str(getattr(row, "release", "")))
    return found


_inflight_lock = threading.Lock()


def run_probes(service, deadline: float = PROBE_DEADLINE_SECONDS) -> dict:
    """Run service and storage probes side by side under one deadline.

    Daemon threads rather than a pool: a probe stuck on a dead socket must not
    be able to hold the process open at shutdown. A probe that is still
    running from an earlier report keeps its slot, so reloading the page while
    a service hangs does not pile up blocked threads or repeat the call.
    """
    jobs = {
        "clients": service.download_clients,
        "libraries": service.libraries_status,
        "indexers": lambda: _indexer_probes(service),
        "search_context": lambda: _search_context(service),
        "affected_configs": lambda: _affected_configs(service),
        "ggrequestz": service.ggrequestz,
        "queue": lambda: _stalled_probe(service),
        "disk": lambda: _disk_findings(service),
        "storage": lambda: _storage_findings(service),
        "romm_versions": lambda: _romm_versions(service),
    }
    # Independent checks can also touch remote storage, the Hub, or systemd.
    # Start them under the same deadline rather than serializing them after it.
    independent = {"metadata", "tools", "plugins", "jobs", "config", "update", "orphans"}
    for name, check in CHECKS:
        if name in independent:
            jobs[name] = lambda check=check: check(service, {})
    jobs["clamav"] = lambda: service.clamav_status()
    if getattr(service, "retroarch_nci", None):
        jobs["retroarch"] = service.retroarch_nci_status
    if getattr(service, "moonlight", None):
        jobs["moonlight"] = service.moonlight_status
    clients = getattr(service, "clients", []) or []
    if any(getattr(c, "protocol", "") == "browser" for c in clients):
        jobs["browser"] = service.browser_capability
    # Remote-mode MDM uses its API, not a local executable. Its transport
    # health is already checked through download_clients().
    local_mdm = [c for c in clients
                 if type(c).__name__ in {"MdmTorrentClient", "MdmDirectClient"}
                 and getattr(c, "_mode", "cli") != "remote"
                 and getattr(c, "configured", False)]
    if local_mdm:
        jobs["mdm"] = lambda: _mdm_local_capability(service, local_mdm)
    jobs["backup"] = lambda: _backup_state(service)
    end = time.monotonic() + max(0.0, deadline)

    def runner(result, fn):
        try:
            result.update(value=fn())
        except Exception as exc:  # noqa: BLE001 - reported as a finding
            result.update(error=exc.__class__.__name__)

    registry = service.__dict__.setdefault("_health_inflight", {})
    active = {}
    reused = set()
    for name, fn in jobs.items():
        with _inflight_lock:
            thread = registry.get(name)
            if thread is None or not thread.is_alive():
                result: dict = {}
                thread = threading.Thread(target=runner, args=(result, fn), daemon=True,
                                          name=f"health-{name}")
                thread.health_result = result
                registry[name] = thread
                thread.start()
            else:
                reused.add(name)
            active[name] = thread
    for name, thread in active.items():
        if name not in reused:
            thread.join(max(0.0, end - time.monotonic()))
    return {name: dict(thread.health_result) if name not in reused and not thread.is_alive()
            else {"overlapping": True} if name in reused else {"timed_out": True}
            for name, thread in active.items()}


def _value(probes: dict, name: str):
    """The probe's answer, or None when it timed out or raised."""
    return (probes.get(name) or {}).get("value")


def _probe_problem(probes: dict, name: str, label: str) -> list[dict]:
    probe = probes.get(name) or {}
    if probe.get("overlapping"):
        return [finding(
            f"pending-check:{name}", "services", "warning", f"{label} is still being checked",
            "A previous check is still running. Its result may describe different settings.",
            "Check again after the previous check finishes.")]
    if probe.get("timed_out"):
        return [finding(
            f"slow:{name}", "services", "warning", f"{label} took too long to check",
            f"The {label.lower()} check did not finish within the health report time limit.",
            "Check that the drive or share is available, then check again." if name in ("disk", "storage") else "Check the service and its network connection, then check again.")]
    if probe.get("error"):
        return [finding(
            f"check-failed:{name}", "services", "warning", f"{label} could not be checked",
            "ROMarr could not complete this check.",
            "Check again. If it keeps failing, download the support bundle, review it, and share it in the ROMarr Discord.",
            detail=probe["error"])]
    return []


# --- services and credentials ----------------------------------------------

def _service_finding(kind: str, ident: str, name: str, message: str,
                     severity: str = "error", where: str = "") -> dict:
    """The right finding for a service that failed a test."""
    bad = failure_kind(message)
    area = {"client": "Settings → Download Clients", "library": "Settings → Libraries",
            "indexer": "Settings → Indexers"}.get(kind, "Settings")
    if bad == "credentials":
        return finding(
            f"credentials:{kind}:{ident}", "credentials", severity,
            f"{name} refused ROMarr's sign-in",
            f"ROMarr can reach {name}, but the sign-in or access was refused.",
            f"Check the credentials and access permissions under {area}, then test the connection again.",
            fixes_=[_retest(kind, ident)], detail=message)
    return finding(
        f"unreachable:{kind}:{ident}", "services", severity,
        f"{name} is not answering",
        f"ROMarr could not connect to {name}{where}.",
        f"Check that {name} is running and that ROMarr can reach its address under {area}.",
        fixes_=[_retest(kind, ident)], detail=message)


def _check_clients(service, probes) -> list[dict]:
    out = _probe_problem(probes, "clients", "Download clients")
    for row in _value(probes, "clients") or []:
        ident = str(row.get("id") or row.get("name"))
        name = str(row.get("name") or "A download client")
        if not row.get("configured", True):
            continue
        if not row.get("ok"):
            out.append(_service_finding("client", ident, name, str(row.get("detail") or "")))
            continue
        match = _QBIT_VERSION.search(str(row.get("detail") or ""))
        floor = UPSTREAM_FLOORS.get("qBittorrent")
        if match and floor:
            have = tuple(int(p) for p in match.group(1).split("."))
            if have < floor[0]:
                want = ".".join(map(str, floor[0]))
                out.append(finding(
                    f"version:client:{ident}", "versions", "error",
                    f"{name} is too old for ROMarr",
                    f"{name} is running {match.group(1)}. ROMarr requires {want} or newer.",
                    f"Update qBittorrent to {want} or newer, then test the connection again.",
                    fixes_=[_retest("client", ident)]))
    for key, name in (("browser", "Browser downloader"), ("mdm", "Mister Download Manager")):
        out.extend(_probe_problem(probes, key, name))
        capability = _value(probes, key) or {}
        if capability.get("configured") and not capability.get("available"):
            out.append(finding(
                f"capability:{key}", "services", "warning", f"{name} is unavailable",
                "A configured download capability cannot run on its current host.",
                "Review the download client setup and its capability details.",
                detail=str(capability.get("reason") or "")))
    return out


def _check_libraries(service, probes) -> list[dict]:
    out = _probe_problem(probes, "libraries", "Libraries")
    for row in _value(probes, "libraries") or []:
        ident = str(row.get("id") or ("default" if row.get("is_default") else row.get("name")))
        name = str(row.get("name") or row.get("type") or "A library")
        severity = "error" if row.get("catches_rest", row.get("is_default")) else "warning"
        if not row.get("ok"):
            out.append(_service_finding("library", ident, name, "", severity,
                                        f" at {row.get('url') or 'its address'}"))
        elif row.get("readable") is False:
            out.append(_service_finding(
                "library", ident, name, str(row.get("detail") or "cannot read games"),
                severity))
        if not row.get("path_exists", True):
            hint = str(row.get("path_hint") or "")
            out.append(finding(
                f"path-missing:library:{ident}", "config", severity,
                f"The {name} games folder does not exist",
                "ROMarr cannot find the folder it uses to import games.",
                hint or "Check that the drive or share is mounted and the path under Settings → Libraries is correct.",
                detail=str(row.get("path") or "")))
    return out


def _search_context(service) -> dict:
    from . import hub
    configured = service.store.list_items("indexers")
    available = any(cfg.get("enable", True) and cfg.get("url") for cfg in configured)
    main_url = str(service.store.settings.get("_prowlarr_url") or "")
    has_key = bool(getattr(getattr(service.prowlarr, "_config", None), "api_key", ""))
    searchable = hub.searchable_plugins() if not available and not main_url and hub.available() else []
    has_hub = bool(searchable and (service._hub_enabled() or
                                   service._minerva_search_ready(searchable) or
                                   service._repacks_search_ready(searchable)))
    return {"configured": configured, "available": available, "main_url": main_url, "has_key": has_key,
            "has_hub": has_hub, "hub_plugins": bool(searchable)}


def _check_search_sources(service, probes) -> list[dict]:
    out = _probe_problem(probes, "indexers", "Search sources")
    out.extend(_probe_problem(probes, "search_context", "Search configuration"))
    results = _value(probes, "indexers") or {}
    context = _value(probes, "search_context") or {}
    main_url, has_key = context.get("main_url"), context.get("has_key")
    if main_url and not has_key:
        out.append(finding(
            "config:prowlarr-key", "config", "warning", "Prowlarr has an address but no API key",
            "ROMarr needs the Prowlarr API key to search for games.",
            "Copy the API key from Prowlarr (Settings → General) into ROMarr’s Indexers settings."))
    for ident, result in results.items():
        if result.get("ok"):
            continue
        name = str(result.get("tested_name") or ("Prowlarr" if ident == "prowlarr" else "An indexer"))
        issue = _service_finding("indexer", ident, name, str(result.get("message") or ""))
        issue["affected"] = result.get("affected", "")
        out.append(issue)
    if context and _value(probes, "indexers") is not None and not results:
        if not context["available"] and not main_url and not context["has_hub"]:
            out.append(finding(
                "config:no-search-source", "config", "info", "Nothing is set up to search with",
                "ROMarr can import games manually, but it cannot search for downloads without a search source.",
                ("Configure a compatible download client under Settings → Download Clients for the enabled ROM Hub plugins, "
                 "or add an indexer under Settings → Indexers." if context.get("hub_plugins") else
                 "Add Prowlarr or an indexer under Settings → Indexers.")))
    return out


def _check_other_services(service, probes) -> list[dict]:
    out = _probe_problem(probes, "ggrequestz", "GG Requestz")
    gg = _value(probes, "ggrequestz") or {}
    if gg.get("configured") and not gg.get("ok"):
        out.append(finding(
            "unreachable:ggrequestz", "services", "warning", "GG Requestz is not answering",
            "ROMarr could not reach GG Requestz. This check does not test game request delivery.",
            "Check that GG Requestz is running and verify its address under Settings → Connections.", detail=str(gg.get("url") or "")))
    out.extend(_probe_problem(probes, "clamav", "ClamAV"))
    clam = _value(probes, "clamav") or {}
    if clam.get("configured") and not clam.get("ok"):
        out.append(finding(
            "unreachable:clamav", "services", "warning", "The virus scanner is not answering",
            "Downloads waiting for a virus scan cannot be imported until ClamAV responds.",
            "Check that ClamAV is running and verify its address under Settings → General.",
            detail=str(clam.get("problem") or "")))
    for key, name in (("retroarch", "RetroArch"), ("moonlight", "Moonlight host")):
        out.extend(_probe_problem(probes, key, name))
        state = _value(probes, key) or {}
        if state.get("configured") and not state.get("ok"):
            out.append(finding(
                f"unreachable:{key}", "services", "warning", f"{name} is not answering",
                "ROMarr could not reach the configured playback service.",
                "Check its host, port and network connection.",
                detail=str(state.get("problem") or "")))
    return out


def _check_metadata(service, _probes) -> list[dict]:
    from .metadata import PROVIDERS
    out = []
    for cfg in service.store.list_items("metadata_providers"):
        if not cfg.get("enable", True):
            continue
        spec = PROVIDERS.get(str(cfg.get("type") or "").lower())
        ident = str(cfg.get("id") or cfg.get("type"))
        if spec is None:
            out.append(finding(
                f"config:metadata:{ident}", "config", "warning",
                f"Unknown metadata provider \"{cfg.get('type')}\"",
                "ROMarr does not recognize this provider, so it is skipped when looking up game details and cover art.",
                "Remove the unsupported provider under Settings → Metadata."))
            continue
        ready = spec.get("ready")
        if ready and not ready(cfg):
            label = spec.get("label", cfg.get("type"))
            out.append(finding(
                f"credentials:metadata:{ident}", "credentials", "warning",
                f"{label} is switched on but has no credentials",
                f"{label}: {spec.get('needs', 'a required field is empty')}. ROMarr cannot get metadata or cover art from this provider.",
                "Enter the required credentials under Settings → Metadata, or disable the provider if you do not use it.",
                fixes_=[action(f"retest-metadata:{ident}", "Test the provider")]))
    dat_path = service.store.settings.get("dat_path") or getattr(service, "_env", {}).get("DAT_PATH")
    if dat_path:
        dats = service.dats_status()
        if dats.get("loading"):
            out.append(finding(
                "dats:loading", "config", "info", "DATs are loading",
                "Verification may be unavailable until the catalogue finishes loading.",
                "Wait for loading to finish before running verification."))
        elif not dats.get("loaded"):
            out.append(finding(
                "dats:empty", "config", "warning", "No DAT files loaded",
                "A DAT path is configured, but no verification catalogue is loaded.",
                "Check the DAT folder and reload the catalogue."))
    return out


# --- tools -------------------------------------------------------------------

def _tool_path(name: str) -> str:
    """Where a helper program is, or ''. Wrapped so tests can pin the answer."""
    if name == "bsdtar":
        from .app import _archive_tool_path
        return _archive_tool_path()
    return shutil.which(name) or ""


def _check_tools(service, _probes) -> list[dict]:
    out = []
    if not _tool_path("bsdtar"):
        out.append(finding(
            "tool:bsdtar", "tools", "warning", "No archive tool for 7z and RAR downloads",
            "ROMarr could not find its archive tool. Some 7z or RAR downloads may fail to import.",
            "Install libarchive-tools on Linux or check that the Windows tar tool is available."))
    from .library import NESTED_RAR_READER_MISSING, rar_tool
    try:
        rar = rar_tool()
    except Exception:  # noqa: BLE001
        rar = None
    # Optional RAR readers are not findings unless a queued import actually
    # needs one. A successful retry, removed queue row or installed reader
    # clears this finding. Use the explicit importer diagnosis, not filenames.
    if rar is None:
        lacks_bsdtar = not _tool_path("bsdtar")
        blocked = []
        for row in list(service.queue):
            if getattr(row, "state", "") != "import-failed" or getattr(row, "release_fault", False):
                continue
            detail = str(getattr(row, "detail", "") or "")
            if (NESTED_RAR_READER_MISSING in detail
                    or "bsdtar reads one part at a time, so it cannot join them. "
                    "Install 7-Zip with RAR support" in detail
                    or (lacks_bsdtar and "no tool that reads RAR is installed. "
                        "Install libarchive-tools (bsdtar), 7-Zip with RAR support" in detail)):
                blocked.append(detail)
        if blocked:
            out.append(finding(
                "tool:rar-blocked", "tools", "warning", "Archive reader required",
                "One or more RAR downloads could not be imported because a compatible archive reader is missing.",
                "Install 7-Zip with RAR support or unar, restart ROMarr, then retry the failed imports in Queue.",
                detail=blocked[0]))
    from . import compressatorium_plugin
    try:
        configured_compressor = bool(compressatorium_plugin.connection(getattr(service, "_env", {}))[0])
    except Exception:  # noqa: BLE001 - configuration could not be read
        configured_compressor = False
    if not _tool_path("chdman") and not configured_compressor:
        out.append(finding(
            "tool:chdman", "tools", "info", "chdman is not installed",
            "ROMarr needs chdman or the Compressatorium plugin to extract or convert CHD disc images.",
            "Install chdman or configure the Compressatorium plugin if you work with CHD files."))
    return out


# --- plugins -----------------------------------------------------------------

def _check_plugins(service, _probes) -> list[dict]:
    from . import hub
    out = []
    if not hub.available():
        return out
    try:
        confined, why = hub.sandbox_state()
    except Exception:  # noqa: BLE001
        confined, why = True, ""
    if not confined:
        out.append(finding(
            "plugins:unconfined", "plugins", "warning", "Plugins are not confined",
            "Plugins are running without the Hub sandbox, so they have access outside their normal restrictions.",
            "On Linux, install pyseccomp to enable the sandbox. Review installed plugins if the warning remains.", detail=why))
    try:
        catalogue = hub.plugins()
    except Exception as exc:  # noqa: BLE001
        return out + [finding(
            "plugins:unreadable", "plugins", "warning", "The plugin list could not be read",
            "ROMarr could not read the list of installed plugins.",
            "Check again. If it keeps failing, reinstall the Hub from the Plugins page.",
            detail=exc.__class__.__name__)]
    if catalogue.get("error"):
        out.append(finding(
            "plugins:catalogue", "plugins", "warning", "The plugin catalogue is unavailable",
            "ROMarr could not load the plugin catalogue. Plugin installs and updates may not work.",
            "Check that the Hub is installed on the Plugins page, then try again.",
            detail=str(catalogue["error"])))
    for item in catalogue.get("items", []):
        if not item.get("installed"):
            continue
        broken = item.get("error") or item.get("broken")
        if broken:
            slug = str(item.get("slug") or item.get("name"))
            out.append(finding(
                f"plugin:{slug}", "plugins", "warning", f"The plugin \"{slug}\" is broken",
                "The installed plugin reported an error. Features that depend on it may not work.",
                "Open Plugins and update or reinstall the affected plugin. Remove it if you no longer use it.",
                detail=str(broken)))
    return out


# --- background jobs and queue ----------------------------------------------

def _parse_iso(stamp: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _check_jobs(service, _probes) -> list[dict]:
    out = []
    scheduler = service.scheduler
    thread = getattr(scheduler, "_thread", None)
    if thread is not None and not thread.is_alive():
        out.append(finding(
            "jobs:scheduler-dead", "jobs", "error", "Background tasks have stopped",
            "The scheduler stopped. Automatic searches, imports and other scheduled tasks will not run.",
            "Restart ROMarr. If this happens again, download the support bundle, review it, and share it in the ROMarr Discord."))
    now = datetime.now(timezone.utc)
    for job in scheduler.status():
        name = job["name"]
        retry = ([action(f"retry-task:{name}", "Run it now")]
                 if name not in fixes.HEALTH_TASK_DENIED else [])
        if job.get("last_error"):
            out.append(finding(
                f"job-failed:{name}", "jobs", "warning", f"\"{job['label']}\" failed last time",
                "The task did not complete on its last run.",
                "Run the task again. If it fails, check Technical Details for the error." if retry else
                "Review the failure and use the Tasks page to run this update deliberately.",
                fixes_=retry, detail=job["last_error"]))
            continue
        seconds = job.get("interval_seconds") or 0
        ran = _parse_iso(job.get("last_run", ""))
        if seconds > 0 and ran is not None:
            lateness = (now - ran).total_seconds()
            if lateness > max(seconds * STALL_INTERVALS, seconds + 3600):
                out.append(finding(
                    f"job-stalled:{name}", "jobs", "warning",
                    f"\"{job['label']}\" has not run on schedule",
                    f"This task should run every {max(1, seconds // 60)} minutes. It last ran {int(lateness // 3600)} hours ago.",
                    "Run the task again. If it still does not run on schedule, restart ROMarr.", fixes_=retry))
    return out


def _stall_minutes(service) -> int:
    try:
        return int(service.store.settings.get("stalled_timeout_minutes") or 0)
    except (TypeError, ValueError):
        return 0


def _check_queue(service, probes) -> list[dict]:
    out = _probe_problem(probes, "queue", "Download activity")
    stalled = _value(probes, "queue") or []
    failed = sum(1 for item in list(service.queue)
                 if getattr(item, "state", "") == "failed")
    if stalled:
        out.append(finding(
            "queue:stalled", "queue", "warning", f"{len(stalled)} download(s) have stalled",
            "These grabs exceeded the stall timeout during the check, and their clients no longer report them as active or complete.",
            "Retry Downloads checks the whole queue, retires and blocklists failed releases, and looks for eligible replacements.",
            fixes_=[action("retry-task:FailedDownloads", "Retire dead downloads and re-grab")],
            detail=", ".join(stalled[:3])))
    if failed >= 5:
        out.append(finding(
            "queue:failures", "queue", "info", f"{failed} downloads failed",
            "Several downloads failed. There may be a problem with the download client, indexer, or releases.",
            "Check the download clients and review the failed downloads in History."))
    return out


# --- disk, permissions, configuration ---------------------------------------

def _free_bytes(path: Path) -> tuple[int, int] | None:
    """(free, total) for the filesystem holding `path`, or None."""
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return None
    return usage.free, usage.total


def _read_probe(path: Path) -> OSError | None:
    """Check that the current process can enumerate a directory."""
    try:
        with os.scandir(path) as entries:
            next(entries, None)
    except OSError as exc:
        return exc
    return None


def _write_probe(path: Path) -> OSError | None:
    """Check create, write and cleanup using the running process's identity."""
    try:
        # Exclusive, randomly named and automatically deleted on close. OS
        # access bits and NFS ACCESS responses can disagree with real writes.
        with NamedTemporaryFile(prefix=".romarr-health-", dir=path) as probe:
            probe.write(b"\0")
    except OSError as exc:
        return exc
    return None


def _valid_path_mapping(entry) -> bool:
    """Accept only configured nonempty remote and local path strings."""
    from .library import mapping_destination
    return (isinstance(entry, dict) and isinstance(entry.get("remote"), str)
            and bool(entry["remote"].strip().rstrip("/\\"))
            and isinstance(entry.get("local"), str)
            and bool(mapping_destination(entry["local"].strip())))


def _mapped_probe_path(raw, mappings) -> Path:
    """Translate a saved download folder without probing outside its mapped root."""
    from .library import map_remote_path, mapping_destination
    matches = [(entry["remote"].rstrip("/\\"), mapping_destination(entry["local"]))
               for entry in mappings]
    matches = [(remote, local) for remote, local in matches
               if raw == remote or raw.startswith((remote + "/", remote + "\\"))]
    if not matches:
        return map_remote_path(raw, mappings, check=False)
    remote, local = max(matches, key=lambda pair: len(pair[0]))
    rest = raw[len(remote):].lstrip("/\\")
    if ".." in rest.replace("\\", "/").split("/") or PureWindowsPath(rest).drive:
        raise ValueError("Mapped download folder leaves its configured root")
    root = Path(local).resolve()
    target = map_remote_path(raw, mappings, check=False).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Mapped download folder leaves its configured root")
    return target


def _watched_paths(service, *, rejected=None) -> dict[str, Path]:
    """Labelled folders ROMarr must read and write."""
    paths = {"the data folder": Path(service.store.path).parent}
    for n, (cfg, _b) in enumerate(getattr(service, "game_libraries", []) or [], 1):
        try:
            paths[f"library {n}"] = Path(service.library_root(cfg))
        except Exception:  # noqa: BLE001
            continue
    for n, row in enumerate(service.store.list_items("download_clients"), 1):
        if row.get("enable", True) and row.get("save_path"):
            raw = str(row["save_path"])
            # Use the same per-client precedence as imports, including a saved
            # client whose backend could not be built.
            client = next((c for c in getattr(service, "clients", [])
                           if getattr(c, "romarr_id", None) == str(row.get("id") or "")), None)
            if client is None:
                from types import SimpleNamespace
                client = SimpleNamespace(romarr_path_mapping={"remote": row.get("remote_path"),
                                                              "local": row.get("local_path")})
            try:
                remote = str(row.get("remote_path") or "").strip()
                local = str(row.get("local_path") or "").strip()
                if bool(remote) != bool(local):
                    if rejected is not None:
                        rejected.append(n)
                    continue
                mappings = service._path_mappings_for(client, raw)
                valid = [entry for entry in mappings if _valid_path_mapping(entry)]
                global_maps = service.store.settings.get("remote_path_mappings")
                if (len(valid) != len(mappings) or (remote and local and not _valid_path_mapping({"remote": remote, "local": local}))
                        or (global_maps is not None and not isinstance(global_maps, list))):
                    # Do not test an untranslated remote folder when a malformed
                    # mapping could have been intended for it.
                    prefixes = [entry["remote"].rstrip("/\\") for entry in valid]
                    if not any(raw == prefix or raw.startswith((prefix + "/", prefix + "\\")) for prefix in prefixes):
                        if rejected is not None:
                            rejected.append(n)
                        continue
                paths[f"download folder {n}"] = _mapped_probe_path(raw, valid)
            except (OSError, RuntimeError, ValueError):
                # Do not test a rejected destination. Report lack of coverage.
                if rejected is not None:
                    rejected.append(n)
                continue
    extra = service.store.settings.get("decompress_path")
    if extra:
        paths["the decompress folder"] = Path(str(extra))
    return paths


def _disk_findings(service) -> list[dict]:
    """Check filesystem capacity independently of the write operations."""
    out, seen = [], set()
    threshold = LOW_DISK_WARNING_BYTES
    for label, path in _watched_paths(service).items():
        slug = re.sub(r"\W+", "-", label).strip("-")
        usage = _free_bytes(path)
        if usage is not None:
            try:
                device = os.stat(path if path.exists() else path.parent).st_dev
            except OSError:
                device = path
            if device not in seen:
                seen.add(device)
                free, total = usage
                if free < threshold:
                    bad = free < LOW_DISK_ERROR_BYTES
                    out.append(finding(
                        f"disk:{slug}", "disk", "error" if bad else "warning",
                        f"Low disk space for {label}",
                        f"Only {free / GIB:.1f} GB of {total / GIB:.0f} GB is free on the drive used by {label}. Downloads or imports may fail if it fills up.",
                        "Free up space or move the folder to a drive with more space."))
    return out


def _storage_findings(service) -> list[dict]:
    """Check directory reads and writes for the configured folders."""
    out = []
    checked: dict[Path, tuple[OSError | None, OSError | None]] = {}
    rejected = []
    paths = _watched_paths(service, rejected=rejected)
    for n in rejected:
        out.append(finding(
            f"storage:mapping:download-folder-{n}", "config", "warning",
            f"Download folder {n} could not be checked",
            "ROMarr could not safely verify the mapped download folder.",
            "Check the saved download folder and its remote and local paths under Settings → Download Clients and Media Management."))
    for label, path in paths.items():
        slug = re.sub(r"\W+", "-", label).strip("-")
        if path not in checked:
            read_error = _read_probe(path)
            write_error = _write_probe(path)
            checked[path] = (read_error, write_error)
        read_error, error = checked[path]
        if isinstance(read_error, PermissionError):
            out.append(finding(
                f"permission:read:{slug}", "permissions", "error",
                f"ROMarr cannot list files in {label}",
                f"ROMarr does not have permission to list files in {label}.",
                "Give the ROMarr account permission to read and access this folder and its parent folders.",
                detail=str(path)))
        elif read_error is not None and not isinstance(read_error, FileNotFoundError) and error is None:
            out.append(finding(
                f"storage:read-check:{slug}", "disk", "warning",
                f"ROMarr could not verify directory reads in {label}",
                "ROMarr could not open the folder to check its contents.",
                "Check that the folder exists and that the drive or share is mounted.",
                detail=str(path)))
        missing = False
        if isinstance(error, FileNotFoundError) or (isinstance(read_error, FileNotFoundError) and error is not None):
            try:
                path.stat()
            except FileNotFoundError:
                missing = True
            except OSError:
                pass
        if missing:
            issue = finding(
                f"storage:missing:{slug}", "config", "error",
                f"{label.capitalize()} does not exist",
                "ROMarr could not access the configured folder.",
                "Check the path and mount, then create the folder if appropriate.",
                detail=str(path))
            # Keep the exact identity private to probe reconciliation; the
            # displayed detail has already redacted home and UNC paths.
            issue["_storage_path"] = os.path.normcase(os.path.normpath(str(path)))
            out.append(issue)
            continue
        if error is None:
            continue
        detail = str(path)
        if error.strerror:
            detail += f" ({error.strerror})"
        if isinstance(error, PermissionError) or error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            out.append(finding(
                f"permission:{slug}", "permissions", "error",
                f"ROMarr cannot write to {label}",
                f"ROMarr could not create, write, or remove a test file in {label}.",
                "Check that the ROMarr account has write access and that the drive or share is mounted read/write.",
                detail=detail))
        else:
            out.append(finding(
                f"storage:write-check:{slug}", "disk", "warning",
                f"ROMarr could not verify writes to {label}",
                f"ROMarr could not complete a test write in {label}.",
                "Check the folder, available disk space, and the drive or share connection.",
                detail=detail))
    return out


def _check_disk_and_permissions(_service, probes) -> list[dict]:
    """Render the bounded storage check alongside the other health findings."""
    reported_paths = {os.path.normcase(os.path.normpath(str(row["path"])))
                      for row in _value(probes, "libraries") or []
                      if row.get("path") and not row.get("path_exists", True)}
    storage = []
    for issue in _value(probes, "storage") or []:
        clean = dict(issue)
        path = clean.pop("_storage_path", None)
        if issue["id"].startswith("storage:missing:library-") and path in reported_paths:
            continue
        storage.append(clean)
    return (_probe_problem(probes, "disk", "Free disk space") + (_value(probes, "disk") or [])
            + _probe_problem(probes, "storage", "Storage folders") + storage)


_URL = re.compile(r"^https?://[^\s/]+", re.I)


def _check_config(service, _probes) -> list[dict]:
    out = []
    for key, label in (("download_clients", "download client"), ("indexers", "indexer"),
                       ("libraries", "library")):
        ids = []
        for i, cfg in enumerate(service.store.list_items(key), 1):
            ident = str(cfg.get("id") or cfg.get("name") or "")
            ids.append(ident)
            url = str(cfg.get("url") or "").strip()
            if cfg.get("enable", True) and url and not _URL.match(url):
                issue = finding(
                    f"config:url:{key}:{ident}", "config", "error",
                    f"A {label} has an address that is not a web address",
                    f"The address {scrub_text(url)} must start with http:// or https:// and include a host.",
                    f"Correct the address under Settings → { {'download_clients': 'Download Clients', 'indexers': 'Indexers', 'libraries': 'Libraries'}[key]}.")
                issue["affected"] = _affected_label(key, i, cfg)
                out.append(issue)
        dup = {i for i in ids if i and ids.count(i) > 1}
        for ident in sorted(dup):
            out.append(finding(
                f"config:duplicate:{key}:{ident}", "config", "warning",
                f"Two {label}s share the same id",
                "Two entries share an ID, so saving one can overwrite the other.",
                f"Review both {label} entries. Remove the duplicate and add it again if needed."))
    # Only check enabled scanners. Never upload, hash or scan a real file as a
    # side effect of fetching the health report.
    from . import scanners
    settings = service.store.settings
    mappings = settings.get("remote_path_mappings")
    if mappings is not None and (not isinstance(mappings, list) or any(not _valid_path_mapping(entry) for entry in mappings)):
        out.append(finding(
            "config:remote-path-mappings", "config", "warning", "Invalid remote path mappings",
            "One or more remote path mappings could not be used to check download folders.",
            "Review the remote and local paths under Settings → Media Management."))
    env = getattr(service, "_env", {})
    scanner_problems = (
        ("defender", "Microsoft Defender", settings.get("scanner_defender_enabled")
         and not scanners.defender_path(), "Microsoft Defender is unavailable on this host."),
        ("mwm", "MWM", settings.get("scanner_mwm_enabled")
         and scanners.mwm_configuration_problem(settings, env), "Review the MWM URL and token."),
        ("virustotal", "VirusTotal", settings.get("scanner_vt_enabled")
         and not env.get("ROMARR_VIRUSTOTAL_API_KEY"), "Configure the VirusTotal API key."),
    )
    for key, label, problem, remedy in scanner_problems:
        if problem:
            out.append(finding(
                f"scanner:{key}", "config", "warning", f"{label} configuration is incomplete",
                "Downloads wait for a verdict from every enabled malware scanner.",
                remedy))
    if _stall_minutes(service) < 0:
        out.append(finding(
            "config:stall-timeout", "config", "warning", "The stalled-download timeout is negative",
            "A negative timeout disables automatic cleanup of stalled downloads.",
            "Set the timeout to a positive number of minutes under Settings → Media Management."))
    return out


# --- update path --------------------------------------------------------------

def _check_update_path(service, _probes) -> list[dict]:
    from . import selfupdate, update_safety
    out = []
    env = selfupdate.detect()
    if env.kind == "none":
        out.append(finding(
            "update:unknown-install", "update", "info", "ROMarr cannot tell how it was installed",
            f"{env.detail}. ROMarr can check for new versions, but cannot install them from the Update page.",
            "Update ROMarr using the method you originally installed it with."))
        return out
    if env.kind != "git":
        return out
    missing = [t for t in ("git", "systemctl", "systemd-run") if not shutil.which(t)]
    if missing:
        out.append(finding(
            "update:tools", "update", "warning", "In-app updates are not possible here",
            f"The following tools are missing: {', '.join(missing)}. ROMarr cannot install updates from the Update page.",
            "Install the missing tools or update ROMarr manually."))
    lock = fixes.update_lock_dir(service, env)
    state = fixes.inspect_update_lock(lock)
    kind = state["state"]
    if kind == "stale":
        out.append(finding(
            "update:stale-lock", "update", "error", "A stuck update lock is blocking updates",
            "A previous update left an empty lock behind. No update is running, but new updates are blocked.",
            "Clear the stale lock to allow updates again.",
            fixes_=[action("clear-update-lock", "Clear the stale lock")]))
    elif kind == "recovery":
        out.append(finding(
            "update:needs-recovery", "update", "error", "A failed update needs a look",
            "The previous update did not finish. ROMarr is blocking further updates until the installation is checked.",
            "Review the log on the Update page. If the installation is healthy, back up your settings before releasing the lock.",
            fixes_=[action("create-backup", "Back up settings"),
                    action("release-update-lock", "Release the lock",
                           destructive=True,
                           confirm="Release the update lock after a failed update? "
                                   "Only do this once you have read the update log.")],
            detail=str(state.get("reason") or "")))
    if kind == "unknown":
        out.append(finding(
            "update:lock-unknown", "update", "warning", "ROMarr cannot tell whether an update is running",
            "ROMarr found an update lock but could not confirm whether its update service is still running. The lock has not been changed.",
            "Check the update service on the host, then run the health check again."))
    try:
        text = update_safety.read_log(env, 40)
    except Exception:  # noqa: BLE001
        text = ""
    if "RECOVERY REQUIRED" in text and kind != "recovery":
        out.append(finding(
            "update:last-failed", "update", "warning", "The last update did not finish cleanly",
            "The last update log reports that recovery was required. ROMarr may still be running the old version or a partially restored version.",
            "Review the log on the Update page before trying another update."))
    return out


# --- orphaned folders ---------------------------------------------------------

# Names every OS, NAS and sync tool drops into a share; never a platform.
_SYSTEM_DIRS = {"lost+found", "$recycle.bin", "system volume information",
                "#recycle", "#snapshot", "@eadir", "@recycle", "@tmp", ".trash",
                "recycle bin", "bios", "saves", "states", "screenshots"}
ORPHAN_LIST_LIMIT = 10
ORPHAN_SCAN_LIMIT = 2000
STALE_STAGING_SECONDS = 6 * 3600


def _known_platform_folders(service, cfg: dict) -> set[str]:
    """Folder names in a library root that ROMarr maps to a platform."""
    from .platforms import PLATFORMS, romm_fs_slug
    names = set()
    for plat in PLATFORMS:
        names.add(plat.slug.lower())
        names.add(romm_fs_slug(plat.slug).lower())
    try:
        custom = service.platform_folders(cfg) or {}
    except Exception:  # noqa: BLE001 - a broken override must not hide the rest
        custom = {}
    names.update(str(v).strip().strip("/").lower() for v in custom.values() if v)
    return names


def _listing(path: Path, limit: int) -> list[os.DirEntry]:
    """Up to `limit` directory entries, or none when the folder cannot be read."""
    out = []
    try:
        with os.scandir(path) as it:
            for entry in it:
                out.append(entry)
                if len(out) >= limit:
                    break
    except OSError:
        return []
    return out


def orphan_folders(service, *, now: float | None = None) -> dict:
    """Folders in the libraries that nothing in ROMarr owns.

    Two kinds, bounded to two directory levels. Discovery is read-only:
    the importer cleans up the staging directory it owns, while Health
    reports stale stages without removing them or inferring publication:

    * `unmapped`: a top-level folder of a library that names no platform,
      neither by slug, RomM folder name, platform name or alias, nor by a
      `platform_folders` override. Games in it are never scanned, matched or
      upgraded, and RomM shows them under an unknown platform or not at all.
    * `staging`: an import's private `.romarr-import-*` folder left behind in a
      platform folder by a crash or a killed container, older than six hours.
      Its contents and publication state require inspection.
    """
    from .platforms import resolve
    now = time.time() if now is None else now
    unmapped: list[dict] = []
    staging: list[dict] = []
    # Stages a repack unpack still owns: running, finished and waiting for a
    # sweep, or being scanned and imported by one. Those are not interrupted
    # imports.
    owned = getattr(service, "_unpack_owned_stages", None)
    live = owned() if callable(owned) else set()
    for cfg, _backend in getattr(service, "game_libraries", []) or []:
        try:
            root = Path(service.library_root(cfg))
        except Exception:  # noqa: BLE001
            continue
        if not root.is_dir():
            continue
        known = _known_platform_folders(service, cfg)
        for entry in _listing(root, ORPHAN_SCAN_LIMIT):
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name = entry.name
            low = name.lower()
            if low.startswith(".") or low in _SYSTEM_DIRS:
                continue
            if low in known or resolve(name) is not None:
                for sub in (Path(entry.path), Path(entry.path) / "roms"):
                    try:
                        if sub.is_symlink() or not sub.resolve().is_relative_to(root.resolve()):
                            continue
                    except (OSError, RuntimeError):
                        continue
                    for child in _listing(sub, ORPHAN_SCAN_LIMIT):
                        if not child.name.startswith(".romarr-import-"):
                            continue
                        if str(Path(child.path)) in live:
                            continue  # a repack unpack still owns it
                        try:
                            if not child.is_dir(follow_symlinks=False):
                                continue
                            stage_stat = Path(child.path).lstat()
                            if (not stat.S_ISDIR(stage_stat.st_mode)
                                    or getattr(stage_stat, "st_file_attributes", 0) & 0x400):
                                continue
                            age = now - stage_stat.st_mtime
                        except OSError:
                            continue
                        if age < STALE_STAGING_SECONDS:
                            continue
                        # An inactive folder may contain real payloads whose names
                        # resemble release placeholders. Neither the name nor age
                        # proves publication, even with exclusive deletion handles.
                        # Health is read-only for orphan stages on every platform.
                        from .library import staging_is_active, staging_residue_kind
                        if staging_is_active(stage_stat):
                            continue
                        kind = staging_residue_kind(Path(child.path), stage_stat)
                        if callable(owned) and str(Path(child.path)) in owned():
                            continue
                        staging.append({"path": str(Path(child.path)),
                                        "hours": int(age // 3600),
                                        "released": kind == "release", "empty": kind == "empty",
                                        "inspection_failed": kind == "unknown"})
                continue
            unmapped.append({"path": str(Path(entry.path)), "name": name})
    unmapped.sort(key=lambda r: r["path"].lower())
    staging.sort(key=lambda r: r["path"].lower())
    return {"unmapped": unmapped, "staging": staging}


def _check_orphans(service, _probes) -> list[dict]:
    """Report unmapped library folders and abandoned import staging folders."""
    found = orphan_folders(service)
    out = []
    unmapped = found["unmapped"]
    staging = [row for row in found["staging"] if not row.get("released") and not row.get("empty")
               and not row.get("inspection_failed")]
    unknown = [row for row in found["staging"] if row.get("inspection_failed")]
    if unknown:
        out.append(finding(
            "orphans:unknown-staging", "disk", "warning", "Import folders could not be inspected",
            "ROMarr could not check the contents or confirm whether these imports finished.",
            "Check access, the import outcome and the folder contents before removing anything.",
            detail="\n".join(row["path"] for row in unknown[:ORPHAN_LIST_LIMIT])))
    empty = [row for row in found["staging"] if row.get("empty")]
    released = [row for row in found["staging"] if row.get("released")]
    if released:
        out.append(finding(
            "orphans:released-staging", "disk", "info", "Import cleanup may be pending",
            "The files look like filesystem release placeholders, but ROMarr cannot confirm that the import finished.",
            "Check that the games were imported and allow the filesystem to release the files before removing anything.",
            detail="\n".join(row["path"] for row in released[:ORPHAN_LIST_LIMIT])))
    if unmapped:
        shown = unmapped[:ORPHAN_LIST_LIMIT]
        more = len(unmapped) - len(shown)
        detail = "\n".join(r["path"] for r in shown) + (f"\n... and {more} more" if more else "")
        out.append(finding(
            "orphans:unmapped", "libraries", "warning",
            f"{len(unmapped)} library folder{'s' if len(unmapped) != 1 else ''} "
            "match no platform",
            "These folders do not match a platform ROMarr recognizes. Games in them may not appear in scans, upgrades, or RomM.",
            "Rename the folders to match their platforms, or map them under Platform Folder Overrides in Settings → Media Management.",
            detail=detail))
    if empty:
        out.append(finding(
            "orphans:empty-staging", "disk", "info", "Empty import folders remain",
            "These temporary folders are empty. ROMarr cannot tell whether the import finished or stopped before writing files.",
            "Check that no import is running before removing the listed empty folders.",
            detail="\n".join(row["path"] for row in empty[:ORPHAN_LIST_LIMIT])))
    if staging:
        shown = staging[:ORPHAN_LIST_LIMIT]
        more = len(staging) - len(shown)
        detail = "\n".join(f"{r['path']} ({r['hours']} h old)" for r in shown) + (
            f"\n... and {more} more" if more else "")
        out.append(finding(
            "orphans:staging", "disk", "warning",
            "Temporary import files remain",
            "Temporary files remain from an import. ROMarr cannot confirm that the import finished.",
            "Check that no import is running and the games are safely in the library before removing temporary files.",
            detail=detail))
    return out


def _romm_versions(service) -> list[dict]:
    """The version each connected RomM library reports, one unauthenticated call each."""
    out = []
    captured = list(getattr(service, "game_libraries", []) or [])
    for cfg, backend in captured:
        ask = getattr(backend, "server_version", None)
        if not callable(ask):
            continue  # not a RomM library
        name = cfg.get("name") or getattr(backend, "name", "") or "RomM"
        # Saved settings positions are applied by _annotate_affected_instances.
        out.append({"id": str(cfg.get("id") or name), "name": name, "version": ask()})
    return out


def _check_romm_version(_service, probes) -> list[dict]:
    """Say when a RomM library runs a release ROMarr was not proved against.

    RomM ships alpha, beta and stable builds often; the romm-compat workflow
    tests each one and records the results in romarr/romm_compat.json.
    """
    out = _probe_problem(probes, "romm_versions", "RomM versions")
    for row in _value(probes, "romm_versions") or []:
        seen = romm_compat.assess(row.get("version") or "")
        version, name, ident = seen["version"], row["name"], row["id"]
        status = seen["status"]
        if status == "too_old":
            out.append(finding(
                f"romm-version:{ident}", "services", "warning",
                f"{name} runs RomM {version}, older than ROMarr supports",
                f"ROMarr requires RomM {seen['minimum']} or newer. This older version may not pick up newly imported games until its next scheduled scan.",
                f"Update RomM to {seen['tested_stable'] or seen['minimum']} or newer.",
                detail=version))
        elif status == "broken":
            out.append(finding(
                f"romm-version:{ident}", "services", "warning",
                f"RomM {version} is known to break part of ROMarr",
                f"ROMarr’s compatibility checks failed with RomM {version}. Some features that use {name} may not work.",
                f"Use RomM {seen['tested_stable']} if available, or update ROMarr when it supports this version.",
                detail=version))
        elif status in ("newer", "prerelease"):
            kind = "a pre-release" if status == "prerelease" else "a newer release"
            out.append(finding(
                f"romm-version:{ident}", "services", "info",
                f"{name} runs RomM {version}, not yet tested with ROMarr",
                f"RomM {version} is {kind} ROMarr has not tested yet. The last tested stable version is {seen['tested_stable'] or 'unknown'}.",
                "No action is needed unless you run into a RomM-related issue.",
                detail=version))
    return out


CHECKS = (
    ("clients", _check_clients), ("libraries", _check_libraries),
    ("search", _check_search_sources), ("services", _check_other_services),
    ("metadata", _check_metadata), ("tools", _check_tools),
    ("plugins", _check_plugins), ("jobs", _check_jobs), ("queue", _check_queue),
    ("disk", _check_disk_and_permissions), ("config", _check_config),
    ("update", _check_update_path), ("orphans", _check_orphans),
    ("romm", _check_romm_version),
)


_AFFECTED_LABELS = {"download_clients": "Download Client", "indexers": "Indexer",
                    "libraries": "Library", "metadata_providers": "Metadata Provider"}


def _affected_label(key, position, cfg):
    name = str(cfg.get("name") or cfg.get("type") or "").strip()
    return scrub_text(f"{_AFFECTED_LABELS[key]} {position}" + (f": {name}" if name else ""))


def _affected_configs(service):
    result = {}
    for key in _AFFECTED_LABELS:
        try:
            result[key] = [cfg for cfg in service.store.list_items(key) if isinstance(cfg, dict)]
        except Exception:  # noqa: BLE001 - optional labels must not hide findings
            result[key] = []
    return result


def _annotate_affected_instances(cache, findings: list[dict]) -> None:
    """Identify ambiguous configured instances by name and settings position.

    Never derive labels from opaque IDs or URLs. The original finding ID and
    repair target remain authoritative. Config errors always show the entry;
    other findings show a label only if the instance could be ambiguous.
    """
    labels = _AFFECTED_LABELS

    def configured(key):
        return cache.get(key, [])

    def name(cfg):
        return str(cfg.get("name") or cfg.get("type") or "").strip()

    for finding_ in findings:
        if "affected" in finding_:
            continue
        fid = str(finding_.get("id") or "")
        parts = fid.split(":", 3)
        key = ident = ""
        force = False
        if len(parts) == 4 and parts[0] == "config" and parts[1] in ("url", "duplicate"):
            key, ident = parts[2], parts[3]
            force = True
        elif len(parts) >= 3 and parts[0] in ("credentials", "unreachable", "version", "path-missing"):
            key = {"client": "download_clients", "indexer": "indexers",
                   "library": "libraries", "metadata": "metadata_providers"}.get(parts[1], "")
            ident = fid.split(":", 2)[2]
        elif fid.startswith("romm-version:"):
            key, ident = "libraries", fid.split(":", 1)[1]
            force = len(configured(key)) > 1
        elif fid.startswith("config:metadata:"):
            key, ident = "metadata_providers", fid.split(":", 2)[2]
            force = True
        if key not in labels or not ident:
            continue
        entries = configured(key)
        matched = [(i, c) for i, c in enumerate(entries, 1)
                   if str(c.get("id") or c.get("name") or "") == ident]
        if not matched:
            continue
        ambiguous = len(matched) > 1 or any(
            sum(name(c).casefold() == name(match).casefold() for c in entries) > 1
            for _, match in matched)
        if not force and not ambiguous:
            continue
        descriptions = []
        for i, cfg in matched:
            descriptions.append(_affected_label(key, i, cfg))
        finding_["affected"] = scrub_text("; ".join(descriptions))


def build_report(service, *, deadline: float = PROBE_DEADLINE_SECONDS) -> dict:
    """Run every check and return the report."""
    started = time.monotonic()
    probes = run_probes(service, deadline)
    found: list[dict] = []
    for name, check in CHECKS:
        try:
            if name in probes and name in {"metadata", "tools", "plugins", "jobs", "config", "update", "orphans"}:
                found.extend(_probe_problem(probes, name, name.capitalize()))
                found.extend(_value(probes, name) or [])
            else:
                found.extend(check(service, probes))
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the rest
            log.warning("health check %s failed: %s", name, exc.__class__.__name__)
            found.append(finding(
                f"check-failed:{name}", "config", "warning", f"The {name} check could not run",
                "ROMarr could not complete this health check, so the result for this area is unknown.",
                "Check again. If it keeps failing, download the support bundle, review it, and share it in the ROMarr Discord.", detail=exc.__class__.__name__))
    found.extend(_probe_problem(probes, "backup", "Settings backup"))
    _annotate_affected_instances(_value(probes, "affected_configs") or {}, found)
    found.sort(key=lambda f: (_RANK[f["severity"]], f["category"], f["id"]))
    counts = {s: sum(1 for f in found if f["severity"] == s) for s in SEVERITIES}
    status = "error" if counts["error"] else "warning" if counts["warning"] else "ok"
    from .version import VERSION
    ordinary_pending, backup_pending, connection_pending = fixes.repair_activity()
    return {
        "status": status,
        "summary": _summary(status, counts),
        "counts": counts,
        "findings": found,
        "checks_run": len(CHECKS),
        "repair_pending": ordinary_pending or backup_pending or connection_pending,
        "nonbackup_repair_pending": ordinary_pending or connection_pending,
        "ordinary_repair_pending": ordinary_pending,
        "connection_pending": connection_pending,
        "backup_pending": backup_pending,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "took_seconds": round(time.monotonic() - started, 2),
        "version": VERSION,
        "python": sys.version.split()[0],
        "backup": _value(probes, "backup") or {"exists": None, "age_seconds": None, "fresh": False},
    }


def _backup_state(service) -> dict:
    age, observed, saved_at, order = fixes.backup_age_observation(service, include_order=True)
    observed_at = datetime.fromtimestamp(observed, timezone.utc).isoformat(timespec="milliseconds")
    return {"exists": age is not None,
            "observed_at": observed_at,
            "observed_timestamp": observed, "backup_order": order,
            "age_seconds": None if age is None else int(age),
            "saved_at": saved_at,
            "fresh": age is not None and age <= fixes.BACKUP_MAX_AGE_SECONDS}


def _summary(status: str, counts: dict) -> str:
    if status == "ok":
        return "Everything ROMarr can check looks healthy."
    parts = []
    if counts["error"]:
        parts.append(f"{counts['error']} problem{'s' if counts['error'] != 1 else ''} to fix")
    if counts["warning"]:
        parts.append(f"{counts['warning']} warning{'s' if counts['warning'] != 1 else ''}")
    if counts["info"]:
        parts.append(f"{counts['info']} note{'s' if counts['info'] != 1 else ''}")
    return ", ".join(parts) + "."


apply_fix = fixes.apply_fix
