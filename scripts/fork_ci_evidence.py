#!/usr/bin/env python3
"""Record exact-source pytest evidence without publishing test inputs or logs.

Independent implementation inspired by TenchiMisaki/romarr-ci-controller.
Raw output stays private. Public output contains aggregate facts and anonymous
case outcomes. Named diagnostics are verified against repository-specific
source before publication. This is an evidence
quality guard, not a sandbox against malicious code on the same runner.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from functools import partial
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

# Fork-specific evidence extension. Shared definitions are taken from the
# exact upstream helper installed beside this file by the guarded CI selector.
_shared_spec = importlib.util.spec_from_file_location(
    "_romarr_upstream_ci_evidence", Path(__file__).resolve().with_name("ci_evidence.py"))
if _shared_spec is None or _shared_spec.loader is None:
    raise RuntimeError("Missing exact shared CI evidence helper")
_shared = importlib.util.module_from_spec(_shared_spec)
_shared_spec.loader.exec_module(_shared)
NoMetadataRedirect = _shared.NoMetadataRedirect
SourcePinError = _shared.SourcePinError
clean = _shared.clean
gate = _shared.gate
public_test_name = _shared.public_test_name
rate_limited = _shared.rate_limited
read = _shared.read
sha = _shared.sha
test_env = _shared.test_env
test_environment = _shared.test_environment
write = _shared.write

REPOSITORY = "BlizzHacker/romarr"
FORK = "TenchiMisaki/romarr"
REPOSITORY_IDS = {REPOSITORY: 1314859463, FORK: 1486459831}
STATES = ("passed", "failed", "error", "skipped")
FILES = {"summary.json", "cases.json"}
STRUCTURAL = [f"tests/test_{name}.py" for name in (
    "wired", "ui_pages", "openapi", "security_claims", "brand", "docker_install", "repo_hygiene")]


class PullRequestClosedError(ValueError):
    """Carry the verified head and base of a closed pull request."""

    def __init__(self, source):
        super().__init__("pull request is closed")
        self.source = source


def workflow_repository():
    """Match the runner's repository name and immutable ID."""
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if (repository not in REPOSITORY_IDS
            or os.environ.get("GITHUB_REPOSITORY_ID") != str(REPOSITORY_IDS[repository])):
        raise SourcePinError("workflow repository does not match")
    return repository


urlopen = build_opener(NoMetadataRedirect()).open


def api(path, *, repository=REPOSITORY):
    """Read live official repository metadata, with one quota-only fallback."""
    pr_route = re.fullmatch(r"pulls/[1-9][0-9]{0,6}", path)
    ref_route = re.fullmatch(r"commits/refs/(heads|tags)/[A-Za-z0-9._/-]+", path)
    if repository not in REPOSITORY_IDS or not (pr_route or ref_route) or ".." in path:
        raise ValueError("invalid source metadata route")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ROMarr-CI-evidence"}
    token = os.environ.get("GH_TOKEN")
    public_pr = pr_route and os.environ.get("CI_EVIDENCE_PUBLIC_PR") == "true"
    authorized = bool(token and not public_pr)
    url = "https://api.github.com/repos/" + repository + "/" + path
    delays = (2, 4, 0)
    attempt = 0
    alternate = False
    while attempt < len(delays):
        delay = delays[attempt]
        request = Request(url, headers=headers)
        if authorized:
            request.add_unredirected_header("Authorization", "Bearer " + token)
        try:
            with urlopen(request, timeout=15) as response:
                return json.load(response)
        except HTTPError as error:
            if rate_limited(error):
                reset = error.headers.get("X-RateLimit-Reset", "")
                if reset.isascii() and reset.isdecimal() and len(reset) <= 12:
                    print(f"CI metadata rate limit resets at Unix time {reset}", file=sys.stderr)
                if token and not alternate:
                    # Retain the same official route and an independent live
                    # lookup; switch quota pools only on explicit exhaustion.
                    error.close()
                    authorized = not authorized
                    alternate = True
                    print("CI metadata quota spent; trying the same read with the alternate quota",
                          file=sys.stderr)
                    continue
            if alternate or not delay or error.code not in (500, 502, 503, 504):
                raise
            retry_after = error.headers.get("Retry-After")
            if retry_after is not None and (not retry_after.isascii()
                    or not retry_after.isdecimal() or len(retry_after) > 2
                    or int(retry_after) > delay):
                raise
            error.close()
        attempt += 1
        print(f"CI metadata API unavailable (attempt {attempt}/3); retrying in {delay}s",
              file=sys.stderr)
        sleep(delay)
    raise URLError("CI metadata API unavailable")


