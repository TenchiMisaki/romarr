"""CI evidence must fail closed on stale source, missing cases and leaked data."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
from email.message import Message
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

SPEC = importlib.util.spec_from_file_location("ci_evidence", Path(__file__).resolve().parents[1] / "scripts/fork_ci_evidence.py")
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)
HEAD, BASE = "a" * 40, "b" * 40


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


def junit(args, body='<testcase name="private-token-example"/>', **totals):
    """Write raw JUnit with deliberately private names and arbitrary totals."""
    counts = dict(tests=1, failures=0, errors=0, skipped=0) | totals
    attrs = " ".join(f'{key}="{value}"' for key, value in counts.items())
    path = args.private / "junit.xml"
    path.write_text(f'<testsuites><testsuite {attrs}>{body}</testsuite></testsuites>')
    return path


def prepared(args, monkeypatch):
    """Provide successful raw facts while retaining real collector and gate."""
    monkeypatch.setenv("GITHUB_REPOSITORY", ci.REPOSITORY)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(ci.REPOSITORY_IDS[ci.REPOSITORY]))
    ci.write(args.private / "pin.json",
             dict(head=HEAD, base=BASE, pr="188", ref=args.ref, repository=ci.REPOSITORY))
    ci.write(args.private / "run.json", dict(environment="PASS", test="PASS", exit=0))
    monkeypatch.setattr(ci, "live", lambda *a, **kw: dict(head=HEAD, base=BASE))
    monkeypatch.setattr(ci, "clean", lambda *a: True)
    monkeypatch.setenv("ARTIFACT_STATUS", "success")
    junit(args)


@pytest.mark.parametrize("repository", [ci.REPOSITORY, ci.FORK])
def test_sanitized_success_contains_no_case_names_or_raw_output(args, monkeypatch, repository):
    """Allow all-passing evidence for both repositories without exposing raw names."""
    prepared(args, monkeypatch)
    pin = args.private / "pin.json"
    ci.write(pin, ci.read(pin) | {"repository": repository})
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(ci.REPOSITORY_IDS[repository]))
    ci.finalize(args)
    assert ci.gate(args)
    public = "".join(path.read_text() for path in args.public.iterdir())
    assert "private-token-example" not in public
    assert {p.name for p in args.public.iterdir()} == {"summary.json", "cases.json", "manifest.json"}
    assert ci.read(args.public / "summary.json")["tested_base"] == BASE


def test_failure_diagnostics_only_publish_public_test_definitions(args, monkeypatch):
    prepared(args, monkeypatch)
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
    ci.write(args.private / "pin.json", dict(**target, pr="188", ref=args.ref, repository=ci.REPOSITORY))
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
    prepared(args, monkeypatch)
    monkeypatch.setattr(ci, "live", lambda *a, **kw: dict(head=HEAD, base=BASE) | {changed: "c" * 40})
    ci.finalize(args)
    assert ci.read(args.public / "summary.json")["source"] == "STALE_OR_UNVERIFIED"
    assert not ci.gate(args)


@pytest.mark.parametrize("repository", [ci.REPOSITORY, ci.FORK])
@pytest.mark.parametrize("changed", [None, "head", "base", "repository", "repository_id", "number", "invalid_sha"])
def test_pr_closed_after_pin_does_not_pass_docker_gate(args, monkeypatch, changed, repository):
    """Report closure only for the pinned PR and keep the Docker gate closed."""
    live = ci.live
    prepared(args, monkeypatch)
    data = dict(number=188, state="open", head=dict(sha=HEAD),
                base=dict(sha=BASE, repo=dict(full_name=repository, id=ci.REPOSITORY_IDS[repository])))
    monkeypatch.setattr(ci, "live", lambda pr, ref, **kw: live(pr, ref, fetch=lambda _: data, **kw))
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(ci.REPOSITORY_IDS[repository]))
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
    prepared(args, monkeypatch)
    def unavailable(*a, **kw):
        """Represent denied or unavailable postcheck metadata."""
        raise OSError("secret detail")
    monkeypatch.setattr(ci, "live", unavailable)
    ci.finalize(args)
    assert not ci.gate(args)
    assert "secret detail" not in (args.public / "summary.json").read_text()


def test_official_base_identity_and_full_sha_are_required():
    data = dict(number=188, state="open", head=dict(sha=HEAD),
                base=dict(sha=BASE, repo=dict(full_name="fork/romarr")))
    with pytest.raises(ValueError, match="source identity"):
        ci.live("188", "", fetch=lambda _: data)
    data["base"]["repo"] = dict(full_name=ci.REPOSITORY, id=1486459831)
    with pytest.raises(ValueError, match="source identity"):
        ci.live("188", "", fetch=lambda _: data)
    data["base"]["repo"]["id"] = ci.REPOSITORY_IDS[ci.REPOSITORY]
    data["head"]["sha"] = "abc123"
    with pytest.raises(ValueError, match="commit identifier"):
        ci.live("188", "", fetch=lambda _: data)
    with pytest.raises(ValueError, match="invalid PR"):
        ci.live("../../188", "", fetch=lambda _: data)


@pytest.mark.parametrize(("repository", "head", "clean", "message"), [
    ("fork/romarr", HEAD, True, "workflow repository"),
    ("BlizzHacker/romarr", BASE, True, "live revision"),
    ("BlizzHacker/romarr", HEAD, False, "checkout is unclean"),
])
def test_source_pin_reports_why_it_rejected_a_checkout(args, monkeypatch, repository, head, clean, message):
    """Keep the repository, live head and checkout gates independently enforced."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", "1314859463")
    monkeypatch.setattr(ci, "live", lambda *a, **kw: {"head": head, "base": BASE})
    monkeypatch.setattr(ci, "clean", lambda *a: clean)
    with pytest.raises(ci.SourcePinError, match=message):
        ci.pin(args)
    assert not (args.private / "pin.json").exists()


