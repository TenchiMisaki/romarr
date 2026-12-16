"""Tests for the Revision Upgrade Engine and Library Doctor health analyzer."""

from __future__ import annotations

import pytest

from romarr.library_doctor import scan_library_health
from romarr.revision_upgrades import (
    TIER_BAD_DUMP,
    TIER_BETA,
    TIER_PROTO,
    TIER_RETAIL,
    classify_release,
    compare_upgrade,
    scan_upgrade_candidates,
)


def _doctor_service(primary, *roots):
    from types import SimpleNamespace
    return SimpleNamespace(library=primary, game_libraries=[({"path": root}, None) for root in roots],
                           library_root=lambda cfg: cfg["path"])


def test_classify_release_tiers_and_revisions():
    assert classify_release("Super Mario 64 (USA) [b1].z64").tier == TIER_BAD_DUMP
    assert classify_release("Zelda (USA) (Proto).z64").tier == TIER_PROTO
    assert classify_release("Metroid (USA) (Beta 2).sfc").tier == TIER_BETA
    r1 = classify_release("Ocarina of Time (USA) (Rev 1).z64")
    r2 = classify_release("Ocarina of Time (USA) (Rev 2).z64")
    assert r1.tier == TIER_RETAIL and r2.tier == TIER_RETAIL
    assert r2.revision > r1.revision


def test_compare_upgrade_beta_to_retail_and_rev_bumps():
    u1 = compare_upgrade("Chrono Trigger (USA) (Beta).sfc", "Chrono Trigger (USA).sfc")
    assert u1["upgrade"] is True
    assert "beta -> retail" in u1["reasons"][0]

    u2 = compare_upgrade("GoldenEye 007 (USA) (Rev A).z64", "GoldenEye 007 (USA) (Rev B).z64")
    assert u2["upgrade"] is True
    assert "Rev A -> Rev B" in u2["reasons"][0]

    downgrade = compare_upgrade("Super Metroid (USA).sfc", "Super Metroid (USA) (Proto).sfc")
    assert downgrade["upgrade"] is False


def test_scan_upgrade_candidates_reports_non_retail_games():
    res = scan_upgrade_candidates([
        {"id": "1", "name": "Star Fox 2 (Beta)", "file_name": "Star Fox 2 (USA) (Beta).sfc", "platform": "snes"},
        {"id": "2", "name": "Super Metroid", "file_name": "Super Metroid (USA).sfc", "platform": "snes"},
    ])
    assert res["scanned"] == 2
    assert res["upgradeable_count"] == 1
    assert res["opportunities"][0]["current_tier"] == "beta"


def test_library_doctor_detects_broken_cue_empty_files_duplicates_and_savings(tmp_path):
    psx = tmp_path / "psx"
    psx.mkdir()
    # Broken .cue pointing to missing .bin
    (psx / "BrokenGame.cue").write_text('FILE "MissingTrack.bin" BINARY\n  TRACK 01 MODE2/2352\n', encoding="utf-8")
    # Valid .cue + .bin
    (psx / "GoodGame.cue").write_text('FILE "GoodGame.bin" BINARY\n', encoding="utf-8")
    (psx / "GoodGame.bin").write_bytes(b"\x00" * (12 * 1024 * 1024))
    # Empty 0-byte file
    snes = tmp_path / "snes"
    snes.mkdir()
    (snes / "Corrupt.sfc").write_bytes(b"")
    # Duplicate multi-region titles
    (snes / "Super Metroid (USA).sfc").write_bytes(b"A" * 4096)
    (snes / "Super Metroid (Europe).sfc").write_bytes(b"B" * 4096)

    report = scan_library_health(tmp_path)
    assert report["ok"] is True
    assert report["summary"]["broken_cues"] == 1
    assert report["summary"]["empty_files"] == 1
    assert report["summary"]["duplicate_groups"] == 1
    assert report["summary"]["compressible_disc_count"] == 1
    assert report["summary"]["estimated_compression_savings_bytes"] > 0
    assert 0 <= report["health_score"] < 100


def test_library_doctor_preserves_multidisc_titles_and_normalizes_dotted_versions(tmp_path):
    psx = tmp_path / "psx"
    psx.mkdir()
    (psx / "Final Fantasy VII (USA) (Disc 1).chd").write_bytes(b"1" * 1024)
    (psx / "Final Fantasy VII (USA) (Disc 2).chd").write_bytes(b"2" * 1024)
    report = scan_library_health(tmp_path)
    assert report["summary"]["duplicate_groups"] == 0
    assert classify_release("Game (v1.0).rom").revision == classify_release("Game (v1.0.0).rom").revision


def test_doctor_respects_env_max_files_and_reports_truncation(tmp_path, monkeypatch):
    for i in range(12):
        p = tmp_path / "snes" / f"Game {i} (USA).sfc"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1024)
    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "10")
    res = scan_library_health(tmp_path)
    assert res["ok"] is True
    assert res["truncated"] is True
    assert res["total_files"] == 10
    assert res["max_files"] == 10

    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "50")
    full = scan_library_health(tmp_path)
    assert full["truncated"] is False
    assert full["total_files"] == 12
    assert full["max_files"] == 50


def test_doctor_avoids_false_duplicates_for_folders_tracks_and_variant_tags(tmp_path):
    files = [
        "vic20/Clowns (Japan, USA) (En) (Joystick).a0",
        "vic20/Clowns (Japan, USA) (En) (Paddle).a0",
        "vic20/Cannonball Blitz (Japan, USA) (En)/Cannonball Blitz (Japan, USA) (En).a0",
        "vic20/Cannonball Blitz (Japan, USA) (En)/Cannonball Blitz (Japan, USA) (En).20",
        "gc/Pokemon Colosseum (USA).rvz",
        "gc/Pokemon Colosseum (USA) (Bonus Disc).rvz",
        "psx/Gran Turismo 2 (USA) (Arcade Mode) (Rev 1).chd",
        "psx/Gran Turismo 2 (USA) (Simulation Mode) (Rev 2).chd",
        "dreamcast/Deep Fighter (USA) (Disc 1)/Deep Fighter (USA) (Disc 1) (Track 01).bin",
        "dreamcast/Deep Fighter (USA) (Disc 1)/Deep Fighter (USA) (Disc 1) (Track 02).bin",
        "wii/Sonic The Hedgehog 2 (USA) (SMD) (Virtual Console).wad",
        "wii/Sonic The Hedgehog 2 (USA) (SMS) (Virtual Console).wad",
        "wii/Punch-Out!! (USA) (Rev 1).rvz",
        "wii/Punch-Out!! (USA) (NES) (Virtual Console).wad",
    ]
    for rel in files:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1024)

    res = scan_library_health(tmp_path)
    assert res["duplicate_groups"] == []
    assert res["health_score"] == 100

    # Real duplicate in the platform root (same game, different revision) is still caught
    (tmp_path / "snes").mkdir(exist_ok=True)
    (tmp_path / "snes" / "Super Mario World (USA).sfc").write_bytes(b"a" * 2048)
    (tmp_path / "snes" / "Super Mario World (USA) (Rev 1).sfc").write_bytes(b"b" * 2048)
    res2 = scan_library_health(tmp_path)
    assert len(res2["duplicate_groups"]) == 1
    assert res2["duplicate_groups"][0]["platform"] == "snes"
    assert res2["duplicate_groups"][0]["count"] == 2

