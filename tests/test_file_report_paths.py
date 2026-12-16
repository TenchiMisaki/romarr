"""Adversarial library path replacements must never read or move outside bytes."""
import contextlib
import hashlib
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from romarr import file_reports as reports


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    """Use tiny source/outside files and deferred reviews for deterministic races."""
    root = tmp_path / "library"
    (root / "snes").mkdir(parents=True)
    (root / "snes/game.rom").write_bytes(b"reviewed fixture")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "game.rom").write_bytes(b"outside private fixture")
    seen = []
    monkeypatch.setattr(reports.scanners, "defender_path", lambda: "")
    def scanner(cfg, env, path):
        """Capture snapshot bytes without contacting a real antivirus service."""
        seen.append(path.read_bytes())
        return [], []
    monkeypatch.setattr(reports.scanners, "scan", scanner)
    service = reports.FileReports(lambda: root, tmp_path / "data", lambda: {"clamav_enabled": True}, {})
    pending = []
    def thread(*, target, args, **kwargs):
        """Keep the real review function but run it only when the test requests it."""
        return SimpleNamespace(start=lambda: pending.append(lambda: target(*args)))
    monkeypatch.setattr(reports.threading, "Thread", thread)
    return service, root, outside, seen, pending


def review(fixture):
    """Complete one authentic queued report against its originally recorded root."""
    service, root, outside, seen, pending = fixture
    row = service.submit("snes/game.rom", "malware")
    pending.pop(0)()
    return service._read(row["id"])


def link(path, target, directory=False):
    """Create test links only where supported, preserving Windows privilege skips."""
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if directory and reports.sys.platform == "win32":
            import subprocess
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(target)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if result.returncode == 0:
                return
        pytest.skip("Creating test symlinks requires filesystem support/Windows privilege: " + str(exc))


def swap_directory(path, replacement):
    """Replace a directory unless Windows correctly blocks renaming the pinned handle."""
    saved = path.with_name(path.name + "-saved")
    try:
        path.rename(saved)
    except PermissionError:
        return False
    link(path, replacement, True)
    return True


@pytest.mark.parametrize("replacement_link", [False, True])
def test_root_replaced_after_submission_is_not_rebased(fixture, replacement_link):
    service, root, outside, seen, pending = fixture
    row = service.submit("snes/game.rom", "malware")
    assert service._read(row["id"])["_root_id"] == [root.stat().st_dev, root.stat().st_ino]
    root.rename(root.with_name("original-library"))
    if replacement_link:
        link(root, outside, True)
    else:
        (root / "snes").mkdir(parents=True)
        (root / "snes/game.rom").write_bytes(b"outside private fixture")
    pending.pop(0)()
    assert service._read(row["id"])["status"] == "review-failed"
    assert not seen
    assert (outside / "game.rom").read_bytes() == b"outside private fixture"


def test_parent_link_before_snapshot_is_refused(fixture):
    service, root, outside, seen, pending = fixture
    row = service.submit("snes/game.rom", "malware")
    swap_directory(root / "snes", outside)
    pending.pop(0)()
    assert service._read(row["id"])["status"] == "review-failed"
    assert not seen


@pytest.mark.parametrize("replace_root", [False, True])
def test_directory_replacement_during_snapshot_never_scans_outside(fixture, monkeypatch, replace_root):
    service, root, outside, seen, pending = fixture
    row = service.submit("snes/game.rom", "malware")
    original = reports._PinnedLibrary.open
    replaced = []
    @contextlib.contextmanager
    def raced(self, location):
        """Swap a pinned path after the secure source descriptor has opened."""
        with original(self, location) as source:
            if location[2] == "game.rom" and not replaced:
                replaced.append(swap_directory(root if replace_root else root / "snes", outside))
            yield source
    monkeypatch.setattr(reports._PinnedLibrary, "open", raced)
    pending.pop(0)()
    result = service._read(row["id"])
    assert seen == ([] if replaced[0] else [b"reviewed fixture"])
    assert result["status"] == ("review-failed" if replaced[0] else "no-detections")
    assert (outside / "game.rom").read_bytes() == b"outside private fixture"