@pytest.mark.parametrize(("repository", "repository_id"), [
    ("BlizzHacker/romarr", 1314859463),
    ("TenchiMisaki/romarr", 1486459831),
])
@pytest.mark.parametrize("ref", ["refs/heads/ci/contributor-docker-source-pin", "refs/pull/188/merge"])
def test_pin_and_finalize_use_the_same_approved_repository(args, monkeypatch, repository, repository_id, ref):
    """Resolve push refs and PR metadata from the workflow's exact repository."""
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(repository_id))
    monkeypatch.setenv("ARTIFACT_STATUS", "success")
    monkeypatch.setattr(ci, "clean", lambda *a: True)
    args.ref = ref
    args.pr = "188" if ref.startswith("refs/pull/") else ""
    endpoint = "pulls/188" if args.pr else "commits/" + ref
    response = (dict(number=188, state="open", head=dict(sha=HEAD),
                     base=dict(sha=BASE, repo=dict(full_name=repository, id=repository_id)))
                if args.pr else dict(sha=HEAD))
    calls = []

    def fetch(request, *, timeout):
        calls.append(request.full_url)
        return BytesIO(json.dumps(response).encode())

    monkeypatch.setattr(ci, "urlopen", fetch)
    ci.pin(args)
    ci.write(args.private / "run.json", dict(environment="PASS", test="PASS", exit=0))
    junit(args)
    ci.finalize(args)
    assert ci.gate(args)
    assert calls == [f"https://api.github.com/repos/{repository}/{endpoint}"] * 2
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

    monkeypatch.setattr(ci, "live", unexpected_lookup)
    with pytest.raises(ci.SourcePinError, match="workflow repository"):
        ci.pin(args)
    assert not (args.private / "pin.json").exists()


def test_finalize_rejects_receipt_bound_to_another_approved_repository(args, monkeypatch):
    prepared(args, monkeypatch)
    monkeypatch.setenv("GITHUB_REPOSITORY", "TenchiMisaki/romarr")
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", "1486459831")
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
        publish = body.split("- name: Build and push\n", 1)[1].split("\n      - name:", 1)[0]
        local = body.split("- name: Build without publishing\n", 1)[1].split("\n      - name:", 1)[0]
        assert f"if: {release_guard}" in publish
        assert "push: ${{ github.event_name != 'pull_request' }}" in publish
        assert f"if: ${{{{ !({release_guard}) }}}}" in local
        assert "push: false" in local
        for step in ("Log in to GHCR", "Install cosign", "Sign the image and check the signature",
                     "Attest build provenance"):
            assert f"- name: {step}\n        if: {release_guard}" in body


def test_tokens_are_absent_from_actual_pytest_process(args, monkeypatch):
    args.root.mkdir()
    (args.root / "tests").mkdir()
    (args.root / "tests/test_private_probe.py").write_text(
        "import os\ndef test_probe():\n"
        "    assert 'GITHUB_TOKEN' not in os.environ\n"
        "    assert 'GH_TOKEN' not in os.environ\n"
        "    assert 'ACTIONS_RUNTIME_TOKEN' not in os.environ\n"
        "    assert 'PRIVATE_PASSWORD' not in os.environ\n")
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN", "PRIVATE_PASSWORD"):
        monkeypatch.setenv(name, "private-sentinel")
    ci.write(args.private / "pin.json", dict(head=HEAD))
    monkeypatch.setattr(ci, "test_environment", lambda: True)
    monkeypatch.setattr(ci, "clean", lambda *a: True)
    ci.run(args)
    assert ci.read(args.private / "run.json")["test"] == "PASS"
    counts, cases, diagnostics = ci.collect(args.private / "junit.xml")
    assert not diagnostics
    assert counts["passed"] == 1 and cases == [{"id": 1, "outcome": "passed"}]


