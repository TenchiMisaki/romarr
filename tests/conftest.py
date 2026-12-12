"""Test isolation for shared GitHub metadata state."""

from collections import OrderedDict

import pytest


@pytest.fixture(scope="session", autouse=True)
def disable_background_external_checks():
    """Keep unrelated scheduled network checks out of tests' HTTP mocks."""
    from romarr.scheduler import Scheduler

    original_due = Scheduler._due

    def due(scheduler, job):
        # Explicit invocations still exercise these jobs.
        return (job.name not in ("UpdateCheck", "PluginUpdateCheck", "FreeGameCollector")
                and original_due(scheduler, job))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Scheduler, "_due", due)
        yield


@pytest.fixture(autouse=True)
def isolate_github_metadata_state(monkeypatch):
    """Prevent one fake GitHub response from changing another test."""
    from romarr import github_metadata

    monkeypatch.setattr(github_metadata, "_rate_pause_until", 0.0)
    monkeypatch.setattr(github_metadata, "_token_pauses", {})
    monkeypatch.setattr(github_metadata, "_secondary_backoff", OrderedDict())
    monkeypatch.setattr(github_metadata, "_validators", OrderedDict())

    def fetch(url, deadline, headers, validator=None):
        return github_metadata.requests.get(
            url, timeout=github_metadata._remaining(url, deadline),
            headers=github_metadata._conditional_headers(headers, url, validator),
            stream=True, allow_redirects=False)

    monkeypatch.setattr(github_metadata, "_fetch_response", fetch)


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
