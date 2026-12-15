"""Bounded, redacted operation diagnostics for the Health page."""
from __future__ import annotations

import hashlib
import logging
import threading
import time

from . import support_bundle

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
MAX_FINDINGS = 12
MAX_COVERAGE = 5


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _valid_report(p):
    return p.get("status") in ("ok", "warning", "error") and isinstance(p.get("findings"), list) and all(
        isinstance(f, dict) and isinstance(f.get("title"), str)
        and f.get("severity") in ("error", "warning", "info")
        and (not f.get("fixes") or isinstance(f["fixes"], list) and all(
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
        raw = f"Health: {summary} | HTTP {code}" + (f" | {reason}" if reason else "")
        # Redact the entire assembled message before it reaches either log sink.
        clean = support_bundle.scrub_text(
            raw, roots=support_bundle.known_roots(self.service),
            literals=support_bundle.known_secrets(self.service))
        clean = " ".join(clean.split())
        # Neutralize control characters and bound the line after redaction.
        clean = "".join(ch if ch.isprintable() else " " for ch in clean)[:2400]
        if dedupe:
            digest = hashlib.sha256(clean.encode("utf-8")).digest()
            key = (path, action if action in ACTIONS else "", code in (401, 403, 429))
            now = time.monotonic()
            with self._lock:
                previous = self._last.get(key)
                if previous and previous[0] == digest and now - previous[1] < REPEAT_SECONDS:
                    return
                self._last[key] = (digest, now)
        log.log(level, "%s | duration_ms=%d", clean, max(0, int(elapsed * 1000)))

    @staticmethod
    def _reason(payload):
        # Only documented diagnostic fields, never request headers or full bodies.
        return next((payload[k] for k in ("message", "error", "detail")
                     if isinstance(payload.get(k), str) and payload[k]), "")

    @staticmethod
    def _coverage(payload):
        rows = []
        seen = set()
        for row in (row for k in ("roots", "coverage_errors") if isinstance(payload.get(k), list)
                    for row in payload[k]):
            if not isinstance(row, dict):
                continue
            reason = row.get("reason") or (row.get("error") if row.get("ok") is False else "")
            if not isinstance(reason, str) or not reason:
                continue
            path = str(row.get("path") or "unknown path")
            pair = (path, reason)
            if pair not in seen:
                seen.add(pair)
                if len(rows) < MAX_COVERAGE:
                    rows.append(f"{path}: {reason}")
        extra = len(seen) - len(rows)
        return "; ".join(rows) + (f"; {extra} additional coverage issue(s)" if extra else "")

    def record(self, path, code, payload=None, *, action="", target="", elapsed=0.0, exception=""):
        """Operational outcomes must never alter the underlying HTTP response."""
        if path not in OPERATIONS:
            return
        try:
            payload = payload if isinstance(payload, dict) else {}
            operation = ACTIONS.get(action, OPERATIONS[path]) if path.endswith("/fix") else OPERATIONS[path]
            level, summary, reason = logging.INFO, f"{operation} completed", ""
            if code >= 400:
                level = logging.ERROR if code >= 500 else logging.WARNING
                summary = f"{operation} failed"
                reason = (f"Unexpected server exception: {exception}" if exception else
                          {401: "Authentication required", 403: "Access denied",
                           429: "Request rate limit reached"}.get(code)
                          or self._reason(payload) or "Request rejected")
            elif path.endswith("/report") and not _valid_report(payload):
                level, summary, reason = logging.ERROR, "Health Check failed", "Invalid health report"
            elif path.endswith("/report"):
                status = payload.get("status")
                findings = [row for row in payload["findings"] if row["severity"] in ("error", "warning")]
                errors = sum(row["severity"] == "error" for row in findings)
                warnings = sum(row["severity"] == "warning" for row in findings)
                summary = f"Health Check completed | checks={_count(payload.get('checks_run'))} errors={errors} warnings={warnings}"
                if status == "error" or errors:
                    level = logging.ERROR
                elif status == "warning" or warnings:
                    level = logging.WARNING
                reason = "; ".join(
                    f"{row.get('severity')}: {row.get('title') or 'Health issue'}"
                    + (f" ({row['detail']})" if isinstance(row.get('detail'), str) and row['detail'] else "")
                    for row in findings[:MAX_FINDINGS])
                if len(findings) > MAX_FINDINGS:
                    reason += f"; {len(findings)-MAX_FINDINGS} additional finding(s)"
            elif path.endswith("/doctor/scan"):
                if payload.get("ok") is not True:
                    level, summary = logging.ERROR, "Library Scan failed"
                    reason = self._reason(payload) or "Library could not be scanned"
                elif not _valid_doctor(payload):
                    level, summary, reason = logging.ERROR, "Library Scan failed", "Invalid library scan response"
                elif payload.get("partial") or payload.get("truncated"):
                    level, summary = logging.WARNING, "Library Scan incomplete"
                    reason = self._coverage(payload)
                    if payload.get("truncated"):
                        reason = "Scan limit reached" + (f"; {reason}" if reason else "")
                issues = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
                broken, empty, duplicates = (_count(issues.get(key)) for key in
                                              ("broken_cues", "empty_files", "duplicate_groups"))
                if level == logging.INFO and (broken or empty or duplicates):
                    level, summary = logging.WARNING, "Library Scan found issues"
                summary += (f" | files_checked={_count(payload.get('files_checked', payload.get('total_files')))}"
                            f" skipped={_count(payload.get('files_skipped'))}"
                            f" directory_errors={_count(payload.get('directory_errors'))}"
                            f" broken_disc_sets={broken} empty_files={empty} duplicate_groups={duplicates}")
                if _nonnegative(payload.get("max_files")):
                    summary += f" | file_limit={payload['max_files']}"
                if payload.get("ok") is not True:
                    coverage = self._coverage(payload)
                    reason = "; ".join(x for x in (reason, coverage) if x)
            elif path.endswith("/upgrades/revisions"):
                if payload.get("ok") is False or payload.get("cache_state") == "unavailable" or payload.get("error"):
                    level, summary = logging.ERROR, "Revision Scan failed"
                    reason = self._reason(payload) or "Library data unavailable"
                elif not _valid_revision(payload):
                    level, summary, reason = logging.ERROR, "Revision Scan failed", "Invalid revision scan response"
                elif payload.get("partial") or payload.get("stale"):
                    level, summary = logging.WARNING, "Revision Scan incomplete"
                    reason = "; ".join(text for yes, text in (
                        (payload.get("partial"), "Some library data is missing"),
                        (payload.get("stale"), "Library data is out of date")) if yes)
                summary += (f" | games_checked={_count(payload.get('scanned'))}"
                            f" potential_upgrades={_count(payload.get('upgradeable_count'))}"
                            f" unclassified={_count(payload.get('unclassified_count'))}")
                if _nonnegative(payload.get("cache_age_seconds")):
                    summary += f" | cache_age_seconds={payload['cache_age_seconds']}"
            elif path.endswith("/fix"):
                if payload.get("ok") is not True:
                    level, summary = logging.WARNING, f"{operation} failed"
                reason = self._reason(payload)
            elif path.endswith("/support-bundle"):
                summary = "Support Bundle prepared"
            # Expected report polling is deduplicated; intentional repairs and scans
            # are logged on each request. Access logs still show every HTTP request.
            if target:
                summary += f" | target={target}"
            self._emit(path, action, code, level, summary, reason, elapsed,
                       path.endswith("/report") or code in (401, 403, 429))
        except Exception as exc:
            try:
                log.warning("Health: %s diagnostic logging unavailable | HTTP %d | exception=%s",
                            OPERATIONS[path], code, type(exc).__name__)
            except Exception:
                # A failed log sink must not replace an operation result.
                pass
