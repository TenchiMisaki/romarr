"""Fork-specific test isolation and platform capability fixtures."""

import pytest


@pytest.fixture(scope="session", autouse=True)
def disable_background_giveaway_checks():
    """Keep unrelated scheduled network checks out of tests' HTTP mocks."""
    from romarr.scheduler import Scheduler

    original_due = Scheduler._due

    def due(scheduler, job):
        # Explicit invocations still exercise these jobs.
        return (job.name != "FreeGameCollector"
                and original_due(scheduler, job))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Scheduler, "_due", due)
        yield


@pytest.fixture
def symlink_capability(tmp_path):
    """Run link fixtures wherever the test account can create both link types."""
    folder = tmp_path / "symlink-probe"
    folder.mkdir()
    file = folder / "file"
    file.touch()
    try:
        (folder / "file-link").symlink_to(file)
        (folder / "directory-link").symlink_to(folder, target_is_directory=True)
    except (NotImplementedError, OSError) as exc:
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip(f"Test account cannot create symbolic links: {exc}")
    finally:
        (folder / "file-link").unlink(missing_ok=True)
        directory_link = folder / "directory-link"
        if directory_link.is_symlink():
            directory_link.unlink()
        file.unlink()
        folder.rmdir()


@pytest.fixture
def secure_report_move():
    """Require the native rename primitive for Darwin report integration tests."""
    import sys

    if sys.platform == "darwin":
        import ctypes

        if not hasattr(ctypes.CDLL(None), "renameatx_np"):
            pytest.skip("Native macOS renameatx_np is unavailable")