def test_final_link_swap_before_secure_open_does_not_read_target(fixture, monkeypatch):
    service, root, outside, seen, pending = fixture
    row = service.submit("snes/game.rom", "malware")
    original = reports._PinnedLibrary.open
    @contextlib.contextmanager
    def raced(self, location):
        """Change the final name after parent validation but before its nofollow open."""
        path = root / "snes/game.rom"
        if path.exists() and not path.is_symlink():
            path.rename(path.with_name("saved.rom"))
            link(path, outside / "game.rom")
        with original(self, location) as source:
            yield source
    monkeypatch.setattr(reports._PinnedLibrary, "open", raced)
    pending.pop(0)()
    assert service._read(row["id"])["status"] == "review-failed"
    assert not seen
    assert (outside / "game.rom").read_bytes() == b"outside private fixture"


def test_content_mutation_during_snapshot_is_not_sent_to_scanners(fixture, monkeypatch):
    service, root, outside, seen, pending = fixture
    row = service.submit("snes/game.rom", "malware")
    original = reports._fd_identity
    calls = []
    def mutate(source):
        """Mutate after copying but before the second descriptor observation."""
        calls.append(1)
        if len(calls) == 2:
            try:
                (root / "snes/game.rom").write_bytes(b"changed fixture contents")
            except PermissionError:
                pass  # Windows final read handle correctly denies concurrent writes.
        return original(source)
    monkeypatch.setattr(reports, "_fd_identity", mutate)
    pending.pop(0)()
    changed = (root / "snes/game.rom").read_bytes() != b"reviewed fixture"
    assert seen == ([] if changed else [b"reviewed fixture"])
    assert service._read(row["id"])["status"] == ("review-failed" if changed else "no-detections")


@pytest.mark.parametrize("action", [
    "quarantine",
    "restore",
])
def test_root_replacement_blocks_both_mutations(fixture, action, request):
    if action == "restore":
        request.getfixturevalue("secure_report_move")
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    if action == "restore":
        service.quarantine(row["id"])
    root.rename(root.with_name("original-library"))
    (root / "snes").mkdir(parents=True)
    (root / "snes/game.rom").write_bytes(b"reviewed fixture")
    with pytest.raises((ValueError, OSError)):
        getattr(service, action)(row["id"])
    assert (root / "snes/game.rom").read_bytes() == b"reviewed fixture"


def _intercept_report_rename(monkeypatch, race):
    """Run the race at the syscall actually used by the production transfer."""
    name = "_windows_rename_handle" if os.name == "nt" else "_move_no_replace"
    original = getattr(reports, name)
    def raced(*args, **kwargs):
        race()
        return original(*args, **kwargs)
    monkeypatch.setattr(reports, name, raced)


@pytest.mark.parametrize("action", ["quarantine", "restore"])
@pytest.mark.parametrize("root_swap", [False, True])
@pytest.mark.usefixtures("secure_report_move")
def test_parent_swap_at_rename_never_moves_outside_known_hash_bytes(fixture, monkeypatch, action, root_swap):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    if action == "restore":
        service.quarantine(row["id"])
    # Even an outside file with the reviewed SHA must remain entirely untouched.
    (outside / "game.rom").write_bytes(b"reviewed fixture")
    if root_swap:
        (outside / "snes").mkdir()
        (outside / "snes/game.rom").write_bytes(b"reviewed fixture")
    outside_before = {p.relative_to(outside).as_posix(): p.read_bytes() for p in outside.rglob("*") if p.is_file()}
    swapped = []
    def race():
        """Race after validation but before the actual confined rename."""
        if not swapped:
            swapped.append(swap_directory(root if root_swap else root / "snes", outside))
    _intercept_report_rename(monkeypatch, race)
    try:
        getattr(service, action)(row["id"])
    except ValueError as exc:
        assert "conflict" in str(exc)
        assert swapped == [True]
        assert service._read(row["id"])["action_conflict"]
    else:
        assert swapped == [False]  # A platform may also deny the attempted swap.
    assert (outside / "game.rom").read_bytes() == b"reviewed fixture"
    assert {p.relative_to(outside).as_posix(): p.read_bytes() for p in outside.rglob("*") if p.is_file()} == outside_before


