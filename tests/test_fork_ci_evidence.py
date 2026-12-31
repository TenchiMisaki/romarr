"""Fork-specific evidence checks; the shared suite covers unchanged upstream functions."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_ci_evidence as shared_tests

SPEC = importlib.util.spec_from_file_location("ci_evidence", Path(__file__).resolve().parents[1] / "scripts/fork_ci_evidence.py")
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)
HEAD, BASE = "a" * 40, "b" * 40
REPOSITORY_IDS = {ci.REPOSITORY: ci.REPOSITORY_ID, ci.FORK: ci.FORK_ID}


@pytest.fixture
def args(tmp_path, monkeypatch):
    """Give tests independent evidence destinations and explicit event context."""
    # The hosted test process inherits the real job's event variables; fixture
    # PRs use their own independent head/base and must not inherit that event.
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.delenv("CI_EVIDENCE_EVENT_BASE", raising=False)
    private = tmp_path / "private"
    private.mkdir()
    return SimpleNamespace(private=private, public=tmp_path / "public", root=tmp_path / "source",
                           scope="full", coverage=False, pr="188", ref="refs/pull/188/merge", expected=HEAD)


junit = shared_tests.junit


@pytest.fixture(autouse=True)
def workflow_identity(monkeypatch):
    """Default to the canonical Actions repository identity."""
    monkeypatch.setenv("GITHUB_REPOSITORY", ci.REPOSITORY)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(ci.REPOSITORY_ID))
    monkeypatch.setenv("CI_EVIDENCE_BASE", BASE)
    monkeypatch.setenv("CI_EVIDENCE_PUBLIC_PR", "false")


def use_repository(monkeypatch, repository):
    """Mock only the live network verification; the production ID checks still run."""
    repo_id = REPOSITORY_IDS[repository]
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(repo_id))
    if repository != ci.REPOSITORY:
        def fetch(path, *, repository):
            assert path == "" and repository == ci.FORK
            return fork_metadata(repository, repo_id)
        monkeypatch.setattr(ci, "api", fetch)
        monkeypatch.setattr(ci._shared, "api", fetch)


def prepared(args, monkeypatch):
    """Reuse the common raw evidence fixtures against the fork implementation."""
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.prepared(args, monkeypatch)


@pytest.mark.parametrize("repository", [ci.REPOSITORY, ci.FORK])
def test_sanitized_success_contains_no_case_names_or_raw_output(args, monkeypatch, repository):
    """Allow all-passing evidence for both repositories without exposing raw names."""
    prepared(args, monkeypatch)
    pin = args.private / "pin.json"
    ci.write(pin, ci.read(pin) | {"repository": repository, "repo_id": REPOSITORY_IDS[repository]})
    use_repository(monkeypatch, repository)
    ci.finalize(args)
    assert ci.gate(args)
    public = "".join(path.read_text() for path in args.public.iterdir())
    assert "private-token-example" not in public
    assert {p.name for p in args.public.iterdir()} == {"summary.json", "cases.json", "manifest.json"}
    assert ci.read(args.public / "summary.json")["tested_base"] == BASE


@pytest.mark.parametrize(("repository", "repo_id", "public_pr"), [
    (ci.REPOSITORY, ci.REPOSITORY_ID, "false"),
    (ci.FORK, ci.FORK_ID, "true"),
    (ci.FORK, ci.FORK_ID, None),
    ("other/renamed-romarr", 123456789, "false"),
])
def test_failure_diagnostics_only_publish_public_test_definitions(args, monkeypatch, repository, repo_id, public_pr):
    prepared(args, monkeypatch)
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(repo_id))
    if public_pr is None:
        monkeypatch.delenv("CI_EVIDENCE_PUBLIC_PR", raising=False)
    else:
        monkeypatch.setenv("CI_EVIDENCE_PUBLIC_PR", public_pr)
    if repository != ci.REPOSITORY:
        def fetch(path, *, repository):
            assert path == ""
            return fork_metadata(repository, repo_id)
        monkeypatch.setattr(ci, "api", fetch)
    args.root.mkdir()
    tests = args.root / "tests"
    tests.mkdir()
    (tests / "test_sample.py").write_text("class TestSuite:\n    def test_visible(self): pass\n")
    subprocess.run(["git", "init", "-q", args.root], check=True)
    subprocess.run(["git", "-C", args.root, "add", "tests"], check=True)
    subprocess.run(["git", "-C", args.root, "-c", "user.name=Test",
                    "-c", "user.email=test@example.invalid", "commit", "-qm", "Public base"], check=True)
    base = subprocess.check_output(["git", "-C", args.root, "rev-parse", "HEAD"], text=True).strip()
    target = dict(head=HEAD, base=base)
    # Even a real head-only test name must not leak through base-only diagnostics.
    (tests / "test_sample.py").write_text("class TestSuite:\n    def test_visible(self): pass\ndef test_private(): pass\n")
    ci.write(args.private / "pin.json", dict(**target, pr="188", ref=args.ref, repository=repository, repo_id=repo_id))
    monkeypatch.setattr(ci, "live", lambda *a, **kw: target)
    junit(args, '<testcase classname="tests.test_sample.TestSuite" name="test_visible[private-value]">'
                '<failure>private traceback</failure></testcase>'
                '<testcase classname="tests.test_sample" name="test_private"><error/></testcase>',
          tests=2, failures=1, errors=1)

    ci.finalize(args)

    summary = ci.read(args.public / "summary.json")
    assert summary["failed_cases"] == [
        {"id": 1, "test": "tests/test_sample.py::TestSuite::test_visible"},
        {"id": 2, "test": None},
    ]
    public = "".join(path.read_text() for path in args.public.iterdir())
    assert not any(value in public for value in ("private-value", "private traceback", "test_private"))
    assert not ci.gate(args)


@pytest.mark.parametrize("changed", ["head", "base"])
def test_moving_head_or_base_cannot_claim_current_pass(args, monkeypatch, changed):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_moving_head_or_base_cannot_claim_current_pass(args, monkeypatch, changed)


@pytest.mark.parametrize("repository", [ci.REPOSITORY, ci.FORK])
@pytest.mark.parametrize("changed", [None, "head", "base", "repository", "repository_id", "number", "invalid_sha"])
def test_pr_closed_after_pin_does_not_pass_docker_gate(args, monkeypatch, changed, repository):
    """Report closure only for the pinned PR and keep the Docker gate closed."""
    live = ci.live
    prepared(args, monkeypatch)
    data = dict(number=188, state="open", head=dict(sha=HEAD),
                base=dict(sha=BASE, repo=dict(full_name=repository, id=REPOSITORY_IDS[repository])))
    monkeypatch.setattr(ci, "live", lambda pr, ref, **kw: live(pr, ref, fetch=lambda _: data, **kw))
    use_repository(monkeypatch, repository)

    def fetch(path, **_kwargs):
        return data if path else fork_metadata(repository, REPOSITORY_IDS[repository])

    monkeypatch.setattr(ci._shared, "api", fetch)
    monkeypatch.setattr(ci._shared, "clean", lambda *a: True)
    ci.pin(args)

    data["state"] = "closed"
    if changed in ("head", "base"):
        data[changed]["sha"] = "c" * 40
    elif changed == "repository":
        data["base"]["repo"]["full_name"] = "fork/romarr"
    elif changed == "repository_id":
        data["base"]["repo"]["id"] += 1
    elif changed == "number":
        data["number"] += 1
    elif changed == "invalid_sha":
        data["head"]["sha"] = HEAD[:7]
    with pytest.raises(ValueError):
        ci.pin(args)

    ci.finalize(args)
    summary = ci.read(args.public / "summary.json")
    assert summary["test"] == summary["collection"] == "PASS"
    assert summary["source"] == ("STALE_OR_UNVERIFIED" if changed else "PR_CLOSED_DURING_RUN")
    assert not ci.gate(args)


def test_metadata_unavailable_is_unverified(args, monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_metadata_unavailable_is_unverified(args, monkeypatch)


@pytest.mark.parametrize("totals,body", [
    ({"tests": 2}, '<testcase/>'),
    ({"failures": 1}, '<testcase/>'),
    ({"errors": 1}, '<testcase/>'),
    ({"skipped": 1}, '<testcase/>'),
    ({"tests": -1}, '<testcase/>'),
    ({"tests": 0}, ''),
    ({}, '<testcase><failure/><skipped/></testcase>'),
])
def test_inconsistent_junit_never_passes(args, monkeypatch, totals, body):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_inconsistent_junit_never_passes(args, monkeypatch, totals, body)
    with pytest.raises(ValueError):
        ci.collect(args.private / "junit.xml", args.root)


def test_zero_exit_with_failed_case_is_failure(args, monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_zero_exit_with_failed_case_is_failure(args, monkeypatch)


@pytest.mark.parametrize("path", ["summary.json", "cases.json", "manifest.json"])
def test_modified_or_missing_artifact_is_rejected(args, monkeypatch, path):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_modified_or_missing_artifact_is_rejected(args, monkeypatch, path)


def test_upload_failure_cannot_pass(args, monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_upload_failure_cannot_pass(args, monkeypatch)


def test_missing_runtime_is_environment_failure(args, monkeypatch):
    ci.write(args.private / "pin.json", dict(head=HEAD))
    args.coverage = True
    monkeypatch.setattr(ci, "test_environment", lambda: False)
    ci.run(args)
    assert ci.read(args.private / "run.json") == dict(environment="FAIL", test="NOT_RUN", exit=None)


def test_official_base_identity_and_full_sha_are_required(monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_official_base_identity_and_full_sha_are_required()


@pytest.mark.parametrize(("repository", "repository_id"), [
    ("BlizzHacker/romarr", 1314859463),
    ("TenchiMisaki/romarr", 1486459831),
])
@pytest.mark.parametrize("ref", ["refs/heads/main", "refs/heads/ci/contributor-docker-source-pin", "refs/pull/188/merge"])
def test_pin_and_finalize_use_the_same_approved_repository(args, monkeypatch, repository, repository_id, ref):
    """Resolve push refs and PR metadata from the workflow's exact repository."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(repository_id))
    monkeypatch.setenv("ARTIFACT_STATUS", "success")
    monkeypatch.setattr(ci, "clean", lambda *a: True)
    monkeypatch.setattr(ci._shared, "clean", lambda *a: True)
    args.ref = ref
    args.pr = "188" if ref.startswith("refs/pull/") else ""
    endpoint = "pulls/188" if args.pr else "commits/" + ref
    response = (dict(number=188, state="open", head=dict(sha=HEAD),
                     base=dict(sha=BASE, repo=dict(full_name=repository, id=repository_id)))
                if args.pr else dict(sha=HEAD))
    calls = []

    def fetch(request, *, timeout):
        calls.append(request.full_url)
        data = (fork_metadata(repository, repository_id)
                if request.full_url == f"https://api.github.com/repos/{repository}" else response)
        return BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(ci._shared, "urlopen", fetch)
    ci.pin(args)
    ci.write(args.private / "run.json", dict(environment="PASS", test="PASS", exit=0))
    junit(args)
    ci.finalize(args)
    assert ci.gate(args)
    expected = [f"https://api.github.com/repos/{repository}/{endpoint}"]
    if repository != ci.REPOSITORY:
        expected.insert(0, f"https://api.github.com/repos/{repository}")
    assert calls == expected * 2
    assert ci.read(args.public / "summary.json")["repository"] == repository


