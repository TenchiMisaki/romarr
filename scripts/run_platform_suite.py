"""Run every pytest module without accumulating daemon threads."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryFile
import subprocess
import sys


def main() -> int:
    """Run bounded batches and retain a failing exit status."""
    modules = sorted(
        path.as_posix()
        for path in Path("tests").rglob("*.py")
        if path.name.startswith("test_") or path.name.endswith("_test.py")
    )
    if not modules:
        raise SystemExit("No pytest modules found in tests/")

    batches = [modules[start:start + 32] for start in range(0, len(modules), 32)]
    upload_module = "tests/test_manual_upload.py"
    upload_batch = next((index for index, batch in enumerate(batches) if upload_module in batch), len(batches))

    with ThreadPoolExecutor(max_workers=2) as workers:
        statuses = list(workers.map(run_batch, batches[:upload_batch]))
        # Give the batch containing the 4 GiB upload exclusive use of the runner.
        if upload_batch < len(batches):
            statuses.append(run_batch(batches[upload_batch]))
        statuses.extend(workers.map(run_batch, batches[upload_batch + 1:]))
    return int(any(statuses))


def run_batch(batch: list[str]) -> int:
    """Run the baseline pytest command and print each batch's output together."""
    with TemporaryFile(mode="w+b") as output:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-ra", *batch],
            stdout=output,
            stderr=subprocess.STDOUT,
            check=False,
        )
        output.seek(0)
        log = output.read().decode("utf-8", errors="replace")
    print(f"Test batch starting with {batch[0]} ({len(batch)} modules)\n{log}", end="", flush=True)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