@pytest.mark.parametrize("action", ["quarantine", "restore"])
@pytest.mark.usefixtures("secure_report_move")
def test_final_symlink_race_moves_link_itself_and_preserves_unproven_bytes(fixture, monkeypatch, action):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    if action == "restore":
        service.quarantine(row["id"])
    source_path = root / (".romarr-file-quarantine/" + row["id"] if action == "restore" else "snes/game.rom")
    destination = root / ("snes/game.rom" if action == "restore" else ".romarr-file-quarantine/" + row["id"])
    saved = source_path.with_name(source_path.name + "-saved")
    attempted = []
    def race():
        """Replace only the final name if the platform allows it."""
        try:
            source_path.rename(saved)
        except PermissionError:
            if os.name != "nt":
                raise
            attempted.append(False)
            return
        attempted.append(True)
        link(source_path, outside / "game.rom")
    _intercept_report_rename(monkeypatch, race)
    if os.name == "nt":
        # The already-reviewed handle, not the new name, is moved on Windows.
        # A permitted symlink replacement is a conflict for either operation.
        try:
            getattr(service, action)(row["id"])
        except ValueError as exc:
            assert "conflict" in str(exc) and attempted == [True]
            result = service._read(row["id"])
            assert result["action_conflict"] and not result["quarantined"]
            assert result["quarantine_state"] == "conflict"
            assert result["sha256"] == row["sha256"]
            with pytest.raises(ValueError):
                service.restore(row["id"])
        else:
            assert attempted == [False]
            assert service._read(row["id"])["quarantined"] == (action == "quarantine")
        assert destination.read_bytes() == b"reviewed fixture"
        assert not saved.exists()
        if attempted == [True]:
            assert source_path.is_symlink()
            assert (outside / "game.rom").read_bytes() == b"outside private fixture"
        else:
            assert not source_path.exists()
    else:
        with pytest.raises(ValueError, match="conflict"):
            getattr(service, action)(row["id"])
        result = service._read(row["id"])
        assert attempted == [True] and result["action_conflict"] and not result["quarantined"]
        assert saved.read_bytes() == b"reviewed fixture"
        with pytest.raises(ValueError):
            service.restore(row["id"])
    assert (outside / "game.rom").read_bytes() == b"outside private fixture"


@pytest.mark.usefixtures("secure_report_move")
@pytest.mark.parametrize("source_reused", [False, True])
def test_final_regular_file_race_does_not_inherit_reviewed_evidence(fixture, monkeypatch, source_reused):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    saved = root / "snes/saved.rom"
    destination = root / ".romarr-file-quarantine" / row["id"]
    attempted = []
    def race():
        """Replace the checked source with different bytes if the host allows it."""
        if attempted:
            if source_reused:
                original.write_bytes(b"concurrent writer")
            return
        try:
            original.rename(saved)
        except PermissionError:
            if os.name != "nt":
                raise
            attempted.append(False)
            return
        attempted.append(True)
        original.write_bytes(b"unreviewed replacement")
    _intercept_report_rename(monkeypatch, race)
    if os.name == "nt":
        result = service.quarantine(row["id"])
        assert attempted in ([False], [True]) and result["quarantined"]
        assert destination.read_bytes() == b"reviewed fixture" and not saved.exists()
        if attempted == [True]:
            assert original.read_bytes() == b"unreviewed replacement"
            with pytest.raises(ValueError, match="destination exists"):
                service.restore(row["id"])
        else:
            assert not original.exists()
    else:
        with pytest.raises(ValueError, match="conflict"):
            service.quarantine(row["id"])
        assert attempted == [True] and saved.read_bytes() == b"reviewed fixture"
        if source_reused:
            assert original.read_bytes() == b"concurrent writer"
            assert destination.read_bytes() == b"unreviewed replacement"
        else:
            assert original.read_bytes() == b"unreviewed replacement"
            assert not destination.exists()
        assert service._read(row["id"])["action_conflict"]


