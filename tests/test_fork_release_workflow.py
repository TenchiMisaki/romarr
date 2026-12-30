"""Additional fork regression coverage kept separate from shared upstream tests."""
from __future__ import annotations

import os
import re
import subprocess

import pytest
from test_release_workflow import jobs, needs_bash, run_validate_block


def test_release_pipeline_has_one_eligible_validation_and_summary_guard():
    """A fork PR can rehearse, but release and dispatch jobs stay official-only."""
    eligible = ("github.event_name == 'pull_request' || "
                "(github.repository == 'BlizzHacker/romarr' && github.repository_id == '1314859463')")
    assert re.findall(r"^    if: (.+)$", jobs()["validate"], re.M) == [eligible]
    assert re.findall(r"^    if: (.+)$", jobs()["summary"], re.M) == [f"always() && ({eligible})"]

@pytest.mark.parametrize(("candidate_helper", "base_kind"), [
    ("missing", "valid"), ("changed", "valid"),
    ("missing", "short"), ("changed", "unknown"),
])
@needs_bash
def test_fork_release_rehearsal_uses_exact_base_verifier(tmp_path, monkeypatch, candidate_helper, base_kind):
    """A clean upstream-based candidate need not carry the fork-aware verifier."""
    pipeline = tmp_path / "pipeline"
    (pipeline / "scripts/release").mkdir(parents=True)
    helper = pipeline / "scripts/ci_evidence.py"
    helper.write_text("import os, sys\nassert sys.argv[1] == 'pin'\n"
                      "assert 'GH_TOKEN' in os.environ\nprint('verified base helper')\n", encoding="utf-8")
    (pipeline / "scripts/release/release_cli.py").write_text(
        "import os\nassert 'GH_TOKEN' not in os.environ\nprint('candidate source tag')\n", encoding="utf-8")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(pipeline), *args], text=True).strip()

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Base")
    base = git("rev-parse", "HEAD")
    if candidate_helper == "missing":
        git("rm", "scripts/ci_evidence.py")
    else:
        helper.write_text("raise SystemExit('unexpected candidate verifier')\n", encoding="utf-8")
        git("add", "-A")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Candidate")
    head = git("rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    supplied = {"valid": base, "short": base[:7], "unknown": "a" * 40}[base_kind]
    done = run_validate_block(tmp_path, "release_cli.py source-tag --root pipeline",
                              CI_EVIDENCE_BASE=supplied, GITHUB_WORKSPACE=str(tmp_path),
                              GH_TOKEN=os.urandom(8).hex())
    assert (done.returncode == 0) is (base_kind == "valid"), done.stderr
    assert ("verified base helper" in done.stdout) is (base_kind == "valid")
    assert ("candidate source tag" in done.stdout) is (base_kind == "valid")
    assert git("rev-parse", "HEAD") == head
    assert git("status", "--porcelain") == ""
