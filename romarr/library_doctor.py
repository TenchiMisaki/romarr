"""Library Doctor: automated ROM health diagnostics & storage savings analyzer.

Scans a local ROM directory (read-only, never modifies files) and produces a
0-100 health score with concrete, actionable diagnostics:
  - Broken multi-file disc sets (.cue referencing missing .bin/.img/.wav tracks)
  - Zero-byte or suspiciously truncated files
  - Uncompressed optical disc images (.iso/.bin/.img/.mdf) with CHD/RVZ savings estimate
  - Duplicate base titles per platform (reclaimable 1G1R space)
"""

from __future__ import annotations

import os
import re
import stat
import threading
from pathlib import Path

from .revision_upgrades import normalize_base_title

_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)
_GDI_FILE_RE = re.compile(r'^\s*\d+\s+\d+\s+\d+\s+\d+\s+(?:"([^"]+)"|(\S+))')
_DISC_TRACK_RE = re.compile(r"\((?:dis[ck]|track)\s*([0-9ivx]+)\)", re.IGNORECASE)
_PAREN_RE = re.compile(r"\(([^()]+)\)")

DEFAULT_MAX_FILES = 100000
MAX_OWNERSHIP_ENTRIES = 250000
MAX_TRACK_REFERENCES = 200000
MAX_DESCRIPTOR_BYTES = 8 * 1024 * 1024
MAX_DESCRIPTOR_SCAN_BYTES = 64 * 1024 * 1024
_SCAN_GUARD = threading.Lock()

_SAME_RELEASE_REGIONS = frozenset({
    "usa", "us", "u", "europe", "eu", "e", "japan", "jp", "j", "world", "w",
    "australia", "au", "canada", "ca", "france", "fr", "germany", "de",
    "spain", "es", "italy", "it", "korea", "kr", "china", "cn", "taiwan", "tw",
    "asia", "brazil", "br", "netherlands", "nl", "sweden", "se", "uk",
    "united kingdom", "scandinavia", "hong kong", "russia", "ru",
    "poland", "pl", "norway", "no", "denmark", "dk", "finland", "fi",
    "mexico", "mx", "greece", "gr", "portugal", "pt", "belgium", "be",
    "austria", "at", "switzerland", "ch", "ireland", "ie", "new zealand", "nz",
    "argentina", "ar", "latin america", "unknown", "pal", "ntsc",
})
_LANG_CODE_RE = re.compile(
    r"^(?:en|fr|de|es|it|ja|ko|zh|pt|nl|sv|no|da|fi|pl|ru|cs|hu|el|tr|he|ar|ca|hr|sk|sl|uk|vi|th|id|ms|bg|ro|sr|eu|gl|cy|ga|is|mt|lv|lt|et|hi)(?:-[a-z]{2,4})?$",
    re.IGNORECASE,
)
_SAME_RELEASE_TAG_RE = re.compile(
    r"^(?:rev\s*[0-9a-z.\-]+|v\d[\d.a-z\-]*|beta(?:\s*\d*)?|proto(?:\s*\d*)?|demo(?:\s*\d*)?|"
    r"sample(?:\s*\d*)?|kiosk(?:\s*\d*)?|promo(?:\s*\d*)?|unl|alt(?:\s*\d*)?|"
    r"aftermarket|pirate|reprint|rerelease|re-release|lodge\s*net|np)$",
    re.IGNORECASE,
)


