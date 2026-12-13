"""Run every pytest module without accumulating daemon threads."""

from pathlib import Path
import subprocess
import sys

from pytest import ExitCode


def main(pytest_args: list[str]) -> int:
    """Run bounded, sequential batches and retain a failing exit status."""
    modules = sorted(
        path.as_posix()
        for path in Path("tests").rglob("*.py")
        if path.name.startswith("test_") or path.name.endswith("_test.py")
    )
    if not modules:
        raise SystemExit("No pytest modules found in tests/")

    failed = False
    selected = False
    for start in range(0, len(modules), 32):
        batch = modules[start:start + 32]
        print(f"Running test modules {start + 1}–{start + len(batch)} of {len(modules)}", flush=True)
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfE", *pytest_args, *batch],
            check=False,
        )
        if result.returncode == ExitCode.NO_TESTS_COLLECTED:
            continue
        selected = True
        failed |= result.returncode != ExitCode.OK
    if not selected:
        return ExitCode.NO_TESTS_COLLECTED
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
