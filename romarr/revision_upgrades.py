"""Automatic ROM Revision & Quality Upgrade Engine (pure *arr quality cutoffs for games).

Parses No-Intro and Redump release tags (`Proto`, `Beta`, `Demo`, `Sample`,
`Rev A`/`Rev 1`/`Rev 2`, `v1.0`/`v1.1`, bad-dump `[b]`) to rank releases
deterministically and identify owned non-retail candidates. Availability is not checked.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Iterable, Mapping

# Higher tier number = better release quality
TIER_BAD_DUMP = 10
TIER_SAMPLE_DEMO = 20
TIER_PROTO = 30
TIER_BETA = 40
TIER_UNLICENSED = 50
TIER_RETAIL = 100

_BAD_RE = re.compile(r"\[b\d*\]|\(bad\b", re.IGNORECASE)
_DEMO_RE = re.compile(r"\((?:demo|sample|kiosk|promo|trial)\b[^)]*\)", re.IGNORECASE)
_PROTO_RE = re.compile(r"\((?:proto(?:type)?|debug)\b[^)]*\)", re.IGNORECASE)
_BETA_RE = re.compile(r"\((?:beta|alpha|prerelease)\b[^)]*\)", re.IGNORECASE)
_UNL_RE = re.compile(r"\((?:unl|unlicensed|pirate)\)", re.IGNORECASE)
_REV_NUM_RE = re.compile(r"\(rev\s*(\d+)\)", re.IGNORECASE)
_REV_ALPHA_RE = re.compile(r"\(rev\s*([a-z])\)", re.IGNORECASE)
_VER_RE = re.compile(r"\(v(\d+)(?:\.(\d+))?(?:\.(\d+))?\)", re.IGNORECASE)


@dataclass(frozen=True)
class ReleaseQuality:
    title: str
    base_title: str
    tier: int
    tier_label: str
    revision: tuple[int, ...]
    revision_label: str

    def rank_key(self) -> tuple[int, tuple[int, ...]]:
        return (self.tier, self.revision)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "base_title": self.base_title,
            "tier": self.tier,
            "tier_label": self.tier_label,
            "revision": list(self.revision),
            "revision_label": self.revision_label,
        }


def normalize_base_title(name: str) -> str:
    """Strip extension and parenthetical/bracket tags in linear O(n) time.

    A parenthetical before the region group is part of the title and is
    kept, using the same rule as `dat.base_title`, so Library Doctor and
    Collections agree on what one game is (#509).
    """
    from .dat import title_end
    raw = str(name or "").strip()[:512]
    dot = raw.rfind(".")
    stem = raw[:dot] if (dot > 0 and 1 <= len(raw) - dot - 1 <= 5 and raw[dot + 1:].isalnum()) else raw
    end = title_end(stem)
    prefix = ""
    if end > 0:
        prefix, stem = " ".join(stem[:end].split()).lower(), stem[end:]
    out: list[str] = []
    depth = 0
    for ch in stem:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            out.append(ch)
    rest = " ".join("".join(out).split()).lower()
    return " ".join(part for part in (prefix, rest) if part)


def classify_release(name: str) -> ReleaseQuality:
    """Classify a ROM filename/title into its quality tier and revision tuple."""
    raw = str(name or "").strip()
    base = normalize_base_title(raw)

    if _BAD_RE.search(raw):
        tier, label = TIER_BAD_DUMP, "bad-dump"
    elif _DEMO_RE.search(raw):
        tier, label = TIER_SAMPLE_DEMO, "demo"
    elif _PROTO_RE.search(raw):
        tier, label = TIER_PROTO, "prototype"
    elif _BETA_RE.search(raw):
        tier, label = TIER_BETA, "beta"
    elif _UNL_RE.search(raw):
        tier, label = TIER_UNLICENSED, "unlicensed"
    else:
        tier, label = TIER_RETAIL, "retail"

    rev: tuple[int, ...] = (0,)
    rev_label = "original"
    m_num = _REV_NUM_RE.search(raw)
    m_alpha = _REV_ALPHA_RE.search(raw)
    m_ver = _VER_RE.search(raw)
    if m_num:
        n = int(m_num.group(1))
        rev = (n,)
        rev_label = f"Rev {n}"
    elif m_alpha:
        ch = m_alpha.group(1).upper()
        rev = (ord(ch) - ord("A") + 1,)
        rev_label = f"Rev {ch}"
    elif m_ver:
        parts = [int(p) for p in m_ver.groups() if p is not None]
        while len(parts) > 1 and parts[-1] == 0:
            parts.pop()
        rev = tuple(parts)
        rev_label = "v" + ".".join(str(x) for x in parts)

    return ReleaseQuality(
        title=raw,
        base_title=base,
        tier=tier,
        tier_label=label,
        revision=rev,
        revision_label=rev_label,
    )


def compare_upgrade(current_name: str, candidate_name: str) -> dict:
    """Return whether `candidate_name` is a strict quality/revision upgrade over `current_name`."""
    cur = classify_release(current_name)
    cand = classify_release(candidate_name)
    is_upgrade = cand.rank_key() > cur.rank_key()
    reasons: list[str] = []
    if cand.tier > cur.tier:
        reasons.append(f"tier upgrade: {cur.tier_label} -> {cand.tier_label}")
    elif cand.tier == cur.tier and cand.revision > cur.revision:
        reasons.append(f"newer revision: {cur.revision_label} -> {cand.revision_label}")
    return {
        "upgrade": is_upgrade,
        "reasons": reasons,
        "current": cur.to_dict(),
        "candidate": cand.to_dict(),
    }


def scan_upgrade_candidates(games: Iterable[Mapping[str, object]]) -> dict:
    """Report owned non-retail releases as candidates, without searching for replacements."""
    opportunities: list[dict] = []
    by_tier: dict[str, int] = {}
    total = 0

    for g in games:
        title = str(g.get("file_name") or g.get("name") or g.get("title") or "").strip()
        if not title:
            continue
        total += 1
        q = classify_release(title)
        by_tier[q.tier_label] = by_tier.get(q.tier_label, 0) + 1
        if q.tier < TIER_RETAIL:
            opportunities.append({
                "id": str(g.get("id") or ""),
                "title": str(g.get("name") or title),
                "file_name": title,
                "platform": str(g.get("platform") or ""),
                "current_tier": q.tier_label,
                "current_revision": q.revision_label,
                "target_tier": "retail",
                "reason": f"Owned copy is {q.tier_label}; monitor for verified retail release",
            })

    return {
        "scanned": total,
        "upgradeable_count": len(opportunities),
        "tier_breakdown": by_tier,
        "opportunities": opportunities[:500],
    }


def scan_cached_library(service) -> dict:
    """Classify the cached shelf with explicit freshness and coverage metadata."""
    from contextlib import nullcontext
    with getattr(service, "_library_snapshot_lock", nullcontext()):
        cache = getattr(service, "_library_cache", None)
        partial = getattr(service, "_library_partial", True)
    if not cache or cache[0] is None:
        return {"ok": False, "cache_state": "unavailable", "scanned": 0,
                "upgradeable_count": 0, "opportunities": [],
                "error": "The library catalogue is not available yet."}
    games, observed, error = cache
    age = max(0, int(time.monotonic() - observed))
    partial = bool(partial or error)
    stale = age >= getattr(service, "FULL_REFRESH_TTL", 6 * 3600)
    rows = []
    unknown = 0
    for game in games:
        filename = getattr(game, "file_name", "")
        if not str(filename or "").strip():
            unknown += 1
            continue
        rows.append({"id": getattr(game, "id", ""), "name": getattr(game, "name", ""),
                     "file_name": filename, "platform": getattr(game, "platform", "")})
    result = scan_upgrade_candidates(rows)
    # If a concurrent refresh replaced this snapshot, the result still describes
    # the snapshot we read, not the newly published catalogue.
    changed = getattr(service, "_library_cache", None) is not cache
    return {**result, "ok": True,
            "cache_state": "partial" if partial or unknown or changed else "stale" if stale else "current",
            "cache_age_seconds": age, "partial": partial or unknown > 0 or changed,
            "stale": stale, "snapshot_replaced": changed, "catalogue_partial": partial,
            "unclassified_count": unknown, "catalogue_count": len(games),
            "availability_checked": False}

def _revision_identity(name: str) -> str:
    """Conservative like-for-like key; keep region, language, disc and variant tags."""
    title = re.split(r"[\\/]", str(name or ""))[-1].strip()
    from .platforms import all_extensions
    extensions = all_extensions() | {".zip", ".7z", ".rar", ".bin", ".img", ".rom"}
    while True:
        stem, dot, extension = title.rpartition(".")
        if not dot or ("." + extension.casefold()) not in extensions:
            break
        title = stem
    for pattern in (re.compile(r"\[b\d*\]|\(bad\b[^)]*\)", re.IGNORECASE), _DEMO_RE, _PROTO_RE, _BETA_RE, _UNL_RE,
                    _REV_NUM_RE, _REV_ALPHA_RE, _VER_RE):
        title = pattern.sub("", title)
    return " ".join(title.casefold().split())


def find_cached_game_upgrades(service, game_id: str) -> dict:
    """Search one explicitly chosen owned game; never grab or verify a payload.

    Search returns only the highest-ranked results. Identity checks are stricter
    than the display classifier: a region, disc or edition change is not a
    like-for-like revision upgrade. No match is not proof none exists elsewhere.
    """
    from .platforms import resolve

    from contextlib import nullcontext
    with getattr(service, "_library_snapshot_lock", nullcontext()):
        cache = getattr(service, "_library_cache", None)
        partial = getattr(service, "_library_partial", True)
    if (not cache or cache[0] is None or cache[2] or partial or
            time.monotonic() - cache[1] >= getattr(service, "FULL_REFRESH_TTL", 6 * 3600)):
        return {"ok": False, "error": "Refresh the library before checking an upgrade."}
    if not str(game_id or "").strip():
        return {"ok": False, "error": "An owned game ID is required."}
    matches = [game for game in cache[0] if str(getattr(game, "id", "")) == str(game_id)]
    if len(matches) != 1:
        return {"ok": False, "error": "The owned game is missing or ambiguous."}
    game = matches[0]
    filename = str(getattr(game, "file_name", "") or "")
    platform = resolve(str(getattr(game, "platform", "") or ""))
    if not filename or platform is None or not normalize_base_title(filename):
        return {"ok": False, "error": "The owned game needs a filename and recognized platform."}
    owned = classify_release(filename)
    identity = _revision_identity(filename)
    try:
        result = service.search(owned.base_title, platform.slug)
    except Exception:  # noqa: BLE001 - search failure is not a negative result
        return {"ok": False, "error": "The release search could not be completed."}
    if (not isinstance(result, dict) or result.get("error") or
            result.get("source_search_available") is False or result.get("platform") != platform.slug):
        return {"ok": False, "error": "The release search could not be completed."}
    candidates = []
    for row in result.get("top") or []:
        title = str(row.get("title") or "")
        candidate = classify_release(title)
        if (row.get("score", 0) > 0 and candidate.tier == TIER_RETAIL and
                candidate.rank_key() > owned.rank_key() and
                _revision_identity(title) == identity):
            candidates.append({"title": title, "indexer": row.get("indexer", ""),
                               "seeders": row.get("seeders", 0),
                               "revision": candidate.revision_label,
                               "tier": candidate.tier_label})
    return {"ok": True, "game_id": str(game_id), "current": owned.to_dict(),
            "platform": platform.slug, "candidates": candidates,
            "results_examined": len(result.get("top") or []),
            "results_found": result.get("found", 0),
            "source_search_incomplete": bool(result.get("source_search_incomplete")),
            "payload_verified": False, "exhaustive": False}