def configured_max_files(max_files: int | None = None) -> int:
    """Resolve the Library Doctor file cap from an explicit argument or ROMARR_DOCTOR_MAX_FILES."""
    if max_files is not None:
        return max(1, int(max_files))
    raw = (os.environ.get("ROMARR_DOCTOR_MAX_FILES") or "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_MAX_FILES


def _is_same_release_paren(text: str) -> bool:
    """Return True when a parenthetical tag represents region, language, or revision/tier."""
    cleaned = text.strip()
    if not cleaned:
        return True
    if _SAME_RELEASE_TAG_RE.match(cleaned):
        return True
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if parts and all(p.lower() in _SAME_RELEASE_REGIONS for p in parts):
        return True
    if parts and all(_LANG_CODE_RE.match(p) for p in parts):
        return True
    return False


def _doctor_dedup_key(fname: str) -> str:
    """Build a duplicate-grouping key that keeps distinguishing variant/disc tags."""
    bt = normalize_base_title(fname)
    if not bt:
        return ""
    stem = Path(fname).stem
    extra_tags: list[str] = []
    for m in _PAREN_RE.finditer(stem):
        raw = m.group(1).strip()
        if not raw or _is_same_release_paren(raw):
            continue
        low = re.sub(r"\s+", " ", raw.lower())
        if re.search(rf"\b{re.escape(low)}\b", bt):
            continue
        extra_tags.append(low)
    m_dt = _DISC_TRACK_RE.search(fname)
    if m_dt:
        disc_tag = f"disc={m_dt.group(1).lower()}"
        extra_tags = [t for t in extra_tags if not re.match(r"^(?:dis[ck]|track)\s*[0-9ivx]+$", t)]
        extra_tags.append(disc_tag)
    if not extra_tags:
        return bt
    return f"{bt}#" + "#".join(extra_tags)


def _linked_path(info):
    """Non-following link/reparse check, including junctions on Python 3.11."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _directory_stamp(info):
    if not stat.S_ISDIR(info.st_mode) or _linked_path(info):
        raise OSError("Not a regular non-linked disc directory")
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def _inventory_matches(directory: Path, stamp: tuple, names: set[str], budget: list[int]) -> bool:
    """Verify directory identity and every observed entry within a shared cap."""
    if _directory_stamp(directory.lstat()) != stamp:
        return False
    remaining = names.copy()
    with os.scandir(directory) as children:
        for child in children:
            if budget[0] <= 0:
                raise OverflowError("Disc ownership inventory limit reached")
            budget[0] -= 1
            if child.name not in remaining:
                return False
            remaining.remove(child.name)
    return not remaining and _directory_stamp(directory.lstat()) == stamp


def _recheck_inventory(directory, stamp, names, budget, checked):
    """Charge matching lookup and walk observations only once per recheck."""
    previous = checked.get(directory)
    if previous is not None:
        return previous == (stamp, names)
    if not _inventory_matches(directory, stamp, names, budget):
        return False
    checked[directory] = (stamp, names)
    return True


def _descriptor_stamp(info):
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise OSError("Not a regular non-linked disc descriptor")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read_descriptor(path: Path, *, strict: bool = False,
                     byte_budget: list[int] | None = None) -> str:
    # Enforce the byte limit on the opened stream, not just a prior stat:
    # a descriptor may grow or be replaced between inspection and read.
    expected = _descriptor_stamp(path.lstat())
    flags = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NOFOLLOW", 0))
    fd = os.open(path, flags)
    try:
        source = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with source:
        opened = _descriptor_stamp(os.fstat(source.fileno()))
        # On Windows pathname stat and handle stat can report different ctime
        # values for the same NTFS file. Compare identity, size and mtime
        # across the two APIs, but retain the full change-time checks within
        # each API before and after the read.
        if (opened[:4] != expected[:4] if os.name == "nt" else opened != expected):
            raise OSError("Descriptor changed before read")
        remaining = (MAX_DESCRIPTOR_BYTES if byte_budget is None
                     else min(MAX_DESCRIPTOR_BYTES, max(0, byte_budget[0])))
        if opened[2] > remaining:
            raise OverflowError("Descriptor coverage limit reached")
        raw = source.read(remaining + 1)
        if byte_budget is not None:
            byte_budget[0] = max(0, byte_budget[0] - min(len(raw), remaining))
        if (_descriptor_stamp(os.fstat(source.fileno())) != opened or
                _descriptor_stamp(path.lstat()) != expected):
            raise OSError("Descriptor changed during read")
    if len(raw) > remaining:
        raise OverflowError("Descriptor coverage limit reached")
    try:
        return raw.decode("utf-8-sig", errors="strict" if strict else "replace")
    except UnicodeDecodeError:
        if path.suffix.lower() != ".cue":
            raise
        # The importer accepts legacy bytes in comments. Only an explicit REM
        # record is irrelevant to track ownership; all other lines still
        # require lossless UTF-8, especially FILE paths and syntax.
        lines = raw.decode("utf-8-sig", errors="surrogateescape").splitlines()
        for index, line in enumerate(lines):
            if re.match(r"^[ \t]*REM(?:[ \t]|$)", line, re.I):
                lines[index] = ""
            else:
                line.encode("utf-8", errors="strict")
        return "\n".join(lines)


def _descriptor_lines(path: Path, *, strict: bool,
                      byte_budget: list[int] | None = None) -> list[str]:
    try:
        return _read_descriptor(path, strict=strict, byte_budget=byte_budget).splitlines()
    except (OSError, OverflowError):
        if strict:
            raise
        return []


def _parse_gdi_tracks(gdi_path: Path, *, strict: bool = False,
                      byte_budget: list[int] | None = None) -> list[str]:
    tracks: list[str] = []
    lines = _descriptor_lines(gdi_path, strict=strict, byte_budget=byte_budget)
    records = [line for line in lines[1:] if line.strip()]
    for line in records:
        if strict and not re.fullmatch(r'\s*\d+\s+\d+\s+\d+\s+\d+\s+(?:"[^"]+"|[^"\s]+)\s+\d+\s*', line):
            raise ValueError("Incomplete GDI track record")
        m = _GDI_FILE_RE.match(line)
        if m:
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                tracks.append(ref)
    if strict:
        # A partial track table cannot establish ownership of every track.
        if (not lines or not lines[0].strip().isdigit() or
                len(tracks) != len(records) or int(lines[0].strip()) != len(tracks) or not tracks):
            raise ValueError("Incomplete GDI track table")
    return tracks


def _parse_m3u_tracks(m3u_path: Path, *, strict: bool = False,
                      byte_budget: list[int] | None = None) -> list[str]:
    return [line for raw in _descriptor_lines(
        m3u_path, strict=strict, byte_budget=byte_budget)
            if (line := raw.strip()) and not line.startswith("#")]

# Uncompressed optical disc extensions -> recommended modern lossless format & typical ratio saved
_COMPRESSIBLE_DISC_EXTS: dict[str, tuple[str, float]] = {
    ".iso": ("CHD / RVZ", 0.45),
    ".bin": ("CHD", 0.50),
    ".img": ("CHD", 0.48),
    ".mdf": ("CHD", 0.48),
    ".nrg": ("CHD", 0.45),
    ".gdi": ("CHD", 0.50),
}

_MIN_COMPRESSIBLE_BYTES = 10 * 1024 * 1024  # 10 MiB threshold so tiny cartridge .bin files are skipped


def _parse_cue_tracks(cue_path: Path, *, strict: bool = False,
                      byte_budget: list[int] | None = None) -> list[str]:
    tracks: list[str] = []
    for line in _descriptor_lines(cue_path, strict=strict, byte_budget=byte_budget):
        m = _CUE_FILE_RE.match(line)
        if strict and re.match(r"^\s*FILE(?:\s|$)", line, re.I):
            if not re.fullmatch(r'\s*FILE\s+(?:"[^"]+"|[^"\s]+)\s+\S+\s*', line, re.I):
                raise ValueError("Incomplete CUE file record")
        if m:
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                tracks.append(ref)
    if strict and not tracks:
        raise ValueError("Missing CUE file records")
    return tracks


class _DiscTrackLookup:
    """Resolve descriptor paths with one bounded, case-insensitive directory view."""

    def __init__(self, roots):
        self.roots = tuple(Path(os.path.abspath(root)) for root in roots)
        self.cache = {}
        self.entries = 0

    def _names(self, parent):
        if parent not in self.cache:
            stamp = _directory_stamp(parent.lstat())
            names = {}
            observed = set()
            with os.scandir(parent) as entries:
                for entry in entries:
                    self.entries += 1
                    if self.entries > 200_000:
                        raise OverflowError("Disc track lookup limit reached")
                    observed.add(entry.name)
                    names.setdefault(entry.name.casefold(), []).append(entry.name)
            if _directory_stamp(parent.lstat()) != stamp:
                raise OSError("Disc track directory changed during lookup")
            self.cache[parent] = (stamp, names, observed)
        return self.cache[parent][1]

    def revalidate(self, budget: list[int], checked=None) -> None:
        """Confirm every cached case-insensitive directory view is unchanged."""
        if checked is None:
            checked = {}
        for parent, (stamp, _names, observed) in self.cache.items():
            if not _recheck_inventory(parent, stamp, observed, budget, checked):
                raise OSError("Disc track directory changed during lookup")

    def resolve(self, descriptor, reference):
        from pathlib import PureWindowsPath

        if len(reference) > 32_768:
            raise OverflowError("Disc track reference is too long")
        relative = reference.replace("\\", "/")
        if "\0" in reference or relative.startswith("/") or PureWindowsPath(reference).drive:
            raise ValueError("Invalid disc track reference")
        parent = Path(os.path.abspath(descriptor.parent))
        target = Path(os.path.abspath(parent / relative))
        # Prefer a single containing root, including nested configured roots.
        # For separate configured roots, allow only the corridor through their
        # common ancestors, never an arbitrary excursion through other paths.
        source_root = next((root for root in self.roots if parent.is_relative_to(root)), None)
        def within_casefold(path, root):
            parts = tuple(part.casefold() for part in path.parts)
            prefix = tuple(part.casefold() for part in root.parts)
            return parts[:len(prefix)] == prefix

        target_root = next((root for root in self.roots if target.is_relative_to(root)), None)
        if target_root is None:
            candidates = [root for root in self.roots if within_casefold(target, root)]
            if len(candidates) > 1:
                raise ValueError("Ambiguous disc track root")
            target_root = candidates[0] if candidates else None
        scope = next((root for root in self.roots
                      if parent.is_relative_to(root) and within_casefold(target, root)), None)
        if source_root is None or target_root is None:
            raise ValueError("Disc track reference leaves the configured library")
        if scope is None:
            scope = Path(os.path.commonpath((source_root, target_root)))
        allowed_roots = (source_root, target_root)

        def allowed(path):
            return any(path.is_relative_to(root) or root.is_relative_to(path)
                       for root in allowed_roots) and path.is_relative_to(scope)

        current = scope
        # Walk the original reference, not just its lexically collapsed target.
        # A linked or missing directory followed by ".." is not a safe path.
        parts = (*parent.relative_to(scope).parts, *relative.split("/"))
        for part in parts:
            if not stat.S_ISDIR(current.stat().st_mode):
                raise NotADirectoryError("Disc track reference crosses a non-directory")
            if part in ("", "."):
                continue
            if part == "..":
                if current == scope:
                    raise ValueError("Disc track reference leaves the configured library")
                current = current.parent
                continue
            # A lexical name may differ in case from a configured root.
            # Only the lookup may choose its real name; the resolved step below
            # must still be inside the actual configured corridor.
            candidate = current / part
            if not (within_casefold(candidate, scope) and any(
                    within_casefold(candidate, root) or within_casefold(root, candidate)
                    for root in allowed_roots)):
                raise ValueError("Disc track reference leaves the configured library")
            matches = self._names(current).get(part.casefold(), [])
            if not matches:
                # A real access error or a concurrent change is not evidence
                # that a track is absent.
                (current / part).stat()
                raise ValueError("Disc track directory changed during lookup")
            if len(matches) != 1:
                raise ValueError("Ambiguous disc track reference")
            current = current / matches[0]
            if not allowed(current):
                raise ValueError("Disc track reference leaves the configured library")
            if _linked_path(current.lstat()):
                raise ValueError("Linked disc track reference")
        if not stat.S_ISREG(current.stat().st_mode):
            raise FileNotFoundError("Disc track is not a regular file")
        resolved = current.resolve(strict=True)
        if not resolved.is_relative_to(target_root.resolve(strict=True)):
            raise ValueError("Disc track reference leaves the configured library")
        return resolved


def audit_disc_ownership(root: Path | tuple[Path, ...]) -> tuple[set[str], bool]:
    """Resolve bounded configured-library disc ownership for audit/quarantine.

    Import accepts slash or backslash references and case-insensitive names.
    A descriptor in a sibling configured folder can own this platform's track.
    A descriptor with uncertain ownership must not authorize a file move.
    """
    owned: set[str] = set()
    complete = True
    supplied = (root,) if isinstance(root, (str, os.PathLike)) else root
    roots = []
    for candidate in supplied:
        try:
            resolved = Path(candidate).absolute()
            _directory_stamp(resolved.lstat())
            if resolved not in roots:
                roots.append(resolved)
        except (OSError, RuntimeError, ValueError):
            complete = False
    if not roots:
        return owned, False
    entries = 0
    # Permit a larger configured Doctor budget without removing the ownership
    # walk's hard cap. An incomplete audit still cannot authorize a move.
    entry_limit = min(MAX_OWNERSHIP_ENTRIES, max(DEFAULT_MAX_FILES, configured_max_files()))
    reference_budget = MAX_TRACK_REFERENCES
    descriptor_budget = [MAX_DESCRIPTOR_SCAN_BYTES]
    parsers = {".cue": _parse_cue_tracks, ".gdi": _parse_gdi_tracks, ".m3u": _parse_m3u_tracks}
    descriptors: list[Path] = []
    lookup = _DiscTrackLookup(roots)
    directory_stamps = {}
    directory_names: dict[Path, set[str]] = {}
    # A separately configured child is already covered by its parent.
    pending = [root for root in roots if not any(parent in root.parents for parent in roots)]
    while pending:
        parent = pending.pop()
        try:
            directory_stamps[parent] = _directory_stamp(parent.lstat())
            names = directory_names[parent] = set()
            with os.scandir(parent) as children:
                for child in children:
                    names.add(child.name)
                    entries += 1
                    if entries > entry_limit:
                        raise OverflowError("Disc ownership inventory limit reached")
                    path = parent / child.name
                    info = child.stat(follow_symlinks=False)
                    if _linked_path(info):
                        complete = False
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if not child.name.startswith(".romarr-import-"):
                            pending.append(path)
                    elif path.suffix.lower() in parsers:
                        descriptors.append(path)
            if _directory_stamp(parent.lstat()) != directory_stamps[parent]:
                complete = False
        except (OSError, OverflowError):
            complete = False
            if entries > entry_limit:
                break

    stamps = {}
    for descriptor in descriptors:
        try:
            stamps[descriptor] = _descriptor_stamp(descriptor.lstat())
            refs = parsers[descriptor.suffix.lower()](
                descriptor, strict=True, byte_budget=descriptor_budget)
            if _descriptor_stamp(descriptor.lstat()) != stamps[descriptor]:
                raise OSError("Descriptor changed during ownership audit")
            if len(refs) > reference_budget:
                raise OverflowError("Descriptor coverage limit reached")
            reference_budget -= len(refs)
            for reference in refs:
                try:
                    resolved = lookup.resolve(descriptor, reference)
                    owned.add(os.path.normcase(str(resolved)))
                except (OSError, OverflowError, RuntimeError, ValueError):
                    complete = False
        except (OSError, OverflowError, RuntimeError, ValueError):
            complete = False
    # A descriptor read early in the walk can change while later descriptors
    # are resolved. Detect that stale observation before authorizing a move.
    # The caller still refreshes at each move boundary; this is not a lock on
    # external library writers.
    for descriptor, stamp in stamps.items():
        try:
            if _descriptor_stamp(descriptor.lstat()) != stamp:
                complete = False
        except OSError:
            complete = False
    recheck_budget = [entry_limit]
    checked_inventory = {}
    try:
        lookup.revalidate(recheck_budget, checked_inventory)
    except (OSError, OverflowError):
        complete = False
    for directory, stamp in directory_stamps.items():
        try:
            # Timestamp granularity can hide a new directory entry.
            if not _recheck_inventory(directory, stamp, directory_names[directory], recheck_budget, checked_inventory):
                complete = False
        except OverflowError:
            return owned, False
        except OSError:
            complete = False
    return owned, complete


def _duplicate_estimates(duplicate_candidates, owned_tracks):
    """Group only unowned files within one root, after all descriptors are read."""
    by_platform_title = {}
    for resolved_file, platform, dedup_key, unit_key, rel, size in duplicate_candidates:
        if resolved_file in owned_tracks:
            continue
        units = by_platform_title.setdefault((platform, dedup_key), {})
        prev = units.get(unit_key)
        units[unit_key] = (prev[0], prev[1] + size) if prev else (rel, size)

    duplicate_groups: list[dict] = []
    duplicate_reclaim_bytes = 0
    duplicate_group_count = 0
    for (plat, bt), units in by_platform_title.items():
        entries = list(units.values())
        if len(entries) > 1:
            duplicate_group_count += 1
            entries_sorted = sorted(entries, key=lambda x: x[1], reverse=True)
            reclaim = sum(sz for _, sz in entries_sorted[1:])
            duplicate_reclaim_bytes += reclaim
            if len(duplicate_groups) < 200:
                duplicate_groups.append({
                    "platform": plat,
                    "title": bt,
                    "count": len(entries),
                    "files": [p for p, _ in entries_sorted],
                    "reclaimable_bytes": reclaim,
                })

    return duplicate_groups, duplicate_group_count, duplicate_reclaim_bytes


def _health_score(broken_cues, empty_files, duplicate_groups, savings):
    return max(0, 100 - (
        min(40, broken_cues * 10) + min(25, empty_files * 5)
        + min(20, duplicate_groups * 2) + (10 if savings > 1024 ** 3 else 0)))


def scan_library_health(root: Path, *, max_files: int | None = None,
                        exclude_roots: tuple[Path, ...] = (), _duplicate_records=None,
                        _file_budget=None, _track_budget=None, _track_lookup=None,
                        _inventory_budget=None, _descriptor_budget=None) -> dict:
    """Run a read-only Library Doctor health & storage audit on `root`."""
    base = Path(root)
    try:
        root_is_directory = stat.S_ISDIR(base.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        root_is_directory = False
    except OSError as exc:
        return {"ok": False, "error": f"Library path could not be accessed: {base}",
                "health_score": 0, "partial": True, "duplicate_detection_complete": False, "directory_errors": 1,
                "coverage_errors": [{"path": str(base), "reason": type(exc).__name__}]}
    if not root_is_directory:
        return {
            "ok": False,
            "error": f"Library path does not exist: {base}",
            "health_score": 0, "partial": True, "duplicate_detection_complete": False,
        }

    limit = configured_max_files(max_files) if _file_budget is None else _file_budget
    track_budget = [MAX_TRACK_REFERENCES] if _track_budget is None else _track_budget
    lookup = _DiscTrackLookup((base,)) if _track_lookup is None else _track_lookup
    total_files = 0
    total_bytes = 0
    files_checked = 0
    skipped_files = 0
    directory_errors = 0
    coverage_errors: list[dict] = []
    truncated = False
    root_enumerated = False
    duplicate_coverage_complete = True
    empty_files: list[str] = []
    broken_cues: list[dict] = []
    broken_cue_count = 0
    compressible_files: list[dict] = []
    compressible_disc_count = 0
    compressible_bytes = 0
    estimated_savings_bytes = 0
    # Resolve ownership across the full scanned root, including tracks in a
    # different directory from their descriptor. Candidate collection remains
    # bounded by the same file cap as the scan.
    owned_tracks: set[str] = set()
    duplicate_candidates: list[tuple[str, str, str, str, str, int]] = []
    all_descriptor_stamps = {}
    directory_inventory: dict[Path, tuple[tuple, set[str]]] = {}
    inventory_budget = [MAX_OWNERSHIP_ENTRIES] if _inventory_budget is None else _inventory_budget
    descriptor_budget = ([MAX_DESCRIPTOR_SCAN_BYTES]
                         if _descriptor_budget is None else _descriptor_budget)

    def coverage_error(path, exc, *, directory=False):
        nonlocal directory_errors
        if directory:
            directory_errors += 1
        if len(coverage_errors) < 50:
            coverage_errors.append({"path": str(path), "reason": type(exc).__name__})

    def walk_error(exc):
        coverage_error(exc.filename or base, exc, directory=True)

    parsers = {".cue": _parse_cue_tracks, ".gdi": _parse_gdi_tracks, ".m3u": _parse_m3u_tracks}
    excluded = set(exclude_roots)
    for dirpath, dirnames, filenames in os.walk(base, onerror=walk_error):
        root_enumerated = True
        cur_dir = Path(dirpath)
        # Snapshot the original listing before excluding separately scanned
        # children. A newly published descriptor can change track ownership.
        if duplicate_coverage_complete:
            try:
                count = len(dirnames) + len(filenames)
                if count > inventory_budget[0]:
                    raise OverflowError("Disc ownership inventory limit reached")
                inventory_budget[0] -= count
                directory_inventory[cur_dir] = (
                    _directory_stamp(cur_dir.lstat()), set(dirnames).union(filenames))
            except (OSError, OverflowError) as exc:
                duplicate_coverage_complete = False
                coverage_error(cur_dir, exc)
        # A separately configured child root gets its own platform context.
        for name in list(dirnames):
            folder = Path(dirpath) / name
            if folder in excluded:
                dirnames.remove(name)
            else:
                try:
                    info = folder.lstat()
                    linked = _linked_path(info)
                except OSError as exc:
                    dirnames.remove(name)
                    coverage_error(folder, exc, directory=True)
                    continue
                if linked:
                    dirnames.remove(name)
                    coverage_error(folder, OSError("Linked directory not followed"), directory=True)
        rel_dir = cur_dir.relative_to(base)
        platform = rel_dir.parts[0].lower() if rel_dir.parts else "root"

        # Honor the global file cap even during descriptor pre-reading.
        batch = filenames[:max(0, limit - total_files)]
        # The unvisited tail is already reflected by the truncated flag;
        # do not inspect or allocate another copy of filenames outside the cap.
        if len(batch) < len(filenames):
            duplicate_coverage_complete = False
        cue_results: dict[str, tuple[int, list[str], bool]] = {}
        cue_examples = 0
        unreadable: set[str] = set()
        descriptor_stamps: dict[str, tuple] = {}
        for fname in batch:
            parser = parsers.get(Path(fname).suffix.lower())
            if parser is None:
                continue
            try:
                descriptor = cur_dir / fname
                descriptor_stat = descriptor.lstat()
                descriptor_stamps[fname] = _descriptor_stamp(descriptor_stat)
                all_descriptor_stamps[descriptor] = descriptor_stamps[fname]
                if descriptor_stat.st_size == 0:
                    continue  # An empty descriptor owns no tracks.
                if descriptor_stat.st_size > MAX_DESCRIPTOR_BYTES or track_budget[0] <= 0:
                    raise OverflowError("Descriptor coverage limit reached")
                refs = parser(descriptor, strict=True, byte_budget=descriptor_budget)
                if _descriptor_stamp(descriptor.lstat()) != descriptor_stamps[fname]:
                    raise OSError("Descriptor changed during scan")
                if len(refs) > track_budget[0]:
                    track_budget[0] = 0
                    raise OverflowError("Descriptor coverage limit reached")
                track_budget[0] -= len(refs)
            except (OSError, RuntimeError, ValueError, OverflowError) as exc:
                unreadable.add(fname)
                duplicate_coverage_complete = False
                coverage_error(cur_dir / fname, exc)
                continue
            is_cue = Path(fname).suffix.lower() == ".cue"
            missing_count = 0
            missing = []
            track_error = False
            for trk in refs:
                try:
                    owned_tracks.add(os.path.normcase(str(lookup.resolve(descriptor, trk))))
                except (FileNotFoundError, NotADirectoryError) as exc:
                    if is_cue:
                        missing_count += 1
                        if broken_cue_count + cue_examples < 200 and len(missing) < 32:
                            missing.append(trk[:512])
                    else:
                        track_error = True
                        coverage_error(descriptor, exc)
                except (OSError, RuntimeError, ValueError, OverflowError) as exc:
                    track_error = True
                    coverage_error(descriptor, exc)
            if track_error:
                duplicate_coverage_complete = False
                if not is_cue:
                    unreadable.add(fname)
            if is_cue:
                cue_results[fname] = (missing_count, missing, track_error)
                if missing_count:
                    cue_examples += 1
            # Only bounded summaries survive the descriptor pre-read.
            del refs

        for fname in batch:
            total_files += 1
            fpath = cur_dir / fname
            if fname in unreadable:
                skipped_files += 1
                continue
            try:
                st = fpath.lstat() if fname in descriptor_stamps else fpath.stat()
                if fname in descriptor_stamps and _descriptor_stamp(st) != descriptor_stamps[fname]:
                    raise OSError("Descriptor changed during scan")
            except OSError as exc:
                if fname in descriptor_stamps:
                    duplicate_coverage_complete = False
                skipped_files += 1
                coverage_error(fpath, exc)
                continue
            if not stat.S_ISREG(st.st_mode):
                skipped_files += 1
                coverage_error(fpath, OSError("Not a regular file"))
                continue
            size = int(st.st_size)
            files_checked += 1
            total_bytes += size
            rel = str(fpath.relative_to(base))
            ext = fpath.suffix.lower()

            if size == 0:
                empty_files.append(rel)
                continue

            if ext == ".cue":
                missing_count, missing, track_error = cue_results.get(fname, (0, [], False))
                if track_error:
                    files_checked -= 1
                    skipped_files += 1
                if missing_count:
                    broken_cue_count += 1
                    if len(broken_cues) < 200:
                        broken_cues.append({"cue": rel, "missing_tracks": missing,
                                            "missing_track_count": missing_count})

            if ext in _COMPRESSIBLE_DISC_EXTS and size >= _MIN_COMPRESSIBLE_BYTES:
                target_fmt, ratio = _COMPRESSIBLE_DISC_EXTS[ext]
                saved = int(size * ratio)
                compressible_disc_count += 1
                compressible_bytes += size
                estimated_savings_bytes += saved
                if len(compressible_files) < 200:
                    compressible_files.append({
                        "path": rel,
                        "size_bytes": size,
                        "recommended_format": target_fmt,
                        "estimated_savings_bytes": saved,
                    })

            if st.st_nlink == 1 and not fpath.is_symlink() and ext not in (".cue", ".gdi", ".m3u", ".txt", ".nfo", ".xml", ".png", ".jpg", ".jpeg", ".webp", ".json"):
                try:
                    resolved_file = os.path.normcase(str(fpath.resolve()))
                except (OSError, RuntimeError, ValueError) as exc:
                    duplicate_coverage_complete = False
                    coverage_error(fpath, exc)
                    continue
                subparts_lower = {part.lower() for part in rel_dir.parts[1:]}
                is_extra_folder = bool(subparts_lower & {
                    "update", "updates", "dlc", "dlcs", "patch", "patches", "extras", "translations",
                })
                is_arcade_chd = ext == ".chd" and (
                    platform in {"arcade", "mame", "fbneo", "neogeo"} or len(rel_dir.parts) >= 2
                )
                is_multifile_pc_dir = len(rel_dir.parts) >= 2 and platform in {
                    "scummvm", "dos", "pc", "win", "windows",
                }
                is_switch_extra_tag = bool(
                    re.search(r"\[v(?:[1-9]\d*)\]|\[(?:upd|update|dlc)\]", fname, re.IGNORECASE)
                )
                if not (is_extra_folder or is_arcade_chd or is_multifile_pc_dir or is_switch_extra_tag):
                    dedup_key = _doctor_dedup_key(fname)
                    if dedup_key:
                        is_structure_b_roms = len(rel_dir.parts) == 2 and rel_dir.parts[1].lower() == "roms"
                        unit_key = f"dir:{rel_dir}" if (len(rel_dir.parts) >= 2 and not is_structure_b_roms) else f"file:{rel}"
                        duplicate_candidates.append((resolved_file, platform, dedup_key, unit_key, rel, size))
        if len(batch) < len(filenames):
            truncated = True
            break

    if not root_enumerated and directory_errors:
        return {"ok": False, "error": f"Library path could not be listed: {base}",
                "health_score": 0, "partial": True, "duplicate_detection_complete": False, "directory_errors": directory_errors,
                "coverage_errors": coverage_errors}

    # A skipped or unvisited directory can contain a descriptor that owns
    # an apparent duplicate. No storage estimate is safe until coverage is complete.
    for descriptor, stamp in all_descriptor_stamps.items():
        try:
            if _descriptor_stamp(descriptor.lstat()) != stamp:
                raise OSError("Descriptor changed before duplicate estimates")
        except OSError as exc:
            duplicate_coverage_complete = False
            coverage_error(descriptor, exc)
    duplicate_coverage_complete = duplicate_coverage_complete and not (
        truncated or skipped_files or directory_errors)
    if duplicate_coverage_complete:
        recheck_budget = [MAX_OWNERSHIP_ENTRIES]
        checked_inventory = {}
        # The combined scan validates the shared lookup once, after every
        # root has been scanned. Rechecking its growing cache for every root
        # would multiply the bounded inventory work.
        if _duplicate_records is None:
            try:
                lookup.revalidate(recheck_budget, checked_inventory)
            except (OSError, OverflowError) as exc:
                duplicate_coverage_complete = False
                coverage_error(base, exc)
        for directory, (stamp, names) in directory_inventory.items():
            try:
                if not _recheck_inventory(directory, stamp, names, recheck_budget, checked_inventory):
                    raise OSError("Directory changed before duplicate estimates")
            except (OSError, OverflowError) as exc:
                duplicate_coverage_complete = False
                coverage_error(directory, exc)
                break
    if _duplicate_records is not None:
        _duplicate_records.append((base, owned_tracks, duplicate_candidates,
                                   all_descriptor_stamps, directory_inventory))
    duplicate_groups, duplicate_group_count, duplicate_reclaim_bytes = (
        _duplicate_estimates(duplicate_candidates, owned_tracks)
        if duplicate_coverage_complete and _duplicate_records is None else ([], 0, 0))

    score = _health_score(broken_cue_count, len(empty_files), duplicate_group_count, estimated_savings_bytes)

    return {
        "ok": True,
        "root": str(base),
        "health_score": score,
        "total_files": total_files,
        "files_checked": files_checked,
        "files_skipped": skipped_files,
        "directory_errors": directory_errors,
        "partial": not duplicate_coverage_complete,
        "coverage_errors": coverage_errors,
        "duplicate_detection_complete": duplicate_coverage_complete,
        "max_files": limit,
        "total_bytes": total_bytes,
        "truncated": truncated,
        "summary": {
            "broken_cues": broken_cue_count,
            "empty_files": len(empty_files),
            "duplicate_groups": duplicate_group_count,
            "duplicate_reclaimable_bytes": duplicate_reclaim_bytes,
            "compressible_disc_count": compressible_disc_count,
            "compressible_bytes": compressible_bytes,
            "estimated_compression_savings_bytes": estimated_savings_bytes,
        },
        "broken_cues": broken_cues[:200],
        "empty_files": empty_files[:200],
        "duplicate_groups": duplicate_groups,
        "compressible_discs": compressible_files,
    }


def configured_scan_selection(service, *, deadline=None) -> tuple[tuple[Path, ...], tuple[tuple[str, str], ...]]:
    """Capture the requested local paths without touching the filesystem."""
    roots = []
    unavailable = []
    store = getattr(service, "store", None)
    list_items = getattr(store, "list_items", None)
    if deadline is not None and callable(list_items):
        bounded = getattr(store, "list_items_before", None)
        if not callable(bounded):
            raise TimeoutError("A deadline-bounded library snapshot is unavailable.")
        configs = bounded("libraries", deadline)
    else:
        configs = (list_items("libraries") if callable(list_items) else
                   [cfg for cfg, _ in (getattr(service, "game_libraries", []) or [])])
    for index, cfg in enumerate(configs, 1):
        if cfg.get("enable", True):
            try:
                roots.append(Path(service.library_root(cfg)))
            except Exception as exc:
                unavailable.append((f"Library {index}", f"Library path unavailable ({type(exc).__name__})"))
    if not configs and not roots and not unavailable:
        roots.append(Path(service.library))
    selected = []
    for root in roots:
        if any(part.startswith(".romarr-import-") for part in Path(root).parts):
            unavailable.append((str(root), "Reserved import staging folders cannot be library roots"))
        else:
            selected.append(root)
    return tuple(selected), tuple(unavailable)


def audit_configured_disc_ownership(service, library_root: Path, *,
                                    selection=None) -> tuple[set[str], bool]:
    selected, unavailable = configured_scan_selection(service) if selection is None else selection
    roots = tuple(dict.fromkeys((library_root, *selected)))
    owned, complete = audit_disc_ownership(roots)
    # A newly configured root may own a track even when every root from the
    # earlier inventory was complete. Revalidate the selection after the walk.
    current = configured_scan_selection(service)
    return owned, complete and not unavailable and current == (selected, unavailable)


def scan_configured_libraries(service, *, max_files: int | None = None, _selection=None) -> dict:
    """Scan under one file budget and at most one active server-side worker."""
    if not _SCAN_GUARD.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "A library scan is already running.",
                "partial": True, "duplicate_detection_complete": False}
    try:
        selection = configured_scan_selection(service) if _selection is None else _selection
        return _scan_selected_libraries(selection, configured_max_files(max_files))
    finally:
        _SCAN_GUARD.release()


def _scan_selected_libraries(selection, limit: int) -> dict:
    roots = []
    selected, selection_errors = selection
    unavailable = [{"path": path, "ok": False, "partial": True, "files_checked": 0, "error": error}
                   for path, error in selection_errors]
    for path in selected:
        try:
            candidate = path.resolve()
        except (OSError, RuntimeError):
            candidate = path.absolute()
        if candidate not in roots:
            roots.append(candidate)
    if not roots and not unavailable:
        return {"ok": False, "error": "There are no enabled library folders to scan.",
                "roots": [], "partial": True, "health_score": 0, "duplicate_detection_complete": False}
    if len(roots) == 1 and not unavailable:
        report = scan_library_health(roots[0], max_files=limit)
        if not report["ok"]:
            report["partial"] = True
        report["roots"] = [{"path": str(roots[0]), "ok": report["ok"],
                            "partial": report.get("partial", not report["ok"]),
                            "files_checked": report.get("files_checked", 0),
                            **({"error": report["error"]} if not report["ok"] else {})}]
        return report

    summaries = list(unavailable)
    duplicate_records = []
    results = []
    attempted = []
    remaining = limit
    track_budget = [MAX_TRACK_REFERENCES]
    inventory_budget = [MAX_OWNERSHIP_ENTRIES]
    descriptor_budget = [MAX_DESCRIPTOR_SCAN_BYTES]
    lookup = _DiscTrackLookup(roots)
    for root in roots:
        children = tuple(other for other in roots if root in other.parents)
        report = scan_library_health(root, exclude_roots=children, _file_budget=remaining,
                                     _duplicate_records=duplicate_records, _track_budget=track_budget,
                                     _track_lookup=lookup, _inventory_budget=inventory_budget,
                                     _descriptor_budget=descriptor_budget)
        if remaining == 0 and report.get("truncated") and not report.get("directory_errors"):
            summaries.append({"path": str(root), "ok": False, "partial": True,
                              "files_checked": 0, "error": "File limit reached"})
            continue
        remaining -= report.get("total_files", 0)
        summaries.append({"path": str(root), "ok": report["ok"],
                          "partial": not report["ok"] or report.get("partial", False),
                          "files_checked": report.get("files_checked", 0),
                          **({"error": report["error"]} if not report["ok"] else {})})
        attempted.append((root, report))
        if report["ok"]:
            results.append((root, report))
    directory_errors = sum(r.get("directory_errors", 0) for _, r in attempted)
    coverage_errors = [
        {**item, "path": str(root / item["path"])}
        for root, report in attempted for item in report.get("coverage_errors", [])
    ][:50]
    if not results:
        return {"ok": False, "error": "No configured library root could be scanned.",
                "roots": summaries, "partial": True, "health_score": 0, "duplicate_detection_complete": False,
                "directory_errors": directory_errors, "coverage_errors": coverage_errors}
    duplicates_complete = len(results) == len(summaries) and all(
        report.get("duplicate_detection_complete", False) for _, report in results)
    if duplicates_complete:
        recheck_budget = [MAX_OWNERSHIP_ENTRIES]
        checked_inventory = {}
        try:
            lookup.revalidate(recheck_budget, checked_inventory)
        except (OSError, OverflowError) as exc:
            duplicates_complete = False
            if len(coverage_errors) < 50:
                coverage_errors.append({"path": str(roots[0]), "reason": type(exc).__name__})
        for _, _, _, stamps, inventory in duplicate_records:
            for descriptor, stamp in stamps.items():
                try:
                    if _descriptor_stamp(descriptor.lstat()) != stamp:
                        raise OSError("Descriptor changed before combined duplicate estimates")
                except OSError as exc:
                    duplicates_complete = False
                    if len(coverage_errors) < 50:
                        coverage_errors.append({"path": str(descriptor), "reason": type(exc).__name__})
            if duplicates_complete:
                for directory, (stamp, names) in inventory.items():
                    try:
                        if not _recheck_inventory(directory, stamp, names, recheck_budget, checked_inventory):
                            raise OSError("Directory changed before combined duplicate estimates")
                    except (OSError, OverflowError) as exc:
                        duplicates_complete = False
                        if len(coverage_errors) < 50:
                            coverage_errors.append({"path": str(directory), "reason": type(exc).__name__})
                        break
    if duplicates_complete:
        # A descriptor in a different configured root can reference this
        # root's tracks. Share ownership, not game grouping, across roots.
        owned = set().union(*(tracks for _, tracks, _, _, _ in duplicate_records))
        # Retained references across every root share one bounded budget.
        records = {root: candidates for root, _, candidates, _, _ in duplicate_records}
        for root, report in results:
            groups, count, reclaim = _duplicate_estimates(records[root], owned)
            report["duplicate_groups"] = groups
            report["summary"]["duplicate_groups"] = count
            report["summary"]["duplicate_reclaimable_bytes"] = reclaim
    total = lambda key: sum(report.get(key, 0) for _, report in results)
    summary = {key: sum(report["summary"].get(key, 0) for _, report in results)
               for key in results[0][1]["summary"]}
    score = _health_score(summary["broken_cues"], summary["empty_files"],
                          summary["duplicate_groups"] if duplicates_complete else 0,
                          summary["estimated_compression_savings_bytes"])
    combined = {"ok": True, "root": str(roots[0]), "roots": summaries, "max_files": limit,
                "health_score": score, "summary": summary,
                "truncated": any(r["truncated"] for _, r in results) or any(
                    r.get("error") == "File limit reached" for r in summaries),
                "partial": not duplicates_complete or any(r["partial"] for r in summaries),
                "duplicate_detection_complete": duplicates_complete,
                "directory_errors": directory_errors, "coverage_errors": coverage_errors}
    for key in ("total_files", "total_bytes", "files_checked", "files_skipped"):
        combined[key] = total(key)
    for key in ("broken_cues", "empty_files", "duplicate_groups", "compressible_discs"):
        items = []
        for root, report in results:
            for item in report[key]:
                if isinstance(item, str):
                    items.append(str(root / item))
                else:
                    row = dict(item)
                    for field in ("cue", "path"):
                        if field in row:
                            row[field] = str(root / row[field])
                    if "files" in row:
                        row["files"] = [str(root / name) for name in row["files"]]
                    items.append(row)
        combined[key] = items[:200]
    return combined