def ls_remote(ref, *, repository=REPOSITORY):
    """Resolve one branch or tag of the official repository over Git.

    `git ls-remote` reads the same refs as the REST API but is not counted
    against the workflow token's hourly API quota. When busy CI spends that
    quota, a push to main still verifies its source instead of failing.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    output = subprocess.check_output(
        ["git", "ls-remote", "--", "https://github.com/" + repository, ref, ref + "^{}"],
        env=env, stderr=subprocess.DEVNULL, text=True, timeout=30)
    found = {}
    for line in output.splitlines():
        value, _, name = line.partition("\t")
        found[name] = value
    # An annotated tag points at a tag object; its peeled line is the commit.
    return sha(found.get(ref + "^{}") or found[ref])


def live(pr, ref, fetch=None, remote=None, *, repository=REPOSITORY):
    """Resolve the approved PR base identity and exact source, or one ref."""
    fetch = fetch if fetch is not None else partial(api, repository=repository)
    remote = remote if remote is not None else partial(ls_remote, repository=repository)
    if pr:
        if not re.fullmatch(r"[1-9][0-9]{0,6}", pr):
            raise ValueError("invalid PR")
        data = fetch("pulls/" + pr)
        base_repository = data["base"]["repo"]
        if (base_repository["full_name"] != repository
                or base_repository.get("id") != REPOSITORY_IDS[repository]
                or data["number"] != int(pr)):
            raise ValueError("unexpected source identity")
        source = {"head": sha(data["head"]["sha"]), "base": sha(data["base"]["sha"])}
        if data["state"] == "closed":
            raise PullRequestClosedError(source)
        if data["state"] != "open":
            raise ValueError("unexpected source identity")
        return source
    if not re.fullmatch(r"refs/(heads|tags)/[A-Za-z0-9._/-]+", ref) or ".." in ref:
        raise ValueError("invalid source ref")
    try:
        commit = sha(fetch("commits/" + ref)["sha"])
    except HTTPError as error:
        # Only a spent quota falls back, and only for a branch or tag: a pull
        # request's open state and base identity still need the API.
        if not rate_limited(error):
            raise
        print("CI metadata API quota spent; reading the ref over Git", file=sys.stderr)
        commit = remote(ref)
    return {"head": commit, "base": commit}


def source_test_name(root, case, cache):
    """Match a JUnit case to a declared test without exposing its parameters."""
    module, _, class_name = case.get("classname", "").rpartition(".")
    if not class_name.startswith("Test"):
        module, class_name = case.get("classname", ""), ""
    name = case.get("name", "").partition("[")[0]
    if (not re.fullmatch(r"tests(?:\.[a-zA-Z0-9_]+)*\.test_[a-zA-Z0-9_]+", module)
            or not re.fullmatch(r"test_[a-zA-Z0-9_]+", name)
            or (class_name and not re.fullmatch(r"Test[a-zA-Z0-9_]*", class_name))):
        return None
    relative = module.replace(".", "/") + ".py"
    if relative not in cache:
        source = root / relative
        declarations = {}
        if source.is_file() and source.resolve() == source:
            try:
                tree = ast.parse(source.read_bytes())
            except (OSError, SyntaxError, ValueError, RecursionError, MemoryError):
                cache[relative] = declarations
                return None
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    declarations["", node.name] = node.lineno
                if isinstance(node, ast.ClassDef):
                    declarations.update(((node.name, method.name), method.lineno) for method in node.body
                                        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)))
        cache[relative] = declarations
    if (class_name, name) in cache[relative]:
        return ("::".join(part for part in (relative, class_name, name) if part),
                cache[relative][class_name, name])
    return None


def write_diagnostics(diagnostics, head):
    """Show a bounded list in the job summary; the artifact has the full list."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path or not diagnostics:
        return
    with open(path, "a", encoding="utf-8") as output:
        output.write("## Failed, errored, and skipped tests\n\n")
        for case in diagnostics[:50]:
            test = case["test"] or "source name unavailable"
            ordinal = f'case {case["id"]}'
            if case["line"] is not None:
                source = test.split("::", 1)[0]
                ordinal = f"[{ordinal}](https://github.com/{FORK}/blob/{head}/{source}#L{case['line']})"
            output.write(f'- {case["outcome"]} · {ordinal} · `{test}`\n')
        if len(diagnostics) > 50:
            output.write("\nSee verified-source-evidence for the full list.\n")