def test_revision_cache_reports_unavailable_partial_stale_and_unknown_filenames():
    import time
    from types import SimpleNamespace
    from romarr.revision_upgrades import scan_cached_library

    service = SimpleNamespace(_library_cache=(None, 0, ""), FULL_REFRESH_TTL=60)
    assert scan_cached_library(service)["cache_state"] == "unavailable"
    game = SimpleNamespace(id="1", name="Game", file_name="Game (Beta).zip", platform="snes")
    unknown = SimpleNamespace(id="2", name="Other game", file_name="", platform="snes")
    service._library_cache = ([game, unknown], time.monotonic(), "")
    service._library_partial = False
    result = scan_cached_library(service)
    assert result["cache_state"] == "partial" and result["unclassified_count"] == 1
    assert result["upgradeable_count"] == 1 and not result["availability_checked"]
    service._library_cache = ([game], time.monotonic() - 120, "")
    assert scan_cached_library(service)["cache_state"] == "stale"
    service._library_cache = ([game], time.monotonic(), "one library unavailable")
    assert scan_cached_library(service)["cache_state"] == "partial"
    service._library_cache = ([], time.monotonic(), "")
    assert scan_cached_library(service)["cache_state"] == "current"


def test_doctor_checks_distinct_configured_roots_under_one_cap(tmp_path):
    from romarr.library_doctor import scan_configured_libraries

    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        root.mkdir()
        (root / "game.sfc").write_bytes(b"x")
    service = _doctor_service(first, first, second, first)
    result = scan_configured_libraries(service, max_files=10)
    assert result["ok"] and result["files_checked"] == 2
    assert len(result["roots"]) == 2 and not result["partial"]
    capped = scan_configured_libraries(service, max_files=1)
    assert capped["files_checked"] == 1 and capped["partial"] and capped["truncated"]


def test_doctor_missing_root_is_partial_and_nested_roots_do_not_double_count(tmp_path):
    from romarr.library_doctor import scan_configured_libraries

    parent, child = tmp_path / "library", tmp_path / "library" / "child"
    child.mkdir(parents=True)
    (parent / "a.rom").write_bytes(b"x")
    (child / "b.rom").write_bytes(b"x")
    service = _doctor_service(parent, parent, child, tmp_path / 'missing')
    result = scan_configured_libraries(service, max_files=10)
    assert result["files_checked"] == 2
    assert result["partial"] and len(result["roots"]) == 3
    assert not result["roots"][-1]["ok"]


def test_doctor_reports_failed_stat_and_failed_directory_enumeration(tmp_path, monkeypatch):
    import errno
    import os
    from pathlib import Path

    bad = tmp_path / "bad.rom"
    bad.write_bytes(b"x")
    original_stat = Path.stat
    original_walk = os.walk

    def failed_stat(self, *args, **kwargs):
        if self == bad:
            raise PermissionError(errno.EACCES, "denied")
        return original_stat(self, *args, **kwargs)

    def failed_walk(root, *args, **kwargs):
        yield from original_walk(root, *args, **kwargs)
        kwargs["onerror"](PermissionError(errno.EACCES, "denied", str(root / "private")))

    monkeypatch.setattr(Path, "stat", failed_stat)
    monkeypatch.setattr(os, "walk", failed_walk)
    result = scan_library_health(tmp_path)
    assert result["partial"] and result["files_checked"] == 0
    assert result["files_skipped"] == 1 and result["directory_errors"] == 1


def test_doctor_duplicate_group_count_not_capped(tmp_path):
    for i in range(201):
        (tmp_path / f"Game {i} (USA).rom").write_bytes(b"x")
        (tmp_path / f"Game {i} (Europe).rom").write_bytes(b"x")
    result = scan_library_health(tmp_path)
    assert result["summary"]["duplicate_groups"] == 201
    assert len(result["duplicate_groups"]) == 200

def test_explicit_revision_availability_checks_only_like_for_like_positive_results():
    import time
    from types import SimpleNamespace
    from romarr.revision_upgrades import find_cached_game_upgrades

    game = SimpleNamespace(id="10", file_name="Game (USA) (Rev 1).sfc", platform="snes")
    calls = []

    def search(title, platform):
        calls.append((title, platform))
        return {"platform": platform, "found": 6, "top": [
            {"title": "Game (USA) (Rev 2).zip", "score": 10, "indexer": "fixture"},
            {"title": "Game (Europe) (Rev 3).zip", "score": 10},
            {"title": "Game (USA) (Disc 2) (Rev 3).zip", "score": 10},
            {"title": "Other Game (USA) (Rev 3).zip", "score": 10},
            {"title": "Game (USA) (Rev 3).zip", "score": 0},
        ]}

    service = SimpleNamespace(_library_cache=([game], time.monotonic(), ""),
                              _library_partial=False, search=search)
    report = find_cached_game_upgrades(service, "10")
    assert calls == [("game", "snes")]
    assert [row["title"] for row in report["candidates"]] == ["Game (USA) (Rev 2).zip"]
    assert not report["payload_verified"] and not report["exhaustive"]
    assert report["results_examined"] == 5
    game.file_name = "Game (USA) (Bad Dump).sfc"
    assert [row["title"] for row in find_cached_game_upgrades(service, "10")["candidates"]] == [
        "Game (USA) (Rev 2).zip"]


def test_revision_availability_refuses_stale_or_ambiguous_owned_games_without_search():
    import time
    from types import SimpleNamespace
    from romarr.revision_upgrades import find_cached_game_upgrades

    calls = []
    game = SimpleNamespace(id="10", file_name="Game (Beta).sfc", platform="snes")
    service = SimpleNamespace(_library_cache=([game], time.monotonic() - 1000, ""),
                              FULL_REFRESH_TTL=60, _library_partial=False,
                              search=lambda *args: calls.append(args))
    assert not find_cached_game_upgrades(service, "10")["ok"]
    service._library_cache = ([game, game], time.monotonic(), "")
    assert not find_cached_game_upgrades(service, "10")["ok"]
    assert calls == []