@pytest.mark.usefixtures("secure_report_move")
@pytest.mark.parametrize("action", ["quarantine", "restore", "recovery"])
def test_post_hash_metadata_change_does_not_commit(fixture, monkeypatch, action):
    service, root, _outside, _seen, _pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    held = root / ".romarr-file-quarantine" / row["id"]
    if action == "restore":
        service.quarantine(row["id"])
    if action == "recovery":
        real_save = service._save

        def interrupted(report):
            if report.get("quarantine_state") == "quarantined":
                raise OSError("interrupted journal update")
            real_save(report)

        monkeypatch.setattr(service, "_save", interrupted)
        with pytest.raises(OSError, match="interrupted journal update"):
            service.quarantine(row["id"])
        monkeypatch.setattr(service, "_save", real_save)
    destination = original if action == "restore" else held
    real_stat = reports._PinnedLibrary.regular_entry_stat

    def changed_metadata(pins, location):
        observation = real_stat(pins, location)
        if location[2] != destination.name:
            return observation
        # Simulate an in-place write after hashing, preserving object identity.
        return SimpleNamespace(
            st_mode=observation.st_mode, st_dev=observation.st_dev,
            st_ino=observation.st_ino, st_size=observation.st_size + 1,
            st_mtime_ns=observation.st_mtime_ns, st_ctime_ns=observation.st_ctime_ns)

    monkeypatch.setattr(reports._PinnedLibrary, "regular_entry_stat", changed_metadata)
    if action == "recovery":
        assert service._read(row["id"])["quarantine_state"] == "moving"
    else:
        with pytest.raises(ValueError, match="conflict"):
            getattr(service, action)(row["id"])
        assert service._read(row["id"])["action_conflict"]
    assert destination.read_bytes() == b"reviewed fixture"


@pytest.mark.usefixtures("secure_report_move")
def test_quarantine_remains_restorable_when_original_name_is_reused(fixture, monkeypatch):
    service, root, _outside, _seen, _pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    move = reports._PinnedLibrary.move

    def replace_original_after_move(pins, *args, **kwargs):
        move(pins, *args, **kwargs)
        original.write_bytes(b"new library file")

    monkeypatch.setattr(reports._PinnedLibrary, "move", replace_original_after_move)
    result = service.quarantine(row["id"])
    assert result["quarantined"]
    assert not service._read(row["id"]).get("action_conflict")
    assert original.read_bytes() == b"new library file"
    monkeypatch.setattr(reports._PinnedLibrary, "move", move)
    with pytest.raises(ValueError, match="destination exists"):
        service.restore(row["id"])
    assert original.read_bytes() == b"new library file"
    original.unlink()
    assert not service.restore(row["id"])["quarantined"]
    assert original.read_bytes() == b"reviewed fixture"