def test_fork_diagnostics_publish_only_declared_source_names(args, monkeypatch):
    """Report failed and skipped declarations without names from runtime data."""
    prepared(args, monkeypatch)
    pin = args.private / "pin.json"
    ci.write(pin, ci.read(pin) | {"repository": ci.FORK})
    monkeypatch.setenv("GITHUB_REPOSITORY", ci.FORK)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(ci.REPOSITORY_IDS[ci.FORK]))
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


def _quota_spent(request_url="https://api.github.com/x"):
    headers = Message()
    headers["X-RateLimit-Remaining"] = "0"
    return HTTPError(request_url, 403, "rate limit", headers, None)


class _Response:
    """A minimal urlopen() response carrying a JSON body."""

    def __init__(self, body):
        self._body = json.dumps(body).encode()

    def read(self, *args):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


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
    helper = repo / "scripts" / "fork_ci_evidence.py"
    (repo / "scripts" / "ci_evidence.py").write_text("# shared upstream evidence\n", encoding="utf-8")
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
    assert (history.destination / "ci_evidence.py").read_text().strip() == "# shared upstream evidence"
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
    history.git("rm", "scripts/fork_ci_evidence.py")
    history.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "Remove helper")
    head = history.git("rev-parse", "HEAD")
    result = select_evidence(history, head)
    assert result.returncode != 0
    assert not (history.destination / "romarr-ci-evidence.py").exists()


def test_fork_ci_selector_requires_exact_shared_helper(selection_history):
    """An intentional deletion of shared code must not produce a partial helper."""
    history = selection_history
    history.git("switch", "--detach", history.maintenance)
    history.git("rm", "scripts/ci_evidence.py")
    history.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "Remove common helper")
    result = select_evidence(history, history.git("rev-parse", "HEAD"))
    assert result.returncode != 0
    assert not (history.destination / "romarr-ci-evidence.py").exists()


def test_fork_ci_selector_uses_intentional_shared_change_with_companion(selection_history):
    """An intentional common change is selected independently from the fork base."""
    history = selection_history
    history.git("switch", "--detach", history.base)
    shared = history.repo / "scripts" / "ci_evidence.py"
    shared.write_text("# revised shared evidence\n", encoding="utf-8")
    history.git("add", "scripts/ci_evidence.py")
    history.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "Change shared helper")
    result = select_evidence(history, history.git("rev-parse", "HEAD"))
    assert result.returncode == 0, result.stderr
    assert (history.destination / "romarr-ci-evidence.py").read_text().strip() == "# fork evidence"
    assert (history.destination / "ci_evidence.py").read_text().strip() == "# revised shared evidence"


def test_upstream_based_shared_change_preserves_fork_companion(selection_history):
    """A contribution can change common code without containing the fork tool."""
    history = selection_history
    history.git("switch", "--detach", history.contribution)
    assert not (history.repo / "scripts" / "fork_ci_evidence.py").exists()
    shared = history.repo / "scripts" / "ci_evidence.py"
    shared.write_text("# contributed shared evidence\n", encoding="utf-8")
    history.git("add", "scripts/ci_evidence.py")
    history.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "Change common helper without fork companion")
    result = select_evidence(history, history.git("rev-parse", "HEAD"))
    assert result.returncode == 0, result.stderr
    assert (history.destination / "romarr-ci-evidence.py").read_text().strip() == "# fork evidence"
    assert (history.destination / "ci_evidence.py").read_text().strip() == "# contributed shared evidence"
    assert history.git("status", "--porcelain") == ""


def test_fork_ci_main_uses_exact_checked_out_helper(selection_history):
    """A standard push does not require an unrelated PR base."""
    history = selection_history
    result = select_evidence(history, history.base, GITHUB_EVENT_NAME="push",
                             CI_EVIDENCE_EVENT_BASE="", CI_EVIDENCE_EVENT_BASE_REPO_ID="")
    assert result.returncode == 0, result.stderr
    assert (history.destination / "romarr-ci-evidence.py").read_text().strip() == "# fork evidence"


@pytest.mark.parametrize("event_base", [None, "bad", "c" * 40, BASE])
def test_fork_pin_requires_event_base_to_match_live_base(args, monkeypatch, event_base):
    """Do not pass evidence when the PR base changed before pinning."""
    prepared(args, monkeypatch)
    monkeypatch.setenv("GITHUB_REPOSITORY", ci.FORK)
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", str(ci.REPOSITORY_IDS[ci.FORK]))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    if event_base is None:
        monkeypatch.delenv("CI_EVIDENCE_EVENT_BASE", raising=False)
    else:
        monkeypatch.setenv("CI_EVIDENCE_EVENT_BASE", event_base)
    if event_base == BASE:
        ci.pin(args)
        assert ci.read(args.private / "pin.json")["base"] == BASE
    else:
        with pytest.raises(ci.SourcePinError, match="live base does not match"):
            ci.pin(args)
