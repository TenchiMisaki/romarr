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
import io
import os
import re
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

# Fork-specific evidence extension. Shared definitions are taken from the
# exact upstream helper installed beside this file by the guarded CI selector.
_shared_spec = importlib.util.spec_from_file_location(
    "_romarr_upstream_ci_evidence", Path(__file__).resolve().with_name("ci_evidence.py"))
if _shared_spec is None or _shared_spec.loader is None:
    raise RuntimeError("Missing exact shared CI evidence helper")
_shared = importlib.util.module_from_spec(_shared_spec)
_shared_spec.loader.exec_module(_shared)
api = _shared.api
ls_remote = _shared.ls_remote
repository_name = _shared.repository_name
SourcePinError = _shared.SourcePinError
clean = _shared.clean
gate = _shared.gate
pin = _shared.pin
rate_limited = _shared.rate_limited
read = _shared.read
sha = _shared.sha
test_env = _shared.test_env
test_environment = _shared.test_environment
write = _shared.write

REPOSITORY = _shared.REPOSITORY
REPOSITORY_ID = _shared.REPOSITORY_ID
# Named head-source diagnostics are specific to the contributor fork.
FORK = "TenchiMisaki/romarr"
FORK_ID = 1486459831
FILES = _shared.FILES
STRUCTURAL = _shared.STRUCTURAL


class PullRequestClosedError(ValueError):
    """Carry the verified head and base of a closed pull request."""

    def __init__(self, source):
        super().__init__("pull request is closed")
        self.source = source


def repository_identity(fetch=None):
    """Use the shared live repository verification for the selected source."""
    return _shared.repository_identity(fetch or api)


def live(pr, ref, fetch=None, remote=None, *, repository=REPOSITORY, repo_id=REPOSITORY_ID):
    """Reuse exact upstream verification, reporting only verified PR closure."""
    lookup = fetch or (lambda path: api(path, repository=repository))

    def observe(path):
        data = lookup(path)
        if pr and data["state"] == "closed":
            base_repository = data["base"]["repo"]
            if (base_repository["full_name"], base_repository["id"], data["number"]) == (
                    repository, repo_id, int(pr)):
                raise PullRequestClosedError(
                    {"head": sha(data["head"]["sha"]), "base": sha(data["base"]["sha"])})
        return data

    return _shared.live(pr, ref, fetch=observe, remote=remote,
                        repository=repository, repo_id=repo_id)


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


class _JUnitSnapshot(io.BytesIO):
    """Provide the shared collector with the size of a single bounded snapshot."""

    def stat(self):
        return SimpleNamespace(st_size=len(self.getbuffer()))


def collect(path, source_root=None, *, public_root=None, public_base=None):
    """Use upstream JUnit validation and add names only for private fork evidence."""
    if source_root is None:
        return _shared.collect(path, public_root, public_base)
    if public_root is not None:
        raise ValueError("conflicting diagnostic sources")

    limit = 32 * 1024 * 1024
    with path.open("rb") as raw:
        snapshot = raw.read(limit + 1)
    if len(snapshot) > limit:
        raise ValueError("oversized JUnit")
    counts, cases, _ = _shared.collect(_JUnitSnapshot(snapshot))
    root = ET.parse(io.BytesIO(snapshot)).getroot()
    suites = (root,) if root.tag == "testsuite" else root
    case_nodes = (case for suite in suites for case in suite.findall("testcase"))
    diagnostics = []
    declarations = {}
    for record, case in zip(cases, case_nodes, strict=True):
        if record["outcome"] != "passed":
            test, line = source_test_name(source_root, case.attrib, declarations) or (None, None)
            diagnostics.append({**record, "test": test, "line": line})
    return counts, cases, diagnostics