@pytest.mark.parametrize(("repository", "repository_id"), [
    ("TenchiMisaki/romarr", "1314859463"),
    ("TenchiMisaki/romarr", ""),
    ("TenchiMisaki/romarr-legacy", "1450491734"),
    ("fork/romarr", "1486459831"),
])
def test_pin_rejects_wrong_workflow_identity_before_looking_up_source(
        args, monkeypatch, repository, repository_id):
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", repository_id)

    def unexpected_lookup(*a, **kw):
        pytest.fail("repository identity must be checked before any source lookup")

    monkeypatch.setattr(ci._shared, "live", unexpected_lookup)
    def unrelated(path, *, repository):
        assert path == ""
        return fork_metadata(repository, int(repository_id)) | {"fork": False}
    monkeypatch.setattr(ci._shared, "api", unrelated)
    with pytest.raises(ci.SourcePinError, match="workflow repository"):
        ci.pin(args)
    assert not (args.private / "pin.json").exists()


def test_finalize_rejects_receipt_bound_to_another_approved_repository(args, monkeypatch):
    prepared(args, monkeypatch)
    use_repository(monkeypatch, ci.FORK)
    ci.finalize(args)
    assert ci.read(args.public / "summary.json")["source"] == "STALE_OR_UNVERIFIED"
    assert not ci.gate(args)


