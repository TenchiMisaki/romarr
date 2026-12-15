"""A good import stays a success when its staging folder lingers (#547)."""

from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path

from romarr import library
from romarr.library import import_rom, only_releasing_files, remove_staging, staging_dir
from romarr.platforms import resolve


def test_cleanup_failure_after_publish_is_not_an_import_failure(tmp_path, monkeypatch):
    download = tmp_path / "dl" / "Game (USA).gba"
    download.parent.mkdir()
    download.write_bytes(b"\x01" * 4096)
    root = tmp_path / "roms"

    real_rmtree = shutil.rmtree

    def stubborn_rmtree(path, ignore_errors=False, **kwargs):
        # The filesystem keeps a hidden copy of the published file, the way
        # Unraid's shfs and NFS silly rename do.
        folder = Path(path)
        for entry in folder.iterdir():
            if not entry.name.startswith(".fuse_hidden"):
                entry.unlink()
        (folder / ".fuse_hidden00000f2b00000009").write_bytes(b"x")

    monkeypatch.setattr(library.shutil, "rmtree", stubborn_rmtree)
    monkeypatch.setattr(library.time, "sleep", lambda _s: None)
    results = import_rom(download, resolve("gba"), root)
    monkeypatch.setattr(library.shutil, "rmtree", real_rmtree)

    assert len(results) == 1 and results[0].ok, results[0].reason
    published = root / "gba" / "Game (USA).gba"
    assert published.read_bytes() == b"\x01" * 4096
    leftovers = [p for p in (root / "gba").iterdir() if p.name.startswith(".romarr-import-")]
    assert leftovers and only_releasing_files(leftovers[0])


def test_staging_dir_is_removed_normally(tmp_path):
    with staging_dir(tmp_path) as staging:
        (Path(staging) / "a.bin").write_bytes(b"a")
    assert not Path(staging).exists()


def test_staging_dir_never_masks_the_real_error(tmp_path):
    try:
        with staging_dir(tmp_path):
            raise ValueError("empty ROM payload")
    except ValueError as exc:
        assert str(exc) == "empty ROM payload"


def test_only_releasing_files(tmp_path):
    folder = tmp_path / ".romarr-import-x"
    folder.mkdir()
    assert not only_releasing_files(folder)
    (folder / ".nfs000000001").write_bytes(b"x")
    assert only_releasing_files(folder)
    (folder / "Game.gba").write_bytes(b"x")
    assert not only_releasing_files(folder)
    assert remove_staging(folder)


def test_health_classifies_released_stages_and_cleans_only_with_native_handles(tmp_path):
    from romarr.health import orphan_folders

    root = tmp_path / "roms"
    done = root / "gba" / ".romarr-import-done"
    done.mkdir(parents=True)
    (done / ".fuse_hidden0001").write_bytes(b"x")
    stopped = root / "gba" / ".romarr-import-stopped"
    stopped.mkdir()
    (stopped / "Game.gba").write_bytes(b"x")
    old = time.time() - 7 * 3600
    for folder in (done, stopped):
        os.utime(folder, (old, old))

    class Service:
        game_libraries = [({"path": str(root)}, None)]

        @staticmethod
        def library_root(cfg):
            return Path(cfg["path"])

    found = orphan_folders(Service())
    if os.name == "nt":
        assert [Path(r["path"]).name for r in found["staging"]] == [".romarr-import-stopped"]
        assert not done.exists()
    else:
        by_name = {Path(r["path"]).name: r["released"] for r in found["staging"]}
        assert by_name == {".romarr-import-done": True, ".romarr-import-stopped": False}
        assert (done / ".fuse_hidden0001").read_bytes() == b"x"