def run(args):
    """Use upstream execution unless the fork requests coverage measurement."""
    if not args.coverage:
        _shared.run(args)
        return
    target = read(args.private / "pin.json")
    receipt = args.private / "run.json"
    if not test_environment() or not clean(args.root, sha(target["head"])):
        write(receipt, {"environment": "FAIL", "test": "NOT_RUN", "exit": None})
        return

    command = [sys.executable, "-m", "coverage", "run", "--source=romarr",
               "--data-file=" + str(args.private / ".coverage"), "-m", "pytest",
               *(["tests/"] if args.scope == "full" else STRUCTURAL),
               "-q", "--junitxml=" + str(args.private / "junit.xml")]
    with (args.private / "pytest.log").open("wb") as output, subprocess.Popen(
            command, cwd=args.root, env=test_env(), stdout=output,
            stderr=subprocess.STDOUT, start_new_session=True) as worker:
        try:
            exit_code = worker.wait(timeout=2400)
            outcome = "PASS" if exit_code == 0 else "FAIL"
        except subprocess.TimeoutExpired:
            os.killpg(worker.pid, signal.SIGKILL)
            worker.wait()
            exit_code, outcome = None, "TIMEOUT"
    write(receipt, {"environment": "PASS", "test": outcome, "exit": exit_code})


def read_run_status(path):
    """Validate the private runner receipt before exposing its status fields."""
    result = read(path)
    if result["environment"] not in ("PASS", "FAIL"):
        raise ValueError("invalid environment status")
    if result["test"] not in ("PASS", "FAIL", "NOT_RUN", "TIMEOUT"):
        raise ValueError("invalid test status")
    if result["exit"] is not None and type(result["exit"]) is not int:
        raise ValueError("invalid exit status")
    return {key: result[key] for key in ("environment", "test", "exit")}


def finalize(args):
    """Publish sanitized accounting and independently verify the live source."""
    target = read(args.private / "pin.json")
    args.public.mkdir(parents=True, exist_ok=False)
    summary = {"schema": 1, "repository": repository_name(target["repository"]), "tested_head": sha(target["head"]),
               "tested_base": sha(target["base"]), "scope": args.scope,
               "environment": "FAIL", "test": "NOT_RUN", "collection": "FAIL",
               "source": "STALE_OR_UNVERIFIED", "exit": None, "counts": None}
    diagnostics = []
    source_root = None
    try:
        summary.update(read_run_status(args.private / "run.json"))
        own_fork = (target["repository"], target["repo_id"]) == (FORK, FORK_ID)
        own_source = own_fork and (not target["pr"] or os.environ.get("CI_EVIDENCE_PUBLIC_PR") == "false")
        source_root = (args.root.resolve() if own_source
                       and clean(args.root, target["head"]) else None)
        public_root = None if source_root is not None else args.root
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
        repository, repo_id = repository_identity()
        if (repository, repo_id) != (target["repository"], target["repo_id"]):
            raise SourcePinError("workflow repository changed")
        observed = live(target["pr"], target["ref"], repository=repository, repo_id=repo_id)
        if observed == pinned and clean(args.root, target["head"]):
            summary["source"] = "UNCHANGED"
            if source_root is not None:
                summary["diagnostics"] = diagnostics
            elif diagnostics:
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
    except (OSError, ValueError, KeyError, TypeError):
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
    for destination in ("private", "public"):
        parser.add_argument("--" + destination, type=Path, required=True)
    parser.add_argument("--coverage", action="store_true")
    parser.add_argument("--scope", choices=("full", "structural"), default="full")
    for option, variable in (("pr", "CI_EVIDENCE_PR"), ("ref", "GITHUB_REF"),
                             ("expected", "CI_EVIDENCE_HEAD")):
        parser.add_argument("--" + option, default=os.environ.get(variable, ""))
    args = parser.parse_args()
    args.private, args.public = (directory.resolve() for directory in (args.private, args.public))
    if args.private == args.public or args.private.is_relative_to(args.public):
        raise ValueError("raw output must remain outside public artifacts")
    if args.mode == "gate":
        raise SystemExit(0 if gate(args) else 1)
    globals()[args.mode](args)


def cli():
    """Keep the exit code and allowed diagnostics consistent for every failure."""
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, ET.ParseError) as error:
        if isinstance(error, SourcePinError):
            message = f"CI source pin rejected: {error}"
        elif isinstance(error, HTTPError):
            message = f"CI metadata lookup failed: HTTP {error.code}"
        elif isinstance(error, (URLError, TimeoutError)):
            message = "CI metadata lookup failed: connection or timeout error"
        else:
            message = "CI evidence could not be verified"
        print(message, file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    cli()
