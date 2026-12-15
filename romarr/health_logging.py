"""Bounded, redacted operation diagnostics for the Health page."""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)
OPERATIONS = {
    "/api/v1/health/report": "Health Check",
    "/api/v1/health/fix": "Health Action",
    "/api/v1/doctor/scan": "Library Scan",
    "/api/v1/upgrades/revisions": "Revision Scan",
    "/api/v1/health/support-bundle": "Support Bundle",
}
ACTIONS = {
    "create-backup": "Settings Backup",
    "retest-client": "Download Client Retest",
    "retest-library": "Library Retest",
    "retest-indexer": "Search Source Retest",
    "retest-metadata": "Metadata Provider Retest",
    "retry-task": "Task Retry",
    "clear-update-lock": "Clear Update Lock",
    "release-update-lock": "Release Update Lock",
}
REPEAT_SECONDS = 300


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _valid_report(p):
    return p.get("status") in ("ok", "warning", "error") and isinstance(p.get("findings"), list) and all(
        isinstance(f, dict) and isinstance(f.get("title"), str)
        and f.get("severity") in ("error", "warning", "info")
        and ("fixes" not in f or isinstance(f["fixes"], list) and all(
            isinstance(x, dict) and isinstance(x.get("id"), str) and isinstance(x.get("label"), str)
            for x in f["fixes"])) for f in p["findings"])