def test_health_leaves_reusable_unpack_stages_to_the_importer(tmp_path):
    """A stable unpack folder may be claimed after Health checks ownership."""
    from romarr.health import orphan_folders
    from romarr.repack_unpack import staging_key

    root = tmp_path / "roms"
    stage = root / "gba" / staging_key("fixture")
    stage.mkdir(parents=True)
    (stage / ".nfs000001").write_bytes(b"x")
    old = time.time() - 7 * 3600
    os.utime(stage, (old, old))

    class Service:
        game_libraries = [({"path": str(root)}, None)]

        @staticmethod
        def library_root(cfg):
            return Path(cfg["path"])

    found = orphan_folders(Service())
    assert stage.exists()
    assert found["staging"][0]["released"] is True


def test_health_does_not_remove_staging_directory_with_release_name(tmp_path):
    from romarr.health import orphan_folders
    from types import SimpleNamespace

    root = tmp_path / "roms"
    stage = root / "gba" / ".romarr-import-stopped"
    embedded = stage / ".nfs000001"
    embedded.mkdir(parents=True)
    unpublished = embedded / "Game.gba"
    unpublished.write_bytes(b"unpublished")
    old = time.time() - 7 * 3600
    os.utime(stage, (old, old))
    service = SimpleNamespace(game_libraries=[({"path": str(root)}, None)],
                              library_root=lambda cfg: Path(cfg["path"]))
    found = orphan_folders(service)
    assert unpublished.read_bytes() == b"unpublished"
    assert found["staging"][0]["released"] is False

def test_completed_stage_retains_classification_when_parent_removal_fails(tmp_path, monkeypatch):
    from romarr.library import remove_released_staging
    stage = tmp_path / ".romarr-import-finished"
    stage.mkdir()
    (stage / ".nfs000001").write_bytes(b"x")
    original = library._remove_empty_release_stage

    def blocked(*args):
        raise PermissionError()

    monkeypatch.setattr(library, "_remove_empty_release_stage", blocked)
    assert not remove_released_staging(stage)
    assert only_releasing_files(stage)
    monkeypatch.setattr(library, "_remove_empty_release_stage", original)
    if os.name == "nt":
        assert remove_released_staging(stage)
        assert not stage.exists()
    else:
        assert not remove_released_staging(stage)
        assert (stage / ".nfs000001").read_bytes() == b"x"
        assert not (stage / ".romarr-release-cleanup").exists()


def test_health_does_not_clean_external_linked_roms(tmp_path, monkeypatch):
    from romarr.health import orphan_folders
    from types import SimpleNamespace
    root = tmp_path / "roms"
    platform = root / "gba"
    platform.mkdir(parents=True)
    external = tmp_path / "other"
    external.mkdir()
    stage = external / ".romarr-import-external"
    stage.mkdir()
    (stage / ".nfs000001").write_bytes(b"x")
    old = time.time() - 7 * 3600
    os.utime(stage, (old, old))
    # A mocked listing models the junction/symlink without requiring privileges
    # to create a real directory link on every platform.
    from romarr import health
    original_listing = health._listing
    original_resolve = Path.resolve
    linked = platform / "roms"

    def listing(path, limit):
        return original_listing(external if path == linked else path, limit)

    def resolved(self, *args, **kwargs):
        return external if self == linked else original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(health, "_listing", listing)
    monkeypatch.setattr(Path, "resolve", resolved)
    service = SimpleNamespace(game_libraries=[({"path": str(root)}, None)],
                              library_root=lambda cfg: Path(cfg["path"]))
    result = orphan_folders(service)
    assert stage.exists() and result["staging"] == []

def test_release_cleanup_refuses_replaced_stage(tmp_path):
    stage = tmp_path / ".romarr-import-finished"
    stage.mkdir()
    (stage / ".nfs-old").write_bytes(b"original")
    observed = stage.lstat()
    previous = tmp_path / "previous"
    stage.rename(previous)
    stage.mkdir()
    replacement = stage / ".nfs-new"
    replacement.write_bytes(b"replacement")
    assert not library.remove_released_staging(stage, expected=(observed.st_dev, observed.st_ino))
    assert replacement.read_bytes() == b"replacement"
    assert (previous / ".nfs-old").read_bytes() == b"original"