@pytest.mark.usefixtures("secure_report_move")
@pytest.mark.parametrize("interrupted", [False, True])
def test_disappearing_original_replacement_does_not_conflict(fixture, monkeypatch, interrupted):
    service, root, _outside, _seen, _pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    held = root / ".romarr-file-quarantine" / row["id"]
    real_move, real_stat, real_save = reports._PinnedLibrary.move, reports._PinnedLibrary.entry_stat, service._save
    state = {"armed": False, "removed": False}

    def install_replacement(pins, *args, **kwargs):
        real_move(pins, *args, **kwargs)
        original.write_bytes(b"replacement")
        state["armed"] = not interrupted

    def disappear_after_stat(pins, location):
        observation = real_stat(pins, location)
        if state["armed"] and location[1] / location[2] == original:
            original.unlink()
            state["armed"] = False
            state["removed"] = True
        return observation

    monkeypatch.setattr(reports._PinnedLibrary, "move", install_replacement)
    monkeypatch.setattr(reports._PinnedLibrary, "entry_stat", disappear_after_stat)
    if interrupted:
        def interrupt_final_write(report):
            if report.get("quarantine_state") == "quarantined":
                raise OSError("fixture interrupted journal")
            real_save(report)
        monkeypatch.setattr(service, "_save", interrupt_final_write)
        with pytest.raises(OSError, match="fixture interrupted journal"):
            service.quarantine(row["id"])
        monkeypatch.setattr(service, "_save", real_save)
        state["armed"] = True
        result = service._read(row["id"])
    else:
        result = service.quarantine(row["id"])
    assert state["removed"] and result["quarantined"] and not result.get("action_conflict")
    assert held.read_bytes() == b"reviewed fixture" and not original.exists()
    monkeypatch.setattr(reports._PinnedLibrary, "move", real_move)
    assert not service.restore(row["id"])["quarantined"]
    assert original.read_bytes() == b"reviewed fixture"


@pytest.mark.usefixtures("secure_report_move")
def test_quarantine_refuses_original_name_link_to_reviewed_object(fixture, monkeypatch):
    service, root, _outside, _seen, _pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    held = root / ".romarr-file-quarantine" / row["id"]
    real_open = reports._PinnedLibrary.open

    def link_original_before_verifying_moved(pins, location, **kwargs):
        if location[1] / location[2] == held and not original.exists():
            os.link(held, original)
        return real_open(pins, location, **kwargs)

    monkeypatch.setattr(reports._PinnedLibrary, "open", link_original_before_verifying_moved)
    with pytest.raises(ValueError, match="conflict"):
        service.quarantine(row["id"])
    assert original.samefile(held)
    assert original.read_bytes() == held.read_bytes() == b"reviewed fixture"
    readback = service._read(row["id"])
    assert not readback["quarantined"] and readback["action_conflict"]


@pytest.mark.usefixtures("secure_report_move")
def test_interrupted_quarantine_recovers_when_original_is_reused(fixture, monkeypatch):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    held = root / ".romarr-file-quarantine" / row["id"]
    real_save = service._save
    def interrupted(report):
        if report.get("quarantine_state") == "quarantined":
            original.write_bytes(b"replacement import")
            raise OSError("simulated interruption before final journal update")
        real_save(report)
    monkeypatch.setattr(service, "_save", interrupted)
    with pytest.raises(OSError, match="simulated interruption"):
        service.quarantine(row["id"])
    monkeypatch.setattr(service, "_save", real_save)
    assert held.read_bytes() == b"reviewed fixture"
    assert original.read_bytes() == b"replacement import"
    recovered = service._read(row["id"])
    assert recovered["quarantine_state"] == "quarantined" and recovered["quarantined"]
    with pytest.raises(ValueError, match="destination exists"):
        service.restore(row["id"])
    assert original.read_bytes() == b"replacement import"
    original.unlink()
    assert not service.restore(row["id"])["quarantined"]
    assert original.read_bytes() == b"reviewed fixture"


@pytest.mark.usefixtures("secure_report_move")
def test_destination_race_never_overwrites_either_file(fixture, monkeypatch):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    destination = root / ".romarr-file-quarantine" / row["id"]
    def race():
        """Create a new destination after the caller's absence check."""
        destination.write_bytes(b"keep raced destination")
    _intercept_report_rename(monkeypatch, race)
    with pytest.raises(OSError):
        service.quarantine(row["id"])
    assert destination.read_bytes() == b"keep raced destination"
    assert (root / "snes/game.rom").read_bytes() == b"reviewed fixture"