def _nonnegative(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _valid_doctor(p):
    arrays = ("roots", "duplicate_groups", "compressible_discs", "broken_cues", "empty_files", "coverage_errors")
    return (_nonnegative(p.get("files_checked", p.get("total_files")))
            and (p.get("summary") is None or isinstance(p["summary"], dict))
            and all(p.get(k) is None or isinstance(p[k], list) for k in arrays)
            and all(isinstance(x, dict) for k in arrays if k != "empty_files" for x in (p.get(k) or []))
            and all(isinstance(x.get("files"), list) for x in (p.get("duplicate_groups") or []))
            and all(x.get("missing_tracks") is None or isinstance(x["missing_tracks"], list)
                    for x in (p.get("broken_cues") or [])))


def _valid_revision(p):
    n, count, rows = p.get("scanned"), p.get("upgradeable_count"), p.get("opportunities")
    return (_nonnegative(n) and _nonnegative(count) and count <= n and isinstance(rows, list)
            and len(rows) == min(count, 500)
            and all(isinstance(row, dict) and isinstance(row.get("title"), str) for row in rows))


class HealthAudit:
    def __init__(self, service):
        self.service = service
        self._lock = threading.Lock()
        self._last = {}

    def target_for(self, fix_id):
        """Use configured display names only, never an untrusted raw ID."""
        kind, _, arg = fix_id.partition(":")
        try:
            buckets = {"retest-client": "download_clients", "retest-indexer": "indexers",
                       "retest-metadata": "metadata_providers"}
            if kind == "retest-indexer" and arg == "prowlarr":
                return "Prowlarr"
            if kind in buckets:
                row = self.service.store.get_item(buckets[kind], arg)
            elif kind == "retest-library":
                row = next((cfg for cfg, _backend in self.service.game_libraries
                            if str(cfg.get("id")) == arg or arg == "default" and cfg.get("is_default")), None)
            elif kind == "retry-task":
                return next((str(job["name"]) for job in self.service.scheduler.status()
                             if job.get("name") == arg), "")
            else:
                return ""
            return str(row.get("name") or row.get("label") or row.get("type") or "") if isinstance(row, dict) else ""
        except Exception:
            return ""

    def _emit(self, path, action, code, level, summary, reason, elapsed, dedupe):
        message = f"Health: {summary} | HTTP {code}" + (f" | {reason}" if reason else "")
        if dedupe:
            key = (path, action if action in ACTIONS else "", code, summary, reason)
            now = time.monotonic()
            with self._lock:
                for expired in [k for k, stamp in self._last.items() if now - stamp >= REPEAT_SECONDS]:
                    del self._last[expired]
                if key in self._last:
                    return
                self._last[key] = now
        log.log(level, "%s | duration_ms=%d", message, max(0, int(elapsed * 1000)))

    def record(self, path, code, payload=None, *, action="", target="", elapsed=0.0, exception=""):
        """Operational outcomes must never alter the underlying HTTP response."""
        if path not in OPERATIONS:
            return
        try:
            payload = payload if isinstance(payload, dict) else {}
            operation = ACTIONS.get(action, OPERATIONS[path]) if path.endswith("/fix") else OPERATIONS[path]
            level, summary, reason = logging.INFO, f"{operation} completed", ""
            if path.endswith("/fix") and payload.get("unknown_outcome") is True:
                level, summary, reason = logging.ERROR, f"{operation} outcome unknown", "Check state before retrying"
            elif code >= 400:
                level = logging.ERROR if code >= 500 else logging.WARNING
                summary = f"{operation} failed"
                reason = (f"Unexpected server exception: {exception}" if exception else
                          {401: "Authentication required", 403: "Access denied",
                           429: "Request rate limit reached"}.get(code, "Request rejected"))
            elif path.endswith("/report") and not _valid_report(payload):
                level, summary, reason = logging.ERROR, "Health Check failed", "Invalid health report"
            elif path.endswith("/report"):
                status = payload.get("status")
                findings = [row for row in payload["findings"] if row["severity"] in ("error", "warning")]
                errors = sum(row["severity"] == "error" for row in findings)
                warnings = sum(row["severity"] == "warning" for row in findings)
                if status == "error" or errors:
                    level, summary = logging.ERROR, "Health Check found errors"
                elif status == "warning" or warnings:
                    level, summary = logging.WARNING, "Health Check found warnings"
            elif path.endswith("/doctor/scan"):
                if payload.get("ok") is not True:
                    level, summary = logging.ERROR, "Library Scan failed"
                    reason = "Library could not be scanned"
                elif not _valid_doctor(payload):
                    level, summary, reason = logging.ERROR, "Library Scan failed", "Invalid library scan response"
                elif payload.get("partial") or payload.get("truncated"):
                    level, summary = logging.WARNING, "Library Scan incomplete"
                    if payload.get("truncated"):
                        reason = "Scan limit reached"
                issues = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
                broken, empty, duplicates = (_count(issues.get(key)) for key in
                                              ("broken_cues", "empty_files", "duplicate_groups"))
                if level == logging.INFO and (broken or empty or duplicates):
                    level, summary = logging.WARNING, "Library Scan found issues"
            elif path.endswith("/upgrades/revisions"):
                if payload.get("ok") is False or payload.get("cache_state") == "unavailable" or payload.get("error"):
                    level, summary = logging.ERROR, "Revision Scan failed"
                    reason = "Library data unavailable"
                elif not _valid_revision(payload):
                    level, summary, reason = logging.ERROR, "Revision Scan failed", "Invalid revision scan response"
                elif payload.get("partial") or payload.get("stale"):
                    level, summary = logging.WARNING, "Revision Scan incomplete"
                    reason = "; ".join(text for yes, text in (
                        (payload.get("partial"), "Some library data is missing"),
                        (payload.get("stale"), "Library data is out of date")) if yes)
            elif path.endswith("/fix"):
                if payload.get("ok") is not True:
                    level, summary = logging.WARNING, f"{operation} failed"
            elif path.endswith("/support-bundle"):
                summary = "Support Bundle prepared"
            # Response values select fixed outcomes. Payload text and counts stay in the UI.
            # Expected report polling is deduplicated; intentional repairs and scans
            # are logged on each request. Access logs still show every HTTP request.
            self._emit(path, action, code, level, summary, reason, elapsed,
                       path.endswith("/report") or code in (401, 403, 429))
        except Exception as exc:
            try:
                log.warning("Health: %s diagnostic logging unavailable | HTTP %d | exception=%s",
                            OPERATIONS[path], code, type(exc).__name__)
            except Exception:
                # A failed log sink must not replace an operation result.
                pass
