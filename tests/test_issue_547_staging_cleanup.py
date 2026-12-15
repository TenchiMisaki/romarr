"""A good import stays a success when its staging folder lingers (#547)."""

from __future__ import annotations

import os
import shutil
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

    real_cleanup = library._clear_verified_stage

    def stubborn_cleanup(path, identity):
        # The filesystem keeps a hidden copy of the published file, the way
        # Unraid's shfs and NFS silly rename do.
        folder = Path(path)
        for entry in folder.iterdir():
            if not entry.name.startswith(".fuse_hidden"):
                entry.unlink()
        (folder / ".fuse_hidden00000f2b00000009").write_bytes(b"x")
        return False

    monkeypatch.setattr(library, "_clear_verified_stage", stubborn_cleanup)
    monkeypatch.setattr(library.time, "sleep", lambda _s: None)
    results = import_rom(download, resolve("gba"), root)
    monkeypatch.setattr(library, "_clear_verified_stage", real_cleanup)

    assert len(results) == 1 and results[0].ok, results[0].reason
    published = root / "gba" / "Game (USA).gba"
    assert published.read_bytes() == b"\x01" * 4096
    leftovers = [p for p in (root / "gba").iterdir() if p.name.startswith(".romarr-import-")]
    assert leftovers and only_releasing_files(leftovers[0])


def test_staging_dir_is_removed_normally(tmp_path):
    with staging_dir(tmp_path) as staging:
        (Path(staging) / "a.bin").write_bytes(b"a")
    assert not Path(staging).exists()


def test_staging_cleanup_preserves_replacement_before_exit(tmp_path):
    with staging_dir(tmp_path) as staging:
        stage = Path(staging)
        original = stage.with_name("renamed-original")
        (stage / "old.bin").write_bytes(b"owned")
        stage.rename(original)
        stage.mkdir()
        (stage / "new.bin").write_bytes(b"unrelated")
    assert (original / "old.bin").read_bytes() == b"owned"
    assert (stage / "new.bin").read_bytes() == b"unrelated"


def test_staging_cleanup_rechecks_identity_between_retries(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    identity = (stage.stat().st_dev, stage.stat().st_ino)
    calls = []
    def replace_during_cleanup(path, identity):
        calls.append(path)
        path.rename(path.with_name("renamed-original"))
        path.mkdir()
        (path / "new.bin").write_bytes(b"unrelated")
        return False
    monkeypatch.setattr(library, "_clear_verified_stage", replace_during_cleanup)
    assert not remove_staging(stage, expected_identity=identity, delay=0)
    assert len(calls) == 1
    assert (stage / "new.bin").read_bytes() == b"unrelated"


def test_staging_cleanup_pins_identity_before_recursive_removal(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "old.bin").write_bytes(b"owned")
    identity = (stage.stat().st_dev, stage.stat().st_ino)
    original = tmp_path / "renamed-original"

    def replace():
        stage.rename(original)
        stage.mkdir()
        (stage / "new.bin").write_bytes(b"unrelated")

    if os.name == "nt":
        from romarr import file_reports
        real = file_reports._windows_handle
        def raced(path, *args, **kwargs):
            if Path(path) == stage and not original.exists():
                replace()
            return real(path, *args, **kwargs)
        monkeypatch.setattr(file_reports, "_windows_handle", raced)
    else:
        real = os.open
        def raced(path, *args, **kwargs):
            if path == stage and not original.exists():
                replace()
            return real(path, *args, **kwargs)
        monkeypatch.setattr(library.os, "open", raced)

    assert not remove_staging(stage, expected_identity=identity, attempts=1)
    assert (stage / "new.bin").read_bytes() == b"unrelated"
    assert (original / "old.bin").read_bytes() == b"owned"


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


def test_health_classifies_possible_released_stages_without_deleting(tmp_path):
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

def test_release_like_unpublished_payload_is_preserved(tmp_path):
    from romarr.health import _check_orphans, orphan_folders
    from types import SimpleNamespace
    root = tmp_path / "roms"
    stage = root / "gba" / ".romarr-import-stopped"
    stage.mkdir(parents=True)
    payload = stage / ".smbdelete.sfc"
    payload.write_bytes(b"unpublished")
    old = time.time() - 7 * 3600
    os.utime(stage, (old, old))
    service = SimpleNamespace(game_libraries=[({"path": str(root)}, None)],
                              library_root=lambda cfg: Path(cfg["path"]))
    assert orphan_folders(service)["staging"][0]["released"]
    findings = _check_orphans(service, {})
    assert any("cannot confirm" in f["explanation"] for f in findings)
    assert payload.read_bytes() == b"unpublished"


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
        assert orphan_folders(service)["staging"] == []
        assert placeholder.read_bytes() == b"owned"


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