def test_doctor_omits_duplicates_when_descriptor_is_outside_file_cap(tmp_path, monkeypatch):
    import os
    names = ["Game (USA).bin", "Game (Europe).bin", "Game.cue"]
    for name in names[:2]:
        (tmp_path / name).write_bytes(b"track")
    (tmp_path / names[2]).write_text('FILE "Game (Europe).bin" BINARY\n')
    monkeypatch.setattr(os, "walk", lambda *a, **k: iter([(str(tmp_path), [], names)]))
    limited = scan_library_health(tmp_path, max_files=2)
    assert limited["partial"] and limited["files_checked"] == 2
    assert limited["duplicate_groups"] == []
    assert limited["duplicate_detection_complete"] is False
    assert limited["summary"]["duplicate_reclaimable_bytes"] == 0
    full = scan_library_health(tmp_path, max_files=3)
    assert not full["partial"] and full["duplicate_groups"] == []
    assert full["duplicate_detection_complete"] is True


def test_doctor_unlistable_root_fails_but_empty_root_passes(tmp_path, monkeypatch):
    import errno
    import os
    from romarr.library_doctor import scan_configured_libraries

    blocked, empty = tmp_path / "blocked", tmp_path / "empty"
    blocked.mkdir()
    empty.mkdir()
    original = os.walk

    def walk(root, *args, **kwargs):
        if root == blocked:
            kwargs["onerror"](PermissionError(errno.EACCES, "denied", str(root)))
            return
        yield from original(root, *args, **kwargs)

    monkeypatch.setattr(os, "walk", walk)
    assert not scan_library_health(blocked)["ok"]
    assert scan_library_health(empty)["ok"]
    service = _doctor_service(blocked, blocked, empty)
    mixed = scan_configured_libraries(service)
    assert mixed["ok"] and mixed["partial"]
    assert [root["ok"] for root in mixed["roots"]] == [False, True]
    assert mixed["directory_errors"] == 1
    assert mixed["coverage_errors"] == [{"path": str(blocked), "reason": "PermissionError"}]
    service.game_libraries = [({"path": blocked}, None), ({"path": blocked / "missing"}, None)]
    failed = scan_configured_libraries(service)
    assert not failed["ok"] and failed["directory_errors"] == 1
    assert failed["coverage_errors"][0]["reason"] == "PermissionError"


def test_doctor_unavailable_configured_root_does_not_hide_valid_root(tmp_path):
    from types import SimpleNamespace
    from romarr.library_doctor import scan_configured_libraries

    def library_root(cfg):
        if cfg["path"] is None:
            raise TypeError("invalid configured path")
        return cfg["path"]

    (tmp_path / "game.rom").write_bytes(b"x")
    service = SimpleNamespace(library=tmp_path, game_libraries=[
        ({"path": None}, None), ({"path": tmp_path}, None)], library_root=library_root)
    result = scan_configured_libraries(service)
    assert result["ok"] and result["partial"] and result["files_checked"] == 1
    assert [root["ok"] for root in result["roots"]] == [False, True]
    service.game_libraries.pop()
    assert not scan_configured_libraries(service)["ok"]


def test_doctor_inaccessible_root_is_not_missing(tmp_path, monkeypatch):
    from pathlib import Path
    original = Path.stat

    def blocked(self, *args, **kwargs):
        if self == tmp_path:
            raise PermissionError()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", blocked)
    result = scan_library_health(tmp_path)
    assert not result["ok"]
    assert "could not be accessed" in result["error"]
    assert result["directory_errors"] == 1
    assert result["coverage_errors"][0]["reason"] == "PermissionError"


def test_doctor_keeps_missing_tracks_after_access_error(tmp_path, monkeypatch):
    from pathlib import Path
    cue = tmp_path / "Game.cue"
    cue.write_text('FILE "unreadable.bin" BINARY\nFILE "missing.bin" BINARY\nFILE "denied.bin" BINARY\n')
    original = Path.stat

    def blocked(self, *args, **kwargs):
        if self.name in {"unreadable.bin", "denied.bin"}:
            raise PermissionError()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", blocked)
    result = scan_library_health(tmp_path)
    assert result["broken_cues"][0]["missing_tracks"] == ["missing.bin"]
    assert result["files_skipped"] == 1 and result["files_checked"] == 0
    assert result["duplicate_detection_complete"] is False


def test_doctor_duplicate_coverage_incomplete_after_root_limit(tmp_path):
    from romarr.library_doctor import scan_configured_libraries

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "Game (USA).rom").write_bytes(b"x")
    (a / "Game (Europe).rom").write_bytes(b"x")
    (b / "Other.rom").write_bytes(b"x")
    service = _doctor_service(a, a, b)
    result = scan_configured_libraries(service, max_files=2)
    assert result["summary"]["duplicate_groups"] == 0
    assert result["summary"]["duplicate_reclaimable_bytes"] == 0
    assert result["duplicate_detection_complete"] is False


def test_supported_rom_extensions_do_not_change_base_identity():
    from romarr.platforms import all_extensions
    from romarr.revision_upgrades import normalize_base_title

    for suffix in all_extensions():
        assert normalize_base_title("Game (USA)" + suffix) == "game"


def test_doctor_invalid_track_path_does_not_abort_scan(tmp_path):
    cue = tmp_path / "Game.cue"
    cue.write_text('FILE "invalid\x00.bin" BINARY\nFILE "missing.bin" BINARY\n')
    (tmp_path / "Another.rom").write_bytes(b"x")
    result = scan_library_health(tmp_path)
    assert result["ok"]
    assert result["files_skipped"] == 1 and result["files_checked"] == 1
    assert result["broken_cues"][0]["missing_tracks"] == ["missing.bin"]
    assert result["duplicate_detection_complete"] is False
    assert result["coverage_errors"] == [{"path": str(cue), "reason": "ValueError"}]

def test_doctor_reports_nonfile_track_targets_as_broken(tmp_path):
    (tmp_path / "tracks").write_text("file")
    (tmp_path / "directory.bin").mkdir()
    (tmp_path / "Game.cue").write_text('FILE "tracks/disc.bin" BINARY\nFILE "directory.bin" BINARY\n')
    result = scan_library_health(tmp_path)
    assert result["broken_cues"][0]["missing_tracks"] == ["tracks/disc.bin", "directory.bin"]
    assert result["files_skipped"] == 0


