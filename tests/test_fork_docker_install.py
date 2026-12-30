"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

from test_docker_install import ROOT


def test_fork_scan_uses_exact_source_and_preserves_publishing_guard():
    """Fork scan triggers and immutable checkout must not broaden publishing."""
    workflow = (ROOT / ".github" / "workflows" / "trivy.yml").read_text(encoding="utf-8")
    published, pr = workflow.split("\n  pull-request:")
    matrix, pr_steps = pr.split("\n    steps:", 1)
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
