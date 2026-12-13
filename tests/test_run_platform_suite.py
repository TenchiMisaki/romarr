"""Exercise filtered pytest batches without starting a full suite."""
from subprocess import CompletedProcess

import pytest

from scripts import run_platform_suite


@pytest.mark.parametrize(("statuses", "expected"), [((5, 0), 0), ((5, 5), 5), ((5, 1), 1)])
def test_batch_exit_status_for_filtered_suite(tmp_path, monkeypatch, statuses, expected):
    """Empty batches are harmless when a selected test passes."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").mkdir()
    for index in range(33):
        (tmp_path / "tests" / f"test_{index:02}.py").touch()
    results = iter(statuses)

    def run(args, *, check):
        """Verify the selector reaches each subprocess and return its status."""
        assert not check
        assert args[7:9] == ["-k", "selected"]
        return CompletedProcess(args, next(results))

    monkeypatch.setattr(run_platform_suite.subprocess, "run", run)
    assert run_platform_suite.main(["-k", "selected"]) == expected
