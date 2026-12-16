"""The checksum-pinned CI tools must never follow a non-HTTPS redirect."""
import shlex
from pathlib import Path

import pytest


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


@pytest.mark.parametrize(("workflow", "target"), [
    ("actionlint.yml", "actionlint.tar.gz"),
    ("actionlint.yml", "$RUNNER_TEMP/zizmor.tar.gz"),
    ("fork-nas-smoke.yml", "$RUNNER_TEMP/apkg-tools.py"),
    ("helm-chart.yml", "$RUNNER_TEMP/helm.tgz"),
    ("nas-packages.yml", "$RUNNER_TEMP/apkg-tools.py"),
    ("shell-and-docker-lint.yml", "$RUNNER_TEMP/shellcheck.tar.xz"),
    ("shell-and-docker-lint.yml", "$RUNNER_TEMP/hadolint"),
    ("ui-browser-smoke.yml", "$captures/axe.tgz"),
])
def test_ci_artifact_download_requires_https(workflow, target):
    """Restrict the initial URL and redirects without forbidding HTTPS redirects."""
    commands = [
        shlex.split(line.strip().removesuffix("\\")) for line in
        (WORKFLOWS / workflow).read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("curl ") and target in line
    ]
    assert len(commands) == 1
    command = commands[0]
    assert "--proto" in command and "--proto-redir" in command
    assert command[command.index("--proto") + 1] == "=https"
    assert command[command.index("--proto-redir") + 1] == "=https"