def test_docker_release_steps_require_the_official_repository():
    """Both image jobs can validate forks while publishing only from upstream."""
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/docker.yml").read_text()
    release_guard = ("github.repository == 'BlizzHacker/romarr' && "
                     "github.repository_id == '1314859463' && github.event_name != 'pull_request'")
    for job in ("image", "image-browser"):
        body = workflow.split(f"\n  {job}:\n", 1)[1].split("\n  image-browser:", 1)[0]
        assert "push: ${{ " + release_guard + " }}" in body
        for step in ("Log in to GHCR", "Install cosign", "Sign the image and check the signature",
                     "Attest build provenance"):
            assert f"- name: {step}\n        if: {release_guard}" in body


def test_tokens_are_absent_from_actual_pytest_process(args, monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    monkeypatch.setattr(ci._shared, "test_environment", lambda: ci.test_environment())
    monkeypatch.setattr(ci._shared, "clean", lambda *a: ci.clean(*a))
    shared_tests.test_tokens_are_absent_from_actual_pytest_process(args, monkeypatch)


def test_fork_diagnostics_publish_only_declared_source_names(args, monkeypatch):
    """Report failed and skipped declarations without names from runtime data."""
    prepared(args, monkeypatch)
    pin = args.private / "pin.json"
    ci.write(pin, ci.read(pin) | {"repository": ci.FORK, "repo_id": ci.FORK_ID})
    use_repository(monkeypatch, ci.FORK)
    summary_path = args.private / "job-summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    source = args.root / "tests/test_proof.py"
    source.parent.mkdir(parents=True)
    source.write_text("def test_fails(): pass\nclass TestExample:\n    def test_skips(self): pass\n")
    junit(args, '<testcase classname="tests.test_proof" name="test_fails[private-parameter]">'
          '<failure>private traceback</failure></testcase>'
          '<testcase classname="tests.test_proof.TestExample" name="test_skips">'
          '<skipped message="private reason"/></testcase>'
          '<testcase classname="tests.test_proof" name="test_private_unlisted"><error/></testcase>',
          tests=3, failures=1, skipped=1, errors=1)
    ci.finalize(args)
    summary = ci.read(args.public / "summary.json")
    assert summary["diagnostics"] == [
        {"id": 1, "outcome": "failed", "test": "tests/test_proof.py::test_fails", "line": 1},
        {"id": 2, "outcome": "skipped", "test": "tests/test_proof.py::TestExample::test_skips", "line": 3},
        {"id": 3, "outcome": "error", "test": None, "line": None},
    ]
    public = (args.public / "summary.json").read_text() + summary_path.read_text()
    assert all(secret not in public for secret in (
        "private-parameter", "private traceback", "private reason", "test_private_unlisted"))
    report = summary_path.read_text()
    assert f"[case 1](https://github.com/{ci.FORK}/blob/{HEAD}/tests/test_proof.py#L1)" in report
    assert "error · case 3 · `source name unavailable`" in report
    assert not ci.gate(args)


def test_unparseable_source_keeps_ordinal_evidence(tmp_path):
    """Keep reporting other cases if a test declaration cannot be parsed."""
    source = tmp_path / "tests/test_broken.py"
    source.parent.mkdir()
    source.write_text("def test_broken(): [")
    assert ci.source_test_name(tmp_path, {"classname": "tests.test_broken",
                                         "name": "test_broken"}, {}) is None


def test_summary_write_failure_preserves_artifact(args, monkeypatch):
    """A broken job summary must not prevent verification of the artifact."""
    prepared(args, monkeypatch)

    def broken(*_):
        """Simulate the job summary destination becoming unavailable."""
        raise OSError("private detail")

    monkeypatch.setattr(ci, "write_diagnostics", broken)
    ci.finalize(args)
    assert ci.gate(args)


def use_shared_metadata_checks(monkeypatch):
    """Apply shared network-failure scenarios to the fork's actual API implementation."""
    monkeypatch.setattr(shared_tests, "ci", ci)
    monkeypatch.setattr(ci, "urlopen", ci._shared.urlopen, raising=False)
    monkeypatch.setattr(ci._shared, "urlopen", lambda *a, **kw: ci.urlopen(*a, **kw))


def test_rate_limited_finalization_reports_passed_tests_but_rejects_source(args, monkeypatch, capsys):
    use_shared_metadata_checks(monkeypatch)
    shared_tests.test_rate_limited_finalization_reports_passed_tests_but_rejects_source(
        args, monkeypatch, capsys)
    summary = ci.read(args.public / "summary.json")
    assert summary["counts"]["passed"] == 1
    assert set(ci.read(args.public / "manifest.json")) == ci.FILES


def test_a_spent_quota_reads_a_branch_over_git(monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_a_spent_quota_reads_a_branch_over_git()


@pytest.mark.parametrize("error", [
    subprocess.CalledProcessError(1, ["git", "ls-remote"]),
    subprocess.TimeoutExpired(["git", "ls-remote"], 5),
])
def test_failed_git_fallback_preserves_test_evidence(args, monkeypatch, capsys, error):
    use_shared_metadata_checks(monkeypatch)
    shared_tests.test_failed_git_fallback_preserves_test_evidence(args, monkeypatch, capsys, error)


def test_a_spent_quota_never_falls_back_for_a_pull_request(monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_a_spent_quota_never_falls_back_for_a_pull_request()


@pytest.mark.parametrize("code", [403, 404, 500])
def test_other_api_errors_still_fail_closed(code, monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_other_api_errors_still_fail_closed(code)


fork_metadata = shared_tests.fork_metadata


@pytest.mark.parametrize("name", ["alice/romarr", "bob/renamed-romarr", "nested-owner/romarr.fork"])
def test_any_public_fork_in_the_official_network_is_accepted(args, monkeypatch, name):
    monkeypatch.setattr(shared_tests, "ci", ci)
    monkeypatch.setattr(ci._shared, "api", lambda *a, **kw: ci.api(*a, **kw))
    monkeypatch.setattr(ci._shared, "clean", lambda *a: ci.clean(*a))
    shared_tests.test_any_public_fork_in_the_official_network_is_accepted(args, monkeypatch, name)


def test_fork_identity_change_after_tests_is_unverified(args, monkeypatch):
    monkeypatch.setattr(shared_tests, "ci", ci)
    shared_tests.test_fork_identity_change_after_tests_is_unverified(args, monkeypatch)


@pytest.fixture
def selection_history(tmp_path):
    """Build genuinely diverged upstream, fork and maintenance histories."""
    repo = tmp_path / "source"
    repo.mkdir()
    destination = tmp_path / "runner"
    destination.mkdir()

    def git(*args):
        """Operate only in the isolated Git repository."""
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    def commit(message):
        """Record a fixture revision and return its full SHA."""
        git("add", "-A")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    (repo / "scripts").mkdir()
    helper = repo / "scripts" / "ci_evidence.py"
    helper.write_text("# upstream evidence\n", encoding="utf-8")
    upstream = commit("upstream")
    git("switch", "-qc", "fork")
    helper.write_text("# fork evidence\n", encoding="utf-8")
    (repo / "locks").mkdir()
    lock = repo / "locks" / "coverage.txt"
    lock.write_text("# fork lock\n", encoding="utf-8")
    base = commit("fork base")
    git("switch", "-qc", "contribution", upstream)
    (repo / "feature.txt").write_text("upstream-bound change\n", encoding="utf-8")
    contribution = commit("contribution")
    git("switch", "-qc", "maintenance", base)
    helper.write_text("# candidate evidence\n", encoding="utf-8")
    lock.write_text("# candidate lock\n", encoding="utf-8")
    maintenance = commit("maintenance")
    git("switch", "--detach", contribution)
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/docker.yml").read_text(encoding="utf-8")
    selector = textwrap.dedent(workflow.split("          python -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0])
    return SimpleNamespace(repo=repo, destination=destination, base=base, contribution=contribution,
                           maintenance=maintenance, git=git, selector=selector)


def select_evidence(history, head, **overrides):
    """Execute the workflow's actual inline selector without any metadata credentials."""
    history.git("switch", "--detach", head)
    env = ci.test_env()
    env.update(GITHUB_REPOSITORY=ci.FORK, GITHUB_REPOSITORY_ID="1486459831",
               GITHUB_EVENT_NAME="pull_request", CI_EVIDENCE_HEAD=head,
               CI_EVIDENCE_EVENT_BASE=history.base, CI_EVIDENCE_EVENT_BASE_REPO_ID="1486459831",
               RUNNER_TEMP=str(history.destination), GITHUB_OUTPUT=str(history.destination / "output"))
    env.update(overrides)
    return subprocess.run([sys.executable, "-I", "-"], input=history.selector, text=True,
                          cwd=history.repo, env=env, capture_output=True, check=False)


@pytest.mark.parametrize("maintenance", [False, True])
def test_fork_ci_selects_evidence_from_base_or_intentional_change(selection_history, maintenance):
    """Clean contributions use fork policy; intentional maintenance changes still run."""
    history = selection_history
    head = history.maintenance if maintenance else history.contribution
    expected = head if maintenance else history.base
    result = select_evidence(history, head)
    assert result.returncode == 0, result.stderr
    helper = history.destination / "romarr-ci-evidence.py"
    assert helper.read_text().strip() == ("# candidate evidence" if maintenance else "# fork evidence")
    assert (history.destination / "output").read_text().strip() == f"coverage_ref={expected}"
    assert history.git("rev-parse", "HEAD") == head
    assert history.git("status", "--porcelain") == ""


@pytest.mark.parametrize("overrides", [
    {"GITHUB_REPOSITORY_ID": "1314859463"},
    {"CI_EVIDENCE_EVENT_BASE_REPO_ID": "1314859463"},
    {"CI_EVIDENCE_EVENT_BASE": ""},
    {"CI_EVIDENCE_EVENT_BASE": "a" * 40},
    {"CI_EVIDENCE_HEAD": "a" * 40},
])
def test_fork_ci_selector_fails_closed(selection_history, overrides):
    """Bad or unavailable immutable source identities cannot select a helper."""
    result = select_evidence(selection_history, selection_history.contribution, **overrides)
    assert result.returncode != 0
    assert not (selection_history.destination / "romarr-ci-evidence.py").exists()


def test_fork_ci_selector_rejects_intentionally_deleted_helper(selection_history):
    """An intentional deletion must not silently fall back to the old base."""
    history = selection_history
    history.git("switch", "--detach", history.maintenance)
    history.git("rm", "scripts/ci_evidence.py")
    history.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "Remove helper")
    head = history.git("rev-parse", "HEAD")
    result = select_evidence(history, head)
    assert result.returncode != 0
    assert not (history.destination / "romarr-ci-evidence.py").exists()


def test_fork_ci_main_uses_exact_checked_out_helper(selection_history):
    """A standard push does not require an unrelated PR base."""
    history = selection_history
    result = select_evidence(history, history.base, GITHUB_EVENT_NAME="push",
                             CI_EVIDENCE_EVENT_BASE="", CI_EVIDENCE_EVENT_BASE_REPO_ID="")
    assert result.returncode == 0, result.stderr
    assert (history.destination / "romarr-ci-evidence.py").read_text().strip() == "# fork evidence"

def test_other_fork_ci_selects_exact_checked_out_helper(selection_history):
    """Other forks use the candidate helper; it performs the live identity check."""
    history = selection_history
    result = select_evidence(history, history.contribution,
                             GITHUB_REPOSITORY="other/renamed-romarr",
                             GITHUB_REPOSITORY_ID="123456789",
                             CI_EVIDENCE_EVENT_BASE_REPO_ID="123456789")
    assert result.returncode == 0, result.stderr
    assert (history.destination / "romarr-ci-evidence.py").read_text().strip() == "# upstream evidence"
    assert history.git("rev-parse", "HEAD") == history.contribution
    assert history.git("status", "--porcelain") == ""


@pytest.mark.parametrize("event_base", [None, "bad", "c" * 40, BASE])
def test_fork_pin_requires_event_base_to_match_live_base(args, monkeypatch, event_base):
    """A missing, invalid or changed event base must not create a new receipt."""
    use_repository(monkeypatch, ci.FORK)
    monkeypatch.setattr(ci._shared, "live", lambda *a, **kw: {"head": HEAD, "base": BASE})
    monkeypatch.setattr(ci._shared, "clean", lambda *a: True)
    if event_base is None:
        monkeypatch.delenv("CI_EVIDENCE_BASE", raising=False)
    else:
        monkeypatch.setenv("CI_EVIDENCE_BASE", event_base)
    if event_base == BASE:
        ci.pin(args)
        assert ci.read(args.private / "pin.json")["base"] == BASE
    else:
        with pytest.raises(ValueError):
            ci.pin(args)
        assert not (args.private / "pin.json").exists()


@pytest.mark.parametrize("scenario", ["new", "base", "shared-change", "delete", "missing-shared"])
def test_fork_companion_selects_exact_shared_and_companion(selection_history, scenario):
    """Select the two blobs independently and fail closed on deliberate deletion."""
    history = selection_history
    git = history.git
    companion = history.repo / "scripts/fork_ci_evidence.py"
    shared = history.repo / "scripts/ci_evidence.py"

    def commit(message):
        git("add", "-A")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("switch", "--detach", history.base)
    companion.write_text("# fork companion\n", encoding="utf-8")
    fork_base = commit("Add fork companion")
    if scenario == "new":
        head = fork_base
    else:
        history.base = fork_base
        if scenario in ("base", "shared-change"):
            git("switch", "--detach", history.contribution)
            if scenario == "shared-change":
                shared.write_text("# intentional shared change\n", encoding="utf-8")
                head = commit("Update shared helper")
            else:
                head = history.contribution
        else:
            git("rm", str(companion if scenario == "delete" else shared))
            head = commit("Remove required helper")
    result = select_evidence(history, head)
    target = history.destination / "romarr-ci-evidence.py"
    common = history.destination / "ci_evidence.py"
    if scenario in ("delete", "missing-shared"):
        assert result.returncode != 0
        assert not target.exists() and not common.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert target.read_text().strip() == "# fork companion"
        expected = "# intentional shared change" if scenario == "shared-change" else "# fork evidence"
        assert common.read_text().strip() == expected
        assert history.git("rev-parse", "HEAD") == head
        assert history.git("status", "--porcelain") == ""


@pytest.mark.parametrize(("error", "message"), [
    (ci.SourcePinError("checkout is unclean"), "CI source pin rejected: checkout is unclean"),
    (ci.HTTPError("https://api.github.com/", 403, "private detail", {}, None),
     "CI metadata lookup failed: HTTP 403"),
    (ci.URLError("private detail"), "CI metadata lookup failed: connection or timeout error"),
    (TimeoutError("private detail"), "CI metadata lookup failed: connection or timeout error"),
    (ValueError("private detail"), "CI evidence could not be verified"),
])
def test_fork_cli_reports_only_allowed_failure_diagnostics(monkeypatch, capsys, error, message):
    def fail():
        raise error

    monkeypatch.setattr(ci, "main", fail)
    with pytest.raises(SystemExit) as exc:
        ci.cli()
    assert exc.value.code == 2
    assert capsys.readouterr().err == message + "\n"


def test_fork_coverage_run_instruments_all_python_sources(args, monkeypatch):
    """Check the fork coverage command and successful receipt without spawning pytest."""
    from contextlib import nullcontext

    ci.write(args.private / "pin.json", {"head": HEAD})
    args.coverage = True
    monkeypatch.setattr(ci, "test_environment", lambda: True)
    monkeypatch.setattr(ci, "clean", lambda root, head: root == args.root and head == HEAD)
    monkeypatch.setattr(ci, "test_env", lambda: {})

    def launch(command, **kwargs):
        assert command[:5] == [sys.executable, "-m", "coverage", "run", "--source=."]
        assert "--data-file=" + str(args.private / ".coverage") in command
        assert ["-m", "pytest", "tests/"] == command[6:9]
        assert kwargs["cwd"] == args.root
        return nullcontext(SimpleNamespace(wait=lambda timeout: 0 if timeout == 2400 else 1))

    monkeypatch.setattr(ci.subprocess, "Popen", launch)
    ci.run(args)
    assert ci.read(args.private / "run.json") == {"environment": "PASS", "test": "PASS", "exit": 0}
