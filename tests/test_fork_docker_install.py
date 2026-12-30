"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import re

from test_docker_install import ROOT


def test_pull_request_image_reports_unfixed_findings_without_changing_the_gate():
    """Every relevant image platform is scanned locally without publishing."""
    workflow = (ROOT / ".github" / "workflows" / "trivy.yml").read_text(encoding="utf-8")
    published, pr = workflow.split("\n  pull-request:")
    matrix, pr_steps = pr.split("\n    steps:", 1)
    expected = {
        ("standard", "Dockerfile", "linux/amd64", "x86_64"),
        ("standard arm64", "Dockerfile", "linux/arm64", "aarch64"),
        ("standard armv7", "Dockerfile", "linux/arm/v7", "armv7l"),
        ("browser", "Dockerfile.browser", "linux/amd64", "x86_64"),
        ("browser arm64", "Dockerfile.browser", "linux/arm64", "aarch64"),
    }
    rows = re.findall(
        r"^          - label: ([^\n]+)\n"
        r"            file: ([^\n]+)\n"
        r"            scope: [^\n]+\n"
        r"            platform: ([^\n]+)\n"
        r"            machine: ([^\n]+)$",
        matrix,
        re.M,
    )
    assert len(rows) == matrix.count("          - ") == len(expected)
    assert set(rows) == expected
    # PRs retain the existing gate. Fork main scans must additionally be tied
    # to a successful Docker push in the same repository; scheduled/manual
    # scans rebuild the selected ref rather than reading upstream tags.
    expected_guard = (
        "github.event_name == 'pull_request' "
        "|| ((github.repository != 'BlizzHacker/romarr' || github.repository_id != '1314859463') "
        "&& (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' "
        "|| (github.event_name == 'workflow_run' "
        "&& github.event.workflow_run.event == 'push' "
        "&& github.event.workflow_run.head_branch == 'main' "
        "&& github.event.workflow_run.head_repository.full_name == github.repository "
        "&& github.event.workflow_run.conclusion == 'success')))"
    )
    guard = matrix.split("    if: ", 1)[1].split("\n", 1)[0]
    assert " ".join(guard.split()) == expected_guard
    assert "github.repository == 'BlizzHacker/romarr'" in published
    assert "github.repository_id == '1314859463'" in published
    exact_ref = "${{ github.event_name == 'workflow_run' && github.event.workflow_run.head_sha || github.sha }}"
    assert f"ref: {exact_ref}" in pr_steps
    assert f"EXPECTED_SHA: {exact_ref}" in pr_steps
    assert 'test "$(git rev-parse HEAD)" = "$EXPECTED_SHA"' in pr_steps
    assert "fail-fast: false" in matrix
    assert re.search(r"^permissions:\n  contents: read\n\n", published, re.M)
    assert not re.search(r"^    permissions:", pr, re.M)
    assert re.search(r"^  TRIVY_IMAGE: ghcr.io/aquasecurity/trivy@sha256:[a-f0-9]{64}$", published, re.M)

    build = pr_steps.split("      - name: Build and load the requested platform", 1)[1].split(
        "\n      - name:", 1
    )[0]
    assert "platforms: ${{ matrix.platform }}" in build
    assert "load: true" in build and "push: false" in build
    assert "tags: romarr:scan" in build
    assert not re.search(r"^\s*(cache-to|outputs):", build, re.M)
    assert not any(step in pr_steps for step in (
        "upload-sarif", "docker/login-action", "actions/upload-artifact", "continue-on-error", "cosign sign",
    ))
    assert "cosign verify" in pr_steps
    assert "node --version" in pr_steps and "sqlite3.sqlite_version" in pr_steps
    assert "dpkg-query -W libsqlite3-0" in pr_steps
    assert "docker image save" in pr_steps and "--input /input/image.tar" in pr_steps
    assert "--network none" in pr_steps and "/var/run/docker.sock" not in pr_steps
    report, gate = pr_steps.split('echo "--- gate:')
    assert "--severity HIGH,CRITICAL --format table --exit-code 0" in report
    assert "--ignore-unfixed" not in report and "GITHUB_STEP_SUMMARY" in report
    assert "--severity CRITICAL --ignore-unfixed" in gate and "--exit-code 1" in gate
    assert published.count("upload-sarif@") == 1
    assert "category: trivy-image-${{ matrix.name }}" in published
    assert set(re.findall(r"^          - name: (.+)$", published, re.M)) == {"standard", "browser"}
    assert "--severity HIGH,CRITICAL --ignore-unfixed" in published