def test_single_missing_library_root_has_top_level_partial_flag(tmp_path):
    from types import SimpleNamespace
    from romarr.library_doctor import scan_configured_libraries
    missing = tmp_path / "missing"
    result = scan_configured_libraries(SimpleNamespace(library=missing, game_libraries=[]))
    assert not result["ok"] and result["partial"] is True and result["roots"][0]["partial"]

def test_doctor_does_not_open_nonregular_descriptors(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    import stat
    for name in ("not-regular.cue", "not-regular.gdi", "not-regular.m3u"):
        (tmp_path / name).write_text("fixture")
    (tmp_path / "Good.rom").write_bytes(b"x")
    original_stat = Path.stat
    from romarr import library_doctor
    original_read = library_doctor._read_descriptor

    def fake_stat(self, *args, **kwargs):
        if self.name.startswith("not-regular"):
            return SimpleNamespace(st_mode=stat.S_IFIFO)
        return original_stat(self, *args, **kwargs)

    def safe_read(self, *args, **kwargs):
        assert not self.name.startswith("not-regular"), "nonregular descriptor was opened"
        return original_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setattr(library_doctor, "_read_descriptor", safe_read)
    result = scan_library_health(tmp_path)
    assert result["ok"] and result["files_skipped"] == 3 and result["files_checked"] == 1
    assert not result["duplicate_detection_complete"]


def test_doctor_and_audit_agree_on_disc_track_separators_and_case(tmp_path):
    import os
    from romarr.library_doctor import audit_disc_ownership
    platform = tmp_path / "psx"
    tracks = platform / "Tracks"
    tracks.mkdir(parents=True)
    first = tracks / "Game (USA).bin"
    first.write_bytes(b"track")
    (tracks / "Game (Europe).bin").write_bytes(b"other")
    (platform / "Game.cue").write_text('FILE "tracks\\GAME (usa).BIN" BINARY\n')
    report = scan_library_health(tmp_path)
    assert not report["broken_cues"] and report["duplicate_detection_complete"]
    assert not report["duplicate_groups"]
    owned, complete = audit_disc_ownership(platform)
    assert complete and os.path.normcase(str(first.resolve())) in owned


def test_doctor_bounds_oversized_track_reference_without_retaining_it(tmp_path):
    (tmp_path / "Game.cue").write_text('FILE "' + 'x' * 33000 + '" BINARY\n')
    report = scan_library_health(tmp_path)
    assert report["files_skipped"] == 1 and not report["duplicate_detection_complete"]
    assert report["coverage_errors"][0]["reason"] == "OverflowError"


def test_doctor_excludes_tracks_owned_by_descriptor_in_another_directory(tmp_path):
    platform = tmp_path / "psx"
    sets = platform / "sets"
    sets.mkdir(parents=True)
    (platform / "Game (USA).bin").write_bytes(b"x")
    (platform / "Game (Europe).bin").write_bytes(b"y")
    (sets / "Game.cue").write_text('FILE "../Game (USA).bin" BINARY\nFILE "../Game (Europe).bin" BINARY\n')
    result = scan_library_health(tmp_path)
    assert result["ok"] and not result["broken_cues"]
    assert result["duplicate_detection_complete"]
    assert result["summary"]["duplicate_groups"] == 0
    assert result["summary"]["duplicate_reclaimable_bytes"] == 0

def test_doctor_omits_savings_if_file_cap_leaves_descendant_unvisited(tmp_path, monkeypatch):
    import os
    plat = tmp_path / "psx"
    sets = plat / "sets"
    sets.mkdir(parents=True)
    names = ["Game (USA).bin", "Game (Europe).bin", "note.txt"]
    for name in names:
        (plat / name).write_bytes(b"x")
    (sets / "Game.cue").write_text('FILE "../Game (USA).bin" BINARY\n')
    monkeypatch.setattr(os, "walk", lambda *a, **k: iter([
        (str(tmp_path), ["psx"], []), (str(plat), ["sets"], names),
        (str(sets), [], ["Game.cue"])]))
    result = scan_library_health(tmp_path, max_files=2)
    assert result["truncated"] and not result["duplicate_detection_complete"]
    assert result["summary"]["duplicate_reclaimable_bytes"] == 0
    assert result["duplicate_groups"] == []


def test_doctor_respects_cross_root_descriptor_ownership(tmp_path):
    from romarr.library_doctor import scan_configured_libraries
    plat = tmp_path / "games" / "psx"
    child = plat / "sets"
    child.mkdir(parents=True)
    (plat / "Game (USA).bin").write_bytes(b"x")
    (plat / "Game (Europe).bin").write_bytes(b"y")
    (child / "Game.cue").write_text('FILE "../Game (USA).bin" BINARY\n')
    root = plat.parent
    for roots in ([root, child], [child, root]):
        service = _doctor_service(root, *roots)
        result = scan_configured_libraries(service)
        assert result["files_checked"] == 3
        assert not result["broken_cues"] and result["duplicate_detection_complete"]
        assert result["summary"]["duplicate_groups"] == 0
        assert result["summary"]["duplicate_reclaimable_bytes"] == 0


def test_candidate_resolution_failure_marks_scan_partial(tmp_path, monkeypatch):
    from pathlib import Path
    from romarr.library_doctor import scan_library_health
    platform = tmp_path / "gba"
    platform.mkdir()
    candidate = platform / "Game.gba"
    candidate.write_bytes(b"rom")
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self == candidate:
            raise PermissionError("fixture")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    result = scan_library_health(tmp_path)
    assert result["files_checked"] == 1 and result["partial"]
    assert not result["duplicate_detection_complete"]
    assert result["coverage_errors"] == [{"path": str(candidate), "reason": "PermissionError"}]


def test_doctor_zero_remaining_budget_distinguishes_empty_root(tmp_path):
    from romarr.library_doctor import scan_configured_libraries
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "game.gba").write_bytes(b"a")
    service = _doctor_service(first, first, second)
    report = scan_configured_libraries(service, max_files=1)
    assert report["files_checked"] == 1 and not report["truncated"]
    assert report["duplicate_detection_complete"] and not report["partial"]
    (second / "game.gba").write_bytes(b"b")
    assert scan_configured_libraries(service, max_files=1)["truncated"]