def collect(path, source_root=None, *, public_root=None, public_base=None):
    """Reconcile declared JUnit totals with every serialized anonymous case."""
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("oversized JUnit")
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root)
    if root.tag not in ("testsuite", "testsuites") or not suites:
        raise ValueError("invalid JUnit structure")
    counts = dict.fromkeys(STATES, 0)
    cases = []
    diagnostics = []
    declarations = {}
    for suite in suites:
        if suite.tag != "testsuite" or suite.find("testsuite") is not None:
            raise ValueError("invalid nested suite")
        actual = dict.fromkeys(STATES, 0)
        for case in suite.findall("testcase"):
            outcomes = [state for tag, state in (("failure", "failed"), ("error", "error"),
                        ("skipped", "skipped")) if case.find(tag) is not None]
            if len(outcomes) > 1:
                raise ValueError("conflicting outcomes")
            state = outcomes[0] if outcomes else "passed"
            actual[state] += 1
            record = {"id": len(cases) + 1, "outcome": state}
            cases.append(record)
            if source_root is not None and state != "passed":
                test, line = source_test_name(source_root, case.attrib, declarations) or (None, None)
                diagnostics.append({**record, "test": test, "line": line})
            if public_root is not None and state in ("failed", "error") and len(diagnostics) < 25:
                name = public_test_name(case.attrib, public_root, public_base)
                diagnostics.append({"id": record["id"], "test": name})
        expected = {key: int(suite.attrib[key]) for key in ("tests", "failures", "errors", "skipped")}
        if (min(expected.values()) < 0 or expected["tests"] != sum(actual.values())
                or expected["failures"] != actual["failed"] or expected["errors"] != actual["error"]
                or expected["skipped"] != actual["skipped"]):
            raise ValueError("JUnit count mismatch")
        for state in STATES:
            counts[state] += actual[state]
    if not cases:
        raise ValueError("no test cases")
    return counts, cases, diagnostics


def pin(args):
    """Save the pre-test source snapshot after checking the exact checkout."""
    repository = workflow_repository()
    target = live(args.pr, args.ref, repository=repository)
    if (repository == FORK and args.pr and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
            and target["base"] != os.environ.get("CI_EVIDENCE_EVENT_BASE")):
        raise SourcePinError("live base does not match the workflow event base")
    if target["head"] != sha(args.expected):
        raise SourcePinError("live revision does not match the expected revision")
    if not clean(args.root, target["head"]):
        raise SourcePinError("checkout is unclean, inaccessible, or at the wrong revision")
    write(args.private / "pin.json", {
        **target, "repository": repository, "pr": args.pr, "ref": args.ref})


def run(args):
    """Run pytest with bounded time and private output, without metadata tokens."""
    target = read(args.private / "pin.json")
    result = {"environment": "FAIL", "test": "NOT_RUN", "exit": None}
    if test_environment() and clean(args.root, sha(target["head"])):
        result["environment"] = "PASS"
        command = [sys.executable, "-m"]
        if args.coverage:
            command.extend(("coverage", "run", "--source=romarr",
                            "--data-file=" + str(args.private / ".coverage"), "-m"))
        command.extend(("pytest", *(["tests/"] if args.scope == "full" else STRUCTURAL),
                        "-q", "--junitxml=" + str(args.private / "junit.xml")))
        with (args.private / "pytest.log").open("wb") as output:
            worker = subprocess.Popen(command, cwd=args.root, env=test_env(), stdout=output,
                                      stderr=subprocess.STDOUT, start_new_session=True)
            try:
                result["exit"] = worker.wait(timeout=2400)
                result["test"] = "PASS" if result["exit"] == 0 else "FAIL"
            except subprocess.TimeoutExpired:
                os.killpg(worker.pid, signal.SIGKILL)
                worker.wait()
                result["test"] = "TIMEOUT"
    write(args.private / "run.json", result)


