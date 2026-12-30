"""Keep the fork's review trigger independent of platform outcomes."""
import re
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/openrabbit_first_review.yml"


def test_review_waits_for_the_completed_platform_workflow():
    """Do not dispatch on individual jobs, workflow start, or another workflow."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    trigger = re.search(r"^on:\n(.*?)^permissions:", workflow, re.M | re.S)
    assert trigger is not None
    lines = [line.strip() for line in trigger[1].splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    assert lines == ["workflow_run:", "workflows: [Every platform]", "types: [completed]"]


def test_completed_fork_pr_review_does_not_depend_on_conclusion():
    """Cancelled, failed, and successful platform runs share the same gate."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    gate = re.search(r"^    if: >-\n(.*?)^    runs-on:", workflow, re.M | re.S)
    assert gate is not None
    conditions = {condition.strip() for condition in gate[1].split("&&")}
    assert conditions == {
        "github.repository_id == '1486459831'",
        "github.event.workflow_run.event == 'pull_request'",
        "github.event.workflow_run.status == 'completed'",
        "github.event.workflow_run.head_repository.id == github.event.repository.id",
    }