@pytest.mark.parametrize("replace_root", [False, True])
@pytest.mark.usefixtures("secure_report_move")
def test_interrupted_recovery_never_hashes_a_replaced_path(fixture, monkeypatch, replace_root):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    assert row.get("sha256"), row
    service.quarantine(row["id"])
    row = service._read(row["id"])
    row["quarantine_state"] = "moving"
    service._save(row)
    if replace_root:
        root.rename(root.with_name("original-library"))
        link(root, outside, True)
    else:
        held = root / ".romarr-file-quarantine" / row["id"]
        held.rename(held.with_name("saved"))
        link(held, outside / "game.rom")
    def forbidden(source):
        """An unsafe recovery path must fail before reading any bytes."""
        raise AssertionError("Recovery attempted to hash a replaced path")
    monkeypatch.setattr(reports, "_digest", forbidden)
    assert service._read(row["id"])["quarantine_state"] == "moving"
    assert (outside / "game.rom").read_bytes() == b"outside private fixture"


def test_limits_exceeded_is_incomplete_not_a_malware_detection(fixture, monkeypatch):
    def limited(*args):
        """A real ClamAV limit heuristic reports incomplete scanning, not malware."""
        return [reports.scanners.Finding("snapshot", "Heuristics.Limits.Exceeded.MaxFileSize")], []
    monkeypatch.setattr(reports.scanners, "scan", limited)
    result = review(fixture)
    assert result["status"] == "needs-review"
    assert result["scanners"][0]["status"] == "incomplete"
    assert "not malware" in result["scanners"][0]["detail"]


def test_windows_parent_aliases_are_rejected_before_open(monkeypatch):
    """DOS normalization must not reinterpret a trailing-space component as traversal."""
    monkeypatch.setattr(reports.sys, "platform", "win32")
    for path in ("snes/.. /secret", "snes/game.rom.", "snes/game.rom "):
        with pytest.raises(ValueError, match="aliases"):
            reports._parts(path)


@pytest.mark.parametrize("signature,status", [("Eicar-Test-Signature", "antivirus-test-fixture"), ("Known.Threat", "detection-reported")])
def test_scan_limits_do_not_erase_real_evidence_or_turn_eicar_into_malware(fixture, monkeypatch, signature, status):
    """Keep genuine signatures distinct from scan-limit heuristics in mixed results."""
    def limited(*args):
        return [reports.scanners.Finding("snapshot", signature), reports.scanners.Finding("snapshot", "Heuristics.Limits.Exceeded.MaxScanSize")], []
    monkeypatch.setattr(reports.scanners, "scan", limited)
    result = review(fixture)
    assert result["status"] == status
    engine = result["scanners"][0]
    assert engine["signatures"] == [signature]
    assert engine["incomplete"] is True
    assert engine["limit_signatures"] == ["Heuristics.Limits.Exceeded.MaxScanSize"]


@pytest.mark.parametrize("filename", ["game.rom", "game-\U0001f3ae.rom"])
@pytest.mark.usefixtures("secure_report_move")
def test_quarantine_restore_round_trip_preserves_reviewed_bytes(fixture, filename):
    """Positive proof exercises both moves, including a supplementary UTF-16 name."""
    service, root, _outside, _seen, pending = fixture
    (root / "snes/game.rom").rename(root / "snes" / filename)
    row = service.submit("snes/" + filename, "malware")
    pending.pop(0)()
    result = service.quarantine(row["id"])
    assert result["quarantined"]
    assert not (root / "snes" / filename).exists()
    result = service.restore(row["id"])
    assert not result["quarantined"]
    assert (root / "snes" / filename).read_bytes() == b"reviewed fixture"


def test_windows_stat_identity_ignores_incompatible_ctime_only(monkeypatch):
    """Windows retains inode, size and mtime checks across stat/fstat variants."""
    monkeypatch.setattr(reports.sys, "platform", "win32")
    first = SimpleNamespace(st_dev=1, st_ino=2, st_size=3, st_mtime_ns=4, st_ctime_ns=5)
    other = SimpleNamespace(**(vars(first) | {"st_ctime_ns": 999}))
    assert reports._stat_identity(first) == reports._stat_identity(other)
    other.st_ino = 999
    assert reports._stat_identity(first) != reports._stat_identity(other)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows read-handle sharing proof")