def finalize(args):
    """Publish sanitized accounting and independently verify the live source."""
    target = read(args.private / "pin.json")
    args.public.mkdir(parents=True, exist_ok=False)
    summary = {"schema": 1, "repository": target["repository"], "tested_head": sha(target["head"]),
               "tested_base": sha(target["base"]), "scope": args.scope,
               "environment": "FAIL", "test": "NOT_RUN", "collection": "FAIL",
               "source": "STALE_OR_UNVERIFIED", "exit": None, "counts": None}
    diagnostics = []
    source_root = None
    try:
        result = read(args.private / "run.json")
        if (result["environment"] not in ("PASS", "FAIL")
                or result["test"] not in ("PASS", "FAIL", "NOT_RUN", "TIMEOUT")
                or (result["exit"] is not None and type(result["exit"]) is not int)):
            raise ValueError("invalid run status")
        summary.update({key: result[key] for key in ("environment", "test", "exit")})
        source_root = (args.root.resolve() if target["repository"] == FORK
                       and clean(args.root, target["head"]) else None)
        public_root = args.root if target["repository"] == REPOSITORY else None
        counts, cases, diagnostics = collect(args.private / "junit.xml", source_root,
                                             public_root=public_root, public_base=target["base"])
        summary.update(counts=counts, collection="PASS")
        if summary["exit"] == 0 and (counts["failed"] or counts["error"]):
            summary["test"] = "FAIL"
        write(args.public / "cases.json", cases)
    except (OSError, ValueError, KeyError, ET.ParseError):
        pass
    pinned = {key: target[key] for key in ("head", "base")}
    try:
        repository = workflow_repository()
        if repository == target["repository"]:
            observed = live(target["pr"], target["ref"], repository=repository)
            if observed == pinned and clean(args.root, target["head"]):
                summary["source"] = "UNCHANGED"
                if repository == FORK and source_root is not None:
                    summary["diagnostics"] = diagnostics
                if repository == REPOSITORY and diagnostics:
                    summary["failed_cases"] = diagnostics
    except PullRequestClosedError as error:
        if error.source == pinned:
            summary["source"] = "PR_CLOSED_DURING_RUN"
    except HTTPError as error:
        if rate_limited(error):
            print(
                f"Test outcome: {summary['test']}. GitHub rate-limited source verification.",
                file=sys.stderr,
            )
    except subprocess.SubprocessError:
        print(
            f"Test outcome: {summary['test']}. Git source verification failed.",
            file=sys.stderr,
        )
    except (OSError, ValueError, KeyError):
        pass
    write(args.public / "summary.json", summary)
    try:
        write_diagnostics(summary.get("diagnostics", []), summary["tested_head"])
    except OSError:
        print("Job summary unavailable; publishing the evidence artifact.", file=sys.stderr)
    members = sorted(p.name for p in args.public.iterdir() if p.name in FILES)
    write(args.public / "manifest.json", {name: hashlib.sha256((args.public / name).read_bytes()).hexdigest()
                                        for name in members})


def main():
    """Dispatch one isolated CI evidence step; never expose exception contents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("pin", "run", "finalize", "gate"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--private", type=Path, required=True)
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--scope", choices=("full", "structural"), default="full")
    parser.add_argument("--pr", default=os.environ.get("CI_EVIDENCE_PR", ""))
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF", ""))
    parser.add_argument("--expected", default=os.environ.get("CI_EVIDENCE_HEAD", ""))
    args = parser.parse_args()
    args.private = args.private.resolve()
    args.public = args.public.resolve()
    if args.private == args.public or args.private.is_relative_to(args.public):
        raise ValueError("raw output must remain outside public artifacts")
    if args.mode == "gate":
        raise SystemExit(0 if gate(args) else 1)
    globals()[args.mode](args)


if __name__ == "__main__":
    try:
        main()
    except SourcePinError as error:
        print(f"CI source pin rejected: {error}", file=sys.stderr)
        raise SystemExit(2)
    except HTTPError as error:
        print(f"CI metadata lookup failed: HTTP {error.code}", file=sys.stderr)
        raise SystemExit(2)
    except (URLError, TimeoutError):
        print("CI metadata lookup failed: connection or timeout error", file=sys.stderr)
        raise SystemExit(2)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, ET.ParseError):
        print("CI evidence could not be verified", file=sys.stderr)
        raise SystemExit(2)
