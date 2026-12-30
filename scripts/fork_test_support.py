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


@pytest.fixture(autouse=True)
def order_shared_indexer_regression(request, monkeypatch):
    """Only the queued-term regression requires serialized search workers."""
    if (request.node.path.name == "test_indexer_backoff_search_failures.py"
            and request.node.name == "test_the_second_term_is_not_sent_after_the_first_failed"):
        from concurrent.futures import ThreadPoolExecutor

        monkeypatch.setattr("romarr.app.ThreadPoolExecutor",
                            lambda **_kwargs: ThreadPoolExecutor(max_workers=1))


@pytest.fixture(scope="module", autouse=True)
def cache_shared_import_graph(request):
    """Keep each upstream reachability assertion while scanning once per module."""
    if request.node.path.name == "test_wired.py":
        from functools import cache

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(request.module, "reachable", cache(request.module.reachable))
            yield
    else:
        yield