def test_windows_pinned_read_handle_allows_confined_rename(tmp_path, monkeypatch):
    root = tmp_path / "library"
    (root / "snes").mkdir(parents=True)
    (root / "snes/game.rom").write_bytes(b"reviewed fixture")

    with reports._PinnedLibrary(root) as pinned:
        source = pinned.parent("snes/game.rom")
        destination = pinned.parent(
            ".romarr-file-quarantine/snes/game.rom", create_quarantine=True,
            create_windows_parents=True)
        with pinned.open(source, deleting=True) as opened:
            assert opened.read() == b"reviewed fixture"
            expected = reports._fd_identity(opened)
            original_stat = os.stat
            def restricted_stat(path, *args, **kwargs):
                if isinstance(path, (str, Path)) and Path(path) == root / "snes/game.rom":
                    raise PermissionError("fixture path stat sharing failure")
                return original_stat(path, *args, **kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(reports.os, "stat", restricted_stat)
                assert reports._stat_identity(pinned.regular_entry_stat(source)) == expected
                pinned.move(source, destination, opened=opened)

    assert not (root / "snes/game.rom").exists()
    assert (root / ".romarr-file-quarantine/snes/game.rom").read_bytes() == b"reviewed fixture"


@pytest.mark.skipif(os.name != "nt", reason="Native Windows read-only handle proof")
def test_windows_pinned_plain_read_accepts_read_only_file(tmp_path):
    root = tmp_path / "library"
    file = root / "snes/game.rom"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"read-only fixture")
    file.chmod(stat.S_IREAD)
    try:
        with reports._PinnedLibrary(root) as pinned:
            with pinned.open(pinned.parent("snes/game.rom")) as opened:
                assert opened.read() == b"read-only fixture"
    finally:
        file.chmod(stat.S_IWRITE)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows directory-handle rename proof")
def test_windows_native_rename_survives_both_parent_replacements(tmp_path):
    """Even rename-permitting parent handles must never redirect either side outside."""
    import ctypes
    from ctypes import wintypes
    source, destination, outside = [tmp_path / name for name in ("source", "destination", "outside")]
    for path in (source, destination, outside):
        path.mkdir()
    (source / "game.rom").write_bytes(b"reviewed fixture")
    (outside / "game.rom").write_bytes(b"reviewed fixture")
    (outside / "held.rom").write_bytes(b"outside protected destination")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    handles = []
    try:
        for directory in (source, destination):
            handle = create(str(directory), 0xa0, 7, None, 3, 0x02200000, None)
            assert handle != wintypes.HANDLE(-1).value
            handles.append(handle)
        assert swap_directory(source, outside)
        assert swap_directory(destination, outside)
        reports._move_no_replace("game.rom", "held.rom", source_dir_fd=handles[0], destination_dir_fd=handles[1])
        assert not (tmp_path / "source-saved/game.rom").exists()
        assert (tmp_path / "destination-saved/held.rom").read_bytes() == b"reviewed fixture"
        assert (outside / "game.rom").read_bytes() == b"reviewed fixture"
        assert (outside / "held.rom").read_bytes() == b"outside protected destination"
    finally:
        for handle in reversed(handles):
            close(handle)


@pytest.mark.skipif(os.name == "nt", reason="Android dirfd simulation requires POSIX filesystem APIs")
def test_android_private_anchor_never_opens_filesystem_root(tmp_path, monkeypatch):
    """Android's private native anchor works when SELinux denies opening '/'."""
    import json
    anchor = tmp_path / "app-files"
    root = anchor / "library"
    root.mkdir(parents=True)
    monkeypatch.setattr(reports.sys, "platform", "android")
    monkeypatch.setenv("ROMARR_ANDROID_FILES_ROOT", str(anchor))
    monkeypatch.setenv("ROMARR_ANDROID_FILES_ID", json.dumps([anchor.stat().st_dev, anchor.stat().st_ino]))
    from threading import get_ident

    original = os.open
    test_thread = get_ident()
    opened = []
    def guarded(path, *args, **kwargs):
        """Simulate Android policy only for the thread running this test."""
        if get_ident() == test_thread:
            opened.append(str(path))
            if str(path) == "/":
                raise PermissionError("SELinux filesystem root denied")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(os, "open", guarded)
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {guarded})
    with reports._PinnedLibrary(root) as pins:
        assert pins.root_id == [root.stat().st_dev, root.stat().st_ino]
    assert opened == [str(anchor), "library"]