def test_release_cleanup_pins_parent_and_stage_during_enumeration(tmp_path, monkeypatch):
    parent = tmp_path / "parent"
    stage = parent / ".romarr-import-finished"
    stage.mkdir(parents=True)
    placeholder = stage / ".nfs-original"
    placeholder.write_bytes(b"original")
    previous = tmp_path / "previous"
    scan = library._release_stage_entries

    def replace_after_snapshot(location):
        result = scan(location)
        try:
            parent.rename(previous)
        except OSError:
            # Native Windows pins actively deny the rename.
            assert os.name == "nt"
            return result
        stage.mkdir(parents=True)
        (stage / ".nfs-replacement").write_bytes(b"replacement")
        return result

    monkeypatch.setattr(library, "_release_stage_entries", replace_after_snapshot)
    result = library.remove_released_staging(stage)
    if previous.exists():
        assert not result
        assert (stage / ".nfs-replacement").read_bytes() == b"replacement"
        assert (previous / stage.name / placeholder.name).read_bytes() == b"original"
    elif os.name == "nt":
        assert result and not stage.exists()
    else:
        # POSIX does not even enumerate entries for automatic deletion when
        # exclusive mutation control cannot be proved.
        assert not result
        assert placeholder.read_bytes() == b"original"

def test_health_never_reclaims_active_random_import_stage(tmp_path):
    from types import SimpleNamespace
    from romarr.health import orphan_folders
    root = tmp_path / "roms"
    platform = root / "gba"
    platform.mkdir(parents=True)
    service = SimpleNamespace(game_libraries=[({"path": str(root)}, None)],
                              library_root=lambda cfg: Path(cfg["path"]))
    with staging_dir(platform) as active:
        stage = Path(active)
        placeholder = stage / ".nfs-owned"
        placeholder.write_bytes(b"owned")
        old = time.time() - 7 * 3600
        os.utime(stage, (old, old))
        assert not library.remove_released_staging(stage)
        assert orphan_folders(service)["staging"] == []
        assert placeholder.read_bytes() == b"owned"


def test_stalled_release_cleanup_does_not_block_imports_or_duplicate_claims(tmp_path, monkeypatch):
    stage = tmp_path / ".romarr-import-finished"
    stage.mkdir()
    (stage / ".nfs-pending").write_bytes(b"pending")
    entered, release, admitted = threading.Event(), threading.Event(), threading.Event()
    completed = []

    def slow_cleanup(folder, *, expected):
        entered.set()
        assert release.wait(10)
        return True

    def independent_import():
        with staging_dir(tmp_path):
            admitted.set()

    monkeypatch.setattr(library, "_remove_released_staging", slow_cleanup)
    cleanup = threading.Thread(target=lambda: completed.append(library.remove_released_staging(stage)))
    importer = threading.Thread(target=independent_import)
    cleanup.start()
    try:
        assert entered.wait(3)
        importer.start()
        assert admitted.wait(3), "cleanup of one share blocked an unrelated import"
        assert not library.remove_released_staging(stage)
    finally:
        release.set()
        cleanup.join(5)
        if importer.ident is not None:
            importer.join(5)
    assert completed == [True]
    assert not cleanup.is_alive() and not importer.is_alive()
    # The claim is released even when the prior cleanup has finished.
    assert library.remove_released_staging(stage)


def test_health_does_not_label_empty_stage_as_interrupted_or_delete_it(tmp_path):
    from types import SimpleNamespace
    from romarr.health import _check_orphans, orphan_folders
    root = tmp_path / "roms"
    stage = root / "gba" / ".romarr-import-empty"
    stage.mkdir(parents=True)
    old = time.time() - 7 * 3600
    os.utime(stage, (old, old))
    service = SimpleNamespace(game_libraries=[({"path": str(root)}, None)],
                              library_root=lambda cfg: Path(cfg["path"]))
    assert orphan_folders(service)["staging"][0]["empty"]
    assert [f["id"] for f in _check_orphans(service, {})] == ["orphans:empty-staging"]
    assert stage.exists()