def test_doctor_track_budget_is_shared_across_roots(tmp_path, monkeypatch):
    from romarr import library_doctor
    roots = [tmp_path / "one", tmp_path / "two"]
    for root in roots:
        root.mkdir()
        (root / "list.m3u").write_text("a.bin\nb.bin\n")
    monkeypatch.setattr(library_doctor, "MAX_TRACK_REFERENCES", 3)
    service = _doctor_service(roots[0], *roots)
    report = library_doctor.scan_configured_libraries(service)
    assert report["partial"] and not report["duplicate_detection_complete"]
    assert any(e["reason"] == "OverflowError" for e in report["coverage_errors"])


def test_revision_identity_strips_supported_platform_extensions():
    from romarr.revision_upgrades import _revision_identity
    for extension in (".gg", ".pce", ".ws", ".wsc", ".ngp", ".a26", ".32x", ".pbp", ".wbfs", ".adf", ".d64"):
        assert _revision_identity("Game (USA) (Rev 1)" + extension) == _revision_identity("Game (USA) (Rev 2).zip")
    assert _revision_identity("Game (Europe).gg") != _revision_identity("Game (USA).zip")
    assert _revision_identity("Game (USA) (Rev 1).z64.zip") == _revision_identity("Game (USA).z64")


def test_failed_doctor_report_marks_duplicate_coverage_incomplete(tmp_path):
    report = scan_library_health(tmp_path / "missing")
    assert report["ok"] is False and report["duplicate_detection_complete"] is False


def test_non_strict_oversized_descriptor_returns_no_tracks(tmp_path, monkeypatch):
    import pytest
    from romarr import library_doctor
    monkeypatch.setattr(library_doctor, "MAX_DESCRIPTOR_BYTES", 32)
    for suffix, parser in ((".cue", library_doctor._parse_cue_tracks),
                           (".gdi", library_doctor._parse_gdi_tracks),
                           (".m3u", library_doctor._parse_m3u_tracks)):
        path = tmp_path / ("oversized" + suffix)
        path.write_text("x" * 33)
        assert parser(path) == []
        with pytest.raises(OverflowError):
            parser(path, strict=True)


def test_descriptor_growth_after_stat_is_bounded(tmp_path, monkeypatch):
    from romarr import library_doctor
    path = tmp_path / "Game.cue"
    path.write_text("short")
    monkeypatch.setattr(library_doctor, "MAX_DESCRIPTOR_BYTES", 32)
    original = library_doctor._parse_cue_tracks

    def grow(descriptor, **kwargs):
        descriptor.write_text('FILE "track.bin" BINARY\n' + "REM " + "x" * 64)
        return original(descriptor, **kwargs)

    monkeypatch.setattr(library_doctor, "_parse_cue_tracks", grow)
    result = scan_library_health(tmp_path)
    assert any(entry["reason"] == "OverflowError" for entry in result["coverage_errors"])
    assert result["files_skipped"] == 1
    assert result["duplicate_detection_complete"] is False


def test_hardlinked_duplicates_do_not_estimate_reclaimable_bytes(tmp_path):
    import os
    first = tmp_path / "Game (USA).sfc"
    first.write_bytes(b"same")
    os.link(first, tmp_path / "Game (Europe).sfc")
    result = scan_library_health(tmp_path)
    assert result["files_checked"] == 2
    assert result["summary"]["duplicate_reclaimable_bytes"] == 0


def test_revision_availability_reports_real_search_outage(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    from romarr.app import ROMarr
    from romarr.revision_upgrades import find_cached_game_upgrades

    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda *_: None)
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    game = SimpleNamespace(id="10", file_name="Game (USA) (Rev 1).sfc", platform="snes")
    service._library_cache = ([game], time.monotonic(), "")
    service._library_partial = False

    calls = []
    def offline(_term):
        calls.append(_term)
        raise TimeoutError("fixture")
    service.prowlarr = SimpleNamespace(search=offline)
    service.indexers = []
    report = find_cached_game_upgrades(service, "10")
    assert calls
    assert not report["ok"] and "could not be completed" in report["error"]


def test_malformed_descriptor_does_not_allow_duplicate_savings(tmp_path):
    for name, contents in (
        ("Game.gdi", '2\n1 0 4 2352 track01.bin 0\nmalformed second record\n'),
        ("Game.cue", 'FILE "track01.bin" BINARY\nFILE "missing quote.bin BINARY\n'),
        ("Short.gdi", '2\n1 0 4 2352 track01.bin 0\n'),
    ):
        root = tmp_path / name.replace(".", "-")
        root.mkdir()
        (root / name).write_text(contents)
        (root / "Game (USA).bin").write_bytes(b"x")
        (root / "Game (Europe).bin").write_bytes(b"x")
        result = scan_library_health(root)
        assert result["duplicate_detection_complete"] is False
        assert result["files_skipped"] == 1
        assert result["duplicate_groups"] == []



def test_doctor_includes_saved_root_with_unbuilt_backend(tmp_path):
    """Doctor walks each configured local root, not just live backend instances."""
    from types import SimpleNamespace
    from romarr.library_doctor import scan_configured_libraries
    first, second, ignored = (tmp_path / name for name in ("first", "second", "ignored"))
    for root in (first, second, ignored):
        root.mkdir()
        (root / "game.rom").write_bytes(b"x")
    active = {"path": first}
    saved = [active, {"path": second}, {"path": first}, {"path": ignored, "enable": False}]
    svc = SimpleNamespace(library=first, game_libraries=[(active, object())],
                          store=SimpleNamespace(list_items=lambda _: saved),
                          library_root=lambda cfg: cfg["path"])
    result = scan_configured_libraries(svc)
    assert result["ok"] and not result["partial"]
    assert result["files_checked"] == 2 and len(result["roots"]) == 2


def test_doctor_lossy_descriptor_encoding_disables_duplicate_estimates(tmp_path):
    """Invalid UTF-8 is incomplete ownership, not a renamed track."""
    from romarr.library_doctor import _parse_cue_tracks
    for name, contents in (
        ("bad.cue", b'FILE "track\xff.bin" BINARY'),
        ("bad.gdi", b'1\n1 0 4 2352 track\xff.bin 0'),
        ("bad.m3u", b'track\xff.bin'),
    ):
        root = tmp_path / name
        root.mkdir()
        (root / name).write_bytes(contents)
        (root / "Game (USA).bin").write_bytes(b"x")
        (root / "Game (Europe).bin").write_bytes(b"x")
        report = scan_library_health(root)
        assert not report["duplicate_detection_complete"] and not report["duplicate_groups"]
    cue = tmp_path / "valid.cue"
    cue.write_bytes('FILE "café.bin" BINARY'.encode("utf-8-sig"))
    assert _parse_cue_tracks(cue, strict=True) == ["café.bin"]