@pytest.mark.skipif(os.name == "nt", reason="Android dirfd simulation requires POSIX filesystem APIs")
@pytest.mark.parametrize("invalid", ["missing", "identity", "outside"])
def test_android_anchor_is_native_identified_and_contains_library(tmp_path, monkeypatch, invalid):
    """Missing trust, replaced app storage and external library paths fail closed."""
    import json
    anchor = tmp_path / "app-files"
    anchor.mkdir()
    root = anchor / "library"
    root.mkdir()
    monkeypatch.setattr(reports.sys, "platform", "android")
    monkeypatch.setenv("ROMARR_ANDROID_FILES_ROOT", "" if invalid == "missing" else str(anchor))
    identity = [anchor.stat().st_dev, anchor.stat().st_ino]
    monkeypatch.setenv("ROMARR_ANDROID_FILES_ID", json.dumps([0, 0] if invalid == "identity" else identity))
    with pytest.raises(ValueError):
        with reports._PinnedLibrary(tmp_path if invalid == "outside" else root):
            pass


@pytest.mark.usefixtures("secure_report_move")
def test_interrupted_quarantine_rechecks_original_after_hash(fixture, monkeypatch):
    service, root, outside, seen, pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    held = root / ".romarr-file-quarantine" / row["id"]
    real_save = service._save
    def interrupted(report):
        if report.get("quarantine_state") == "quarantined":
            original.write_bytes(b"replacement import")
            raise OSError("interrupted journal update")
        real_save(report)
    monkeypatch.setattr(service, "_save", interrupted)
    with pytest.raises(OSError, match="interrupted journal update"):
        service.quarantine(row["id"])
    monkeypatch.setattr(service, "_save", real_save)
    real_digest = reports._digest
    def raced_digest(source):
        value = real_digest(source)
        original.unlink()
        os.link(held, original)
        return value
    monkeypatch.setattr(reports, "_digest", raced_digest)
    recovered = service._read(row["id"])
    assert recovered["quarantine_state"] == "moving"
    assert original.samefile(held)
    assert original.read_bytes() == held.read_bytes() == b"reviewed fixture"


@pytest.mark.usefixtures("secure_report_move")
@pytest.mark.parametrize("interrupted", [False, True])
def test_quarantine_refuses_linked_original_replacement(fixture, monkeypatch, interrupted):
    service, root, outside, _seen, _pending = fixture
    row = review(fixture)
    original = root / "snes/game.rom"
    held = root / ".romarr-file-quarantine" / row["id"]
    target = outside / "game.rom"
    move = reports._PinnedLibrary.move

    def replace_after_move(pins, *args, **kwargs):
        move(pins, *args, **kwargs)
        if interrupted:
            # Crash after the durable moving journal and rename, before finalization.
            link(original, target)
            raise OSError("interrupted move")
        link(original, target)

    monkeypatch.setattr(reports._PinnedLibrary, "move", replace_after_move)
    if interrupted:
        with pytest.raises(OSError, match="interrupted move"):
            service.quarantine(row["id"])
        recovered = service._read(row["id"])
        assert recovered["quarantine_state"] == "moving"
    else:
        with pytest.raises(ValueError, match="conflict"):
            service.quarantine(row["id"])
        assert service._read(row["id"])["action_conflict"]
    assert held.read_bytes() == b"reviewed fixture"
    assert original.is_symlink() and target.read_bytes() == b"outside private fixture"