def test_doctor_reports_empty_unparseable_descriptors(tmp_path):
    for name in ("empty.cue", "empty.gdi", "empty.m3u", "empty.rom"):
        (tmp_path / name).touch()
    report = scan_library_health(tmp_path)
    assert set(report["empty_files"]) == {"empty.cue", "empty.gdi", "empty.m3u", "empty.rom"}
    assert report["duplicate_detection_complete"] and not report["partial"]
    assert report["files_checked"] == 4 and report["files_skipped"] == 0


def test_doctor_does_not_scan_disabled_saved_roots(tmp_path):
    from types import SimpleNamespace
    from romarr.library_doctor import scan_configured_libraries
    (tmp_path / "game.rom").touch()
    svc = SimpleNamespace(library=tmp_path, game_libraries=[],
                          store=SimpleNamespace(list_items=lambda _: [{"path": tmp_path, "enable": False}]))
    result = scan_configured_libraries(svc)
    assert result["ok"] is False and result["roots"] == []
    assert "no enabled" in result["error"]


def test_linked_descriptor_never_reads_external_contents(tmp_path):
    from romarr import library_doctor
    root = tmp_path / "library"
    root.mkdir()
    outside = tmp_path / "outside.cue"
    outside.write_text('FILE "outside-secret.bin" BINARY\n')
    linked = root / "linked.cue"
    try:
        linked.symlink_to(outside)
    except OSError:
        pytest.skip("symbolic link creation unavailable")
    result = scan_library_health(root)
    assert not result["duplicate_detection_complete"]
    assert result["files_skipped"] == 1
    assert not result["broken_cues"]
    assert library_doctor.audit_disc_ownership(root) == (set(), False)


def test_doctor_does_not_traverse_directory_redirects(tmp_path):
    import os
    import subprocess
    root = tmp_path / "library"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (external / "Game.sfc").write_bytes(b"external")
    linked = root / "redirect"
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(linked), str(external)],
                       check=True, capture_output=True, timeout=15)
    else:
        linked.symlink_to(external, target_is_directory=True)
    report = scan_library_health(root)
    assert report["files_checked"] == 0
    assert not report["duplicate_detection_complete"]


def test_modified_cue_invalidates_duplicate_estimates(tmp_path, monkeypatch):
    from romarr import library_doctor
    cue = tmp_path / "Game.cue"
    cue.write_text('FILE "Game.bin" BINARY\n')
    for filename in ("Game.bin", "Game (USA).bin", "Game (Japan).bin"):
        (tmp_path / filename).write_bytes(b"data")
    original = library_doctor._DiscTrackLookup.resolve

    def modify(self, descriptor, reference):
        track = original(self, descriptor, reference)
        if descriptor == cue:
            cue.write_text('FILE "Game (USA).bin" BINARY\n')
        return track

    monkeypatch.setattr(library_doctor._DiscTrackLookup, "resolve", modify)
    result = scan_library_health(tmp_path)
    assert not result["duplicate_detection_complete"]
    assert result["summary"]["duplicate_reclaimable_bytes"] == 0


def test_descriptor_fdopen_failure_closes_raw_descriptor(tmp_path, monkeypatch):
    import os
    from romarr import library_doctor
    path = tmp_path / "fixture.cue"
    path.write_text('FILE "file.bin" BINARY\n')
    opened = []
    def fail(fd, *args, **kwargs):
        opened.append(fd)
        raise OSError("fixture fdopen failure")
    monkeypatch.setattr(library_doctor.os, "fdopen", fail)
    with pytest.raises(OSError):
        library_doctor._read_descriptor(path)
    with pytest.raises(OSError):
        os.fstat(opened[0])


def test_broken_cue_examples_bounded_without_losing_counts(tmp_path):
    for i in range(201):
        (tmp_path / f"Game {i}.cue").write_text(
            "".join(f'FILE "missing-{j}.bin" BINARY\n' for j in range(40)))
    report = scan_library_health(tmp_path)
    assert report["summary"]["broken_cues"] == 201
    assert len(report["broken_cues"]) == 200
    assert all(len(row["missing_tracks"]) == 32 and row["missing_track_count"] == 40
               for row in report["broken_cues"])


def test_doctor_snapshot_and_server_guard(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from romarr import library_doctor
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    (first / "one.sfc").touch()
    service = SimpleNamespace(library=first, game_libraries=[])
    selection = library_doctor.configured_scan_selection(service)
    service.library = second
    report = library_doctor.scan_configured_libraries(service, max_files=10, _selection=selection)
    assert report["root"] == str(first) and report["total_files"] == 1
    assert library_doctor._SCAN_GUARD.acquire(blocking=False)
    try:
        busy = library_doctor.scan_configured_libraries(service)
        assert not busy["ok"] and busy["busy"] is True
    finally:
        library_doctor._SCAN_GUARD.release()
    assert library_doctor.scan_configured_libraries(service)["root"] == str(second)


def test_disc_reference_validates_components_before_parent_traversal(tmp_path):
    """A collapsed path cannot conceal a redirected or missing directory."""
    import os
    import subprocess
    from romarr.library_doctor import _DiscTrackLookup, audit_disc_ownership
    root = tmp_path / "library"
    root.mkdir()
    (root / "real").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = root / "linked"
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(linked), str(outside)],
                       check=True, capture_output=True, timeout=15)
    else:
        linked.symlink_to(outside, target_is_directory=True)
    track = root / "Track.bin"
    track.write_bytes(b"track")
    cue = root / "Game.cue"
    lookup = _DiscTrackLookup((root,))
    assert lookup.resolve(cue, "real/../Track.bin") == track.resolve()
    with pytest.raises(ValueError, match="Linked"):
        lookup.resolve(cue, "linked/../Track.bin")
    with pytest.raises(OSError):
        lookup.resolve(cue, "missing/../Track.bin")
    with pytest.raises(NotADirectoryError):
        lookup.resolve(cue, "Track.bin/../Track.bin")
    cue.write_text('FILE "linked/../Track.bin" BINARY\n')
    assert audit_disc_ownership(root) == (set(), False)
    assert not scan_library_health(root)["duplicate_detection_complete"]


def test_stable_descriptors_read_across_path_and_handle_stat(tmp_path):
    """Native pathname and handle stamps must accept unchanged descriptors."""
    from romarr.library_doctor import _read_descriptor
    for index in range(201):
        path = tmp_path / f"Game {index}.cue"
        text = 'FILE "missing.bin" BINARY\n'
        path.write_text(text, encoding="utf-8")
        assert _read_descriptor(path, strict=True).splitlines() == text.splitlines()


def test_doctor_allows_disc_references_between_separate_configured_roots(tmp_path):
    from romarr.library_doctor import _DiscTrackLookup, scan_configured_libraries
    discs, tracks, outside = (tmp_path / name for name in ("discs", "tracks", "outside"))
    for root in (discs, tracks, outside):
        root.mkdir()
    for name in ("Game (USA).bin", "Game (Europe).bin"):
        (tracks / name).write_bytes(b"track")
    cue = discs / "Game.cue"
    cue.write_text('FILE "../tracks/Game (USA).bin" BINARY\n')
    for roots in ((discs, tracks), (tracks, discs)):
        service = _doctor_service(discs, *roots)
        result = scan_configured_libraries(service)
        assert result["duplicate_detection_complete"] and not result["broken_cues"]
        assert result["summary"]["duplicate_groups"] == 0
        lookup = _DiscTrackLookup(roots)
        with pytest.raises(ValueError):
            lookup.resolve(cue, "../outside/../tracks/Game (USA).bin")


def test_ownership_audit_refuses_descriptor_changed_after_its_read(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    for name in ("A.bin", "B.bin", "C.bin"):
        (tmp_path / name).write_bytes(b"track")
    first = tmp_path / "First.cue"
    second = tmp_path / "Second.cue"
    first.write_text('FILE "A.bin" BINARY\n')
    second.write_text('FILE "C.bin" BINARY\n')
    parser = doctor._parse_cue_tracks
    observed = []

    def edit_between_reads(path, **kwargs):
        refs = parser(path, **kwargs)
        if observed:
            observed[0].write_text('FILE "B.bin" BINARY\nREM changed after first read\n')
        observed.append(path)
        return refs

    monkeypatch.setattr(doctor, "_parse_cue_tracks", edit_between_reads)
    owned, complete = doctor.audit_disc_ownership(tmp_path)
    assert len(observed) == 2 and len(owned) == 2
    assert complete is False


def test_ownership_audit_refuses_new_descriptor_after_inventory(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    (tmp_path / "A.bin").write_bytes(b"track")
    (tmp_path / "Initial.cue").write_text('FILE "A.bin" BINARY\n')
    parser = doctor._parse_cue_tracks
    def add_descriptor(path, **kwargs):
        refs = parser(path, **kwargs)
        (tmp_path / "New.cue").write_text('FILE "A.bin" BINARY\n')
        return refs
    monkeypatch.setattr(doctor, "_parse_cue_tracks", add_descriptor)
    owned, complete = doctor.audit_disc_ownership(tmp_path)
    assert len(owned) == 1 and not complete


def test_combined_doctor_rechecks_descriptor_from_earlier_root(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir(); second.mkdir()
    for root in (first, second):
        (root / "Game (USA).bin").write_bytes(b"track")
        (root / "Game (Europe).bin").write_bytes(b"track")
    earlier = first / "Prior.cue"
    earlier.write_text('FILE "Game (USA).bin" BINARY\n')
    (second / "Later.cue").write_text('FILE "Game (USA).bin" BINARY\n')
    service = _doctor_service(first, first, second)
    parser = doctor._parse_cue_tracks
    def edit_earlier(path, **kwargs):
        refs = parser(path, **kwargs)
        if path.parent == second:
            earlier.write_text('FILE "Game (Europe).bin" BINARY\nREM changed\n')
        return refs
    monkeypatch.setattr(doctor, "_parse_cue_tracks", edit_earlier)
    report = doctor.scan_configured_libraries(service)
    assert report["partial"] and not report["duplicate_detection_complete"]
    assert report["summary"]["duplicate_groups"] == 0


def test_doctor_rechecks_new_descriptor_after_listing(tmp_path, monkeypatch):
    from pathlib import Path
    from romarr import library_doctor as doctor
    for name in ("Game (USA).bin", "Game (Europe).bin"):
        (tmp_path / name).write_bytes(b"track")
    before = doctor.scan_library_health(tmp_path)
    assert before["duplicate_detection_complete"] and before["summary"]["duplicate_groups"] == 1
    walk = doctor.os.walk
    stamp = doctor._directory_stamp

    def publish_after_listing(*args, **kwargs):
        for item in walk(*args, **kwargs):
            yield item
            if Path(item[0]) == tmp_path:
                (tmp_path / "New.cue").write_text('FILE "Game (USA).bin" BINARY\n')

    # Coarse directory timestamps alone cannot establish a stable listing.
    monkeypatch.setattr(doctor, "_directory_stamp", lambda info: stamp(info)[:2])
    monkeypatch.setattr(doctor.os, "walk", publish_after_listing)
    result = doctor.scan_library_health(tmp_path)
    assert result["ok"] and result["partial"] and not result["duplicate_detection_complete"]
    assert result["summary"]["duplicate_groups"] == 0
    assert result["summary"]["duplicate_reclaimable_bytes"] == 0


def test_combined_doctor_rechecks_new_descriptor_in_earlier_root(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    for root in (first, second):
        for name in ("Game (USA).bin", "Game (Europe).bin"):
            (root / name).write_bytes(b"track")
    service = _doctor_service(first, first, second)
    before = doctor.scan_configured_libraries(service)
    assert before["duplicate_detection_complete"] and before["summary"]["duplicate_groups"] == 2
    scan = doctor.scan_library_health
    stamp = doctor._directory_stamp

    def publish_after_first_scan(root, **kwargs):
        result = scan(root, **kwargs)
        if root == first:
            (first / "New.cue").write_text('FILE "Game (USA).bin" BINARY\n')
        return result

    monkeypatch.setattr(doctor, "_directory_stamp", lambda info: stamp(info)[:2])
    monkeypatch.setattr(doctor, "scan_library_health", publish_after_first_scan)
    result = doctor.scan_configured_libraries(service)
    assert result["ok"] and result["partial"] and not result["duplicate_detection_complete"]
    assert result["summary"]["duplicate_groups"] == 0
    assert result["summary"]["duplicate_reclaimable_bytes"] == 0


def test_ownership_inventory_uses_configured_budget_and_keeps_hard_cap(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    for root in (first, second):
        for name in ("one.bin", "two.bin"):
            (root / name).write_bytes(b"track")
    monkeypatch.setattr(doctor, "DEFAULT_MAX_FILES", 3)
    monkeypatch.setattr(doctor, "MAX_OWNERSHIP_ENTRIES", 5)
    monkeypatch.delenv("ROMARR_DOCTOR_MAX_FILES", raising=False)
    assert doctor.audit_disc_ownership((first, second)) == (set(), False)
    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "5")
    assert doctor.audit_disc_ownership((first, second)) == (set(), True)
    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "100")
    (second / "three.bin").write_bytes(b"track")
    (second / "four.bin").write_bytes(b"track")
    assert doctor.audit_disc_ownership((first, second)) == (set(), False)


def test_ownership_shared_inventory_recheck_spends_each_entry_once(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    (tmp_path / "Game.bin").write_bytes(b"track")
    (tmp_path / "Game.cue").write_text('FILE "Game.bin" BINARY\n')
    (tmp_path / "Other.bin").write_bytes(b"other")
    monkeypatch.setattr(doctor, "MAX_OWNERSHIP_ENTRIES", 3)
    monkeypatch.setattr(doctor, "DEFAULT_MAX_FILES", 3)
    owned, complete = doctor.audit_disc_ownership(tmp_path)
    assert complete
    assert len(owned) == 1
    report = doctor.scan_library_health(tmp_path, max_files=3)
    assert report["duplicate_detection_complete"]


def test_native_reparse_attribute_is_rejected_without_is_junction():
    from types import SimpleNamespace
    from romarr.library_doctor import _linked_path
    import stat
    assert _linked_path(SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400))
    assert not _linked_path(SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0))


def test_audit_ownership_rejects_configuration_changed_during_walk(tmp_path, monkeypatch):
    from romarr import library_doctor
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    service = _doctor_service(first, first)
    def raced_inventory(roots):
        assert roots == (first,)
        service.game_libraries.append(({"path": second}, None))
        return set(), True
    monkeypatch.setattr(library_doctor, "audit_disc_ownership", raced_inventory)
    assert library_doctor.audit_configured_disc_ownership(service, first) == (set(), False)


def test_descriptor_byte_budget_is_shared_across_roots(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        root.mkdir()
        (root / "track.bin").write_bytes(b"track")
        (root / "Game.cue").write_text('FILE "track.bin" BINARY\n')
    monkeypatch.setattr(doctor, "MAX_DESCRIPTOR_SCAN_BYTES", 35)
    result = doctor.scan_configured_libraries(_doctor_service(first, first, second))
    assert result["partial"] and not result["duplicate_detection_complete"]
    assert any(item["reason"] == "OverflowError" for item in result["coverage_errors"])
    owned, complete = doctor.audit_disc_ownership((first, second))
    assert len(owned) == 1 and not complete


def test_cross_root_track_lookup_revalidates_cached_names(tmp_path):
    from romarr.library_doctor import _DiscTrackLookup
    descriptors, tracks = tmp_path / "descriptors", tmp_path / "tracks"
    descriptors.mkdir()
    tracks.mkdir()
    cue = descriptors / "Game.cue"
    cue.write_text('FILE "../tracks/track.bin" BINARY\n')
    track = tracks / "track.bin"
    track.write_bytes(b"track")
    lookup = _DiscTrackLookup((descriptors, tracks))
    assert lookup.resolve(cue, "../tracks/track.bin") == track
    lookup.revalidate([100])
    (tracks / "another.bin").write_bytes(b"other")
    with pytest.raises(OSError, match="directory changed"):
        lookup.revalidate([100])


def test_cross_root_track_lookup_accepts_case_variant_but_rejects_ambiguity(tmp_path):
    from romarr.library_doctor import _DiscTrackLookup, audit_disc_ownership
    descriptors, tracks = tmp_path / "discs", tmp_path / "Tracks"
    descriptors.mkdir()
    tracks.mkdir()
    cue = descriptors / "Game.cue"
    cue.write_text('FILE "../tracks/track.bin" BINARY\n')
    track = tracks / "track.bin"
    track.write_bytes(b"track")
    assert _DiscTrackLookup((descriptors, tracks)).resolve(cue, "../tracks/track.bin") == track.resolve()
    import os
    assert audit_disc_ownership((descriptors, tracks)) == ({os.path.normcase(str(track.resolve()))}, True)
    alias = tmp_path / "tracks"
    if alias.exists():
        return  # Case-insensitive filesystem has no distinct ambiguous sibling.
    alias.mkdir()
    (alias / "track.bin").write_bytes(b"other")
    with pytest.raises(ValueError, match="Ambiguous"):
        _DiscTrackLookup((descriptors, tracks)).resolve(cue, "../tracks/track.bin")
    assert not audit_disc_ownership((descriptors, tracks))[1]


def test_legacy_cue_comment_bytes_do_not_hide_imported_track_ownership(tmp_path):
    import os
    import zipfile
    from romarr.library import import_rom
    from romarr.library_doctor import audit_disc_ownership
    from romarr.platforms import resolve
    archive = tmp_path / "disc.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Game.cue", b'REM legacy \xff comment\nFILE "track.bin" BINARY\n')
        z.writestr("track.bin", b"track")
    library = tmp_path / "library"
    results = import_rom(archive, resolve("psx"), library)
    assert results and all(row.ok for row in results)
    cue = next(library.rglob("Game.cue"))
    track = next(library.rglob("track.bin"))
    assert audit_disc_ownership(library) == ({os.path.normcase(str(track.resolve()))}, True)
    cue.write_bytes(b'FILE "track\xff.bin" BINARY\n')
    assert not audit_disc_ownership(library)[1]


def test_configured_reserved_import_root_cannot_authorize_ownership(tmp_path):
    from romarr import library_doctor as doctor
    reserved = tmp_path / ".romarr-import-archive"
    reserved.mkdir()
    (reserved / "Game.cue").write_text('FILE "../track.bin" BINARY\n')
    (tmp_path / "track.bin").write_bytes(b"track")
    service = _doctor_service(tmp_path, tmp_path, reserved)
    roots, unavailable = doctor.configured_scan_selection(service)
    assert roots == (tmp_path,) and unavailable
    assert not doctor.audit_configured_disc_ownership(service, tmp_path)[1]
    assert not doctor.scan_configured_libraries(service)["duplicate_detection_complete"]


def test_combined_doctor_checks_shared_track_view_once(tmp_path, monkeypatch):
    from romarr import library_doctor as doctor
    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        root.mkdir()
        (root / "track.bin").write_bytes(b"track")
        (root / "Game.cue").write_text('FILE "track.bin" BINARY\n')
    original = doctor._DiscTrackLookup.revalidate
    calls = []

    def count(lookup, budget, checked=None):
        calls.append(len(lookup.cache))
        return original(lookup, budget, checked)

    monkeypatch.setattr(doctor._DiscTrackLookup, "revalidate", count)
    report = doctor.scan_configured_libraries(_doctor_service(first, first, second))
    assert report["duplicate_detection_complete"]
    assert len(calls) == 1 and calls[0] >= 2
