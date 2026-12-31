"""Exercise the fork-only scanner and accessibility policy without calling external tools."""
import ast
import importlib.util
import json
import re
import sys
import textwrap
from pathlib import Path
from types import CodeType, FunctionType, SimpleNamespace

import pytest
from test_fork_ci_evidence import select_evidence
from test_fork_ci_evidence import selection_history as selection_history

ROOT = Path(__file__).resolve().parents[1]


def load_helper(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scanner = load_helper(ROOT / "checks/quality/scanner_scope.py")


@pytest.fixture
def scope():
    return {
        "counts": {"jscpd": 3, "python": 2, "java": 1, "requirements": 1, "shell": 2, "docker": 1},
        "inputs": {"workflows": [".github/workflows/a.yml", ".github/workflows/b.yml"]},
        "deptry_source_count": 2,
    }


def test_jscpd_reports_clone_groups(scope):
    report = {"statistics": {"total": {"sources": 3}}, "duplicates": []}
    assert "0 clone groups" in scanner.jscpd_summary(scope, report, 0)
    report["duplicates"].append({"firstFile": "a", "secondFile": "b"})
    assert "1 clone groups" in scanner.jscpd_summary(scope, report, 0)


@pytest.mark.parametrize(("total", "message"), [(True, "not verified"), (-1, "not verified")])
def test_skylos_blocks_invalid_counts(scope, total, message):
    report = {"analysis_summary": {"total_files": 2}, "analysis_errors": [], "issue_summary": {"total": total}}
    with pytest.raises(ValueError, match=message):
        scanner.skylos_summary(scope, report, 0)


def test_skylos_accepts_only_clean_complete_analysis(scope):
    report = {"analysis_summary": {"total_files": 2}, "analysis_errors": [], "issue_summary": {"total": 0}}
    assert "0 reported findings" in scanner.skylos_summary(scope, report, 0)
    report["issue_summary"]["total"] = 1
    assert "1 reported findings" in scanner.skylos_summary(scope, report, 1)


def test_pmd_reports_consistent_findings(scope):
    report = {"processingErrors": [], "configurationErrors": [], "files": [{"violations": [{}]}]}
    assert "1 violations" in scanner.pmd_summary(scope, report, 4)
    with pytest.raises(ValueError, match="disagree"):
        scanner.pmd_summary(scope, report, 0)


@pytest.mark.parametrize(("data", "warning", "status", "blocked"), [
    ([], "", 0, False),
    ([{"error": "DEP001"}], "", 1, True),
    ([], "Assuming the corresponding module name", 0, True),
])
def test_deptry_blocks_findings_and_metadata_warnings(scope, tmp_path, data, warning, status, blocked):
    (tmp_path / "deptry.stderr").write_text(warning, encoding="utf-8")
    result = scanner.deptry_summary(scope, data, status, tmp_path)
    assert f"{len(data)} findings" in result
    assert ("1 metadata warnings" in result) == bool(warning)
    assert blocked == bool(data or warning)


def test_actionlint_blocks_all_known_workflows(scope):
    assert "0 findings" in scanner.actionlint_summary(scope, [], 0)
    assert "1 findings" in scanner.actionlint_summary(scope, [{"filepath": "./.github/workflows/b.yml"}], 1)


def test_shellcheck_and_hadolint_require_no_findings(scope):
    assert "2 tracked scripts" in scanner.shellcheck_summary(scope, [], 0)
    assert "1 reported findings" in scanner.shellcheck_summary(scope, [{}], 1)
    with pytest.raises(ValueError, match="ShellCheck analysis failed or report invalid"):
        scanner.shellcheck_summary(scope, [], 1)
    assert "0 findings" in scanner.hadolint_summary(scope, [], 0)
    assert "1 findings" in scanner.hadolint_summary(scope, [{}], 1)
    with pytest.raises(ValueError, match="analysis failed or report invalid"):
        scanner.hadolint_summary(scope, [{"level": "info"}], 0)


@pytest.mark.parametrize("mode", ["clean", "findings", "wrong-revision", "pyright-count", "eslint-count"])
def test_combined_code_gate_matches_all_reports(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scanner, "git", lambda *args: b"candidate")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    detected = int(mode == "findings")
    reports = {
        "scope.json": {"revision": "other" if mode == "wrong-revision" else "candidate"},
        "ruff.json": [{}] * detected,
        "pmd.json": {"files": [{"violations": [{}] * detected}]},
        "pyright.json": {
            "generalDiagnostics": [{}] * detected,
            "summary": {"errorCount": detected, "warningCount": int(mode == "pyright-count"), "informationCount": 0},
        },
        "eslint.json": [{"messages": [{}] * detected, "errorCount": detected, "warningCount": int(mode == "eslint-count")}],
    }
    for name, report in reports.items():
        (tmp_path / name).write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["scanner_scope.py", str(tmp_path), "--check-code-findings"])
    if mode == "clean":
        scanner.main()
    elif mode == "findings":
        with pytest.raises(SystemExit, match="Code findings block"):
            scanner.main()
    else:
        with pytest.raises(ValueError, match="checkout|count does not match"):
            scanner.main()
        return
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    for tool in ("Ruff", "PMD", "Pyright", "ESLint"):
        assert f"- {tool}: {detected}" in summary


@pytest.mark.parametrize("mode", ["clean", "inherited", "new"])
def test_browser_gate_blocks_new_axe_targets(tmp_path, monkeypatch, capsys, mode):
    # The comparator consumes only the view inventory, not browser automation.
    monkeypatch.setitem(sys.modules, "ui_layout_fixtures", SimpleNamespace(CAPTURE_VIEWS={"fixture": None}))
    comparator = load_helper(ROOT / "checks/compare_ui_baselines.py")
    finding = [{"id": "color-contrast", "targets": [["#fixture"]]}]
    for revision in ("base", "head"):
        folder = tmp_path / revision
        folder.mkdir()
        for engine in ("chromium", "webkit"):
            (folder / f"fixture-{engine}.png").write_bytes(b"screenshot")
            has_finding = mode == "inherited" or (mode == "new" and revision == "head")
            (folder / f"fixture-{engine}.json").write_text(json.dumps(finding if has_finding else []), encoding="utf-8")
    assert comparator.main(tmp_path) is (mode == "new")
    output = capsys.readouterr().out
    assert f"Total candidate axe findings (including inherited): {0 if mode == 'clean' else 2}" in output
    assert ("New axe findings by view" in output) is (mode == "new")


def test_scanner_cli_preserves_individual_report_validation(tmp_path, monkeypatch, scope):
    """Exercise the report-validation dispatch alongside the new combined gate."""
    (tmp_path / "scope.json").write_text(json.dumps(scope), encoding="utf-8")
    (tmp_path / "hadolint.json").write_text("[]", encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(sys, "argv", ["scanner_scope.py", str(tmp_path), "--tool", "hadolint", "--status", "0"])
    scanner.main()
    assert "0 findings" in summary.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", [
    "registered", "missing-date", "missing-commit", "complete",
    "malformed-sha", "malformed-date", "wrong-repository", "wrong-base",
])
def test_sonarcloud_pr_analysis_identity_waits_for_publication(mode):
    """Exercise the production PR identity reader without an external service."""
    workflow = (ROOT / ".github/workflows/fork-sonarcloud-findings.yml").read_text(encoding="utf-8")
    script = textwrap.dedent(workflow.split("          python3 -u - <<'PY'\n", 1)[1].split("\n          PY", 1)[0])
    function = next(node for node in ast.parse(script).body
                    if isinstance(node, ast.FunctionDef) and node.name == "analysis_identity")
    revision = "a" * 40
    date = "2026-12-31T17:22:12+0000"
    row = {"key": "135", "url": "https://github.com/TenchiMisaki/romarr/pull/135", "base": "main"}
    if mode not in ("registered", "missing-date"):
        row["analysisDate"] = date
    if mode not in ("registered", "missing-commit"):
        row["commit"] = {"sha": revision}
    if mode == "malformed-sha":
        row["commit"] = {"sha": "not-a-revision"}
    elif mode == "malformed-date":
        row["analysisDate"] = 42
    elif mode == "wrong-repository":
        row["url"] = "https://github.com/BlizzHacker/romarr/pull/135"
    elif mode == "wrong-base":
        row["base"] = "other"
    def api(path, **params):
        assert path == "project_pull_requests/list"
        assert params == {"project": "TenchiMisaki_romarr"}
        return {"pullRequests": [row]}

    # Compile only the parsed function; no workflow startup or network code is run.
    # The synthetic filename prevents coverage reporting on a nonexistent Python source.
    compiled = compile(ast.Module(body=[function], type_ignores=[]), "<sonarcloud-workflow>", "exec")
    code = next(item for item in compiled.co_consts if isinstance(item, CodeType))
    identity = FunctionType(code, {
        "pr": "135",
        "project": "TenchiMisaki_romarr",
        "os": SimpleNamespace(environ={"PR_BASE": "main"}),
        "re": re,
        "api": api,
    })
    if mode.startswith(("malformed", "wrong")):
        with pytest.raises(SystemExit, match="SonarCloud"):
            identity()
    else:
        assert identity() == ((revision, date) if mode == "complete" else None)

# Exact-base comparison: one fixed finding must not cancel one newly added one.
policy = load_helper(ROOT / "checks/quality/finding_policy.py")


@pytest.mark.parametrize("tool,filename,report", [
    ("ruff", "ruff.json", [{"filename": "input.py", "location": {"row": 1}, "code": "F401", "message": "unused"}]),
    ("pyright", "pyright.json", {"generalDiagnostics": [{"file": "input.py",
        "range": {"start": {"line": 0}}, "rule": "type", "severity": "error", "message": "type"}],
        "summary": {"errorCount": 1, "warningCount": 0, "informationCount": 0}}),
    ("eslint", "eslint.json", [{"filePath": "input.py", "errorCount": 1, "warningCount": 0,
        "messages": [{"line": 1, "ruleId": "rule", "severity": 2, "message": "message"}]}]),
    ("pmd", "pmd.json", {"files": [{"filename": "input.py", "violations": [
        {"beginline": 1, "rule": "rule", "priority": 1, "description": "message"}]}]}),
    ("jscpd", "jscpd-report.json", {"duplicates": [{"format": "python", "kind": "exact",
        "fragment": "pass", "firstFile": {"name": "input.py", "start": 1, "end": 1,
            "startLoc": {"line": 1, "column": 0}, "endLoc": {"line": 1, "column": 4}},
        "secondFile": {"name": "other.py", "start": 1, "end": 1,
            "startLoc": {"line": 1, "column": 0}, "endLoc": {"line": 1, "column": 4}}}]}),
    ("skylos", "skylos.json", {"unused_functions": [{"file": "input.py", "line": 1, "name": "f"}],
        "circular_dependencies": [{"file": "other.py", "line": 1, "rule_id": "cycle", "message": "cycle"}],
        "issue_summary": {"total": 2}}),
    ("deptry", "deptry.json", [{"location": {"file": "input.py", "line": None},
        "error": {"code": "DEP001"}, "module": "module"}]),
    ("actionlint", "actionlint.json", [{"filepath": "input.py", "line": 1, "kind": "shellcheck", "message": "message"}]),
    ("shellcheck", "shellcheck.json", [{"file": "input.py", "line": 1, "code": 1, "level": "info", "message": "message"}]),
    ("hadolint", "hadolint.json", [{"file": "input.py", "line": 1, "code": "DL1", "level": "warning", "message": "message"}]),
])
def test_finding_policy_native_report_shapes(tmp_path, tool, filename, report):
    """Verify each supported native format produces stable individual identities."""
    (tmp_path / "input.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / filename).write_text(json.dumps(report), encoding="utf-8")
    (tmp_path / "deptry.stderr").write_text("Assuming the corresponding module name\n", encoding="utf-8")
    rows = policy.report_rows(tool, tmp_path, tmp_path)
    assert len(rows) == (2 if tool in {"skylos", "deptry"} else 1)


@pytest.mark.parametrize("tool,report,filename", [
    ("pyright", {"generalDiagnostics": [], "summary": {"errorCount": 1, "warningCount": 0, "informationCount": 0}}, "pyright.json"),
    ("eslint", [{"messages": [], "errorCount": 1, "warningCount": 0}], "eslint.json"),
    ("skylos", {"unused_functions": [], "circular_dependencies": [], "issue_summary": {"total": 1}}, "skylos.json"),
])
def test_finding_policy_rejects_incomplete_report(tmp_path, tool, report, filename):
    """Do not use a partial report as evidence for inherited findings."""
    (tmp_path / filename).write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="count|accounted"):
        policy.report_rows(tool, tmp_path, tmp_path)


def test_finding_policy_text_reports(tmp_path):
    """Validate Vulture and shfmt line identities and malformed output."""
    (tmp_path / "input.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "vulture.txt").write_text("input.py:1: unused f\n", encoding="utf-8")
    assert len(policy.report_rows("vulture", tmp_path, tmp_path)) == 1
    (tmp_path / "vulture.txt").write_text("bad\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unrecognized"):
        policy.report_rows("vulture", tmp_path, tmp_path)
    (tmp_path / "shfmt-fingerprints.txt").write_text(json.dumps(["input.py", 1, "remove", "pass"]) + "\n", encoding="utf-8")
    assert len(policy.report_rows("shfmt", tmp_path, tmp_path)) == 1
    with pytest.raises(ValueError, match="Unknown scanner"):
        policy.report_rows("unknown", tmp_path, tmp_path)


@pytest.mark.parametrize("mode", ["inherited", "new-same-count", "manual", "bad-base", "bad-head", "syntax", "changed-syntax", "manual-syntax"])
def test_finding_policy_exact_base(tmp_path, monkeypatch, mode):
    """Compare identities rather than counts; fail closed on wrong revision and syntax."""
    head, base = tmp_path / "quality-scope", tmp_path / "quality-baseline"
    head.mkdir()
    base.mkdir()
    for folder, name in ((head, "head"), (base, "base")):
        (folder / "input.py").write_text("a\nb\n", encoding="utf-8")
        actual = "wrong" if mode == f"bad-{name}" else name
        (folder / "scope.json").write_text(json.dumps({"revision": actual, "changed_paths": ["input.py"] if mode == "changed-syntax" else []}), encoding="utf-8")
        row = {"filename": "input.py", "location": {"row": 2 if name == "head" and mode == "new-same-count" else 1},
               "code": "invalid-syntax" if "syntax" in mode else "F401", "message": "diagnostic"}
        (folder / "ruff.json").write_text(json.dumps([row]), encoding="utf-8")
    monkeypatch.setattr(policy, "revision", lambda root: "head" if root == head else "base")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    args = () if mode.startswith("manual") else (base, base)
    if mode.startswith("bad-"):
        with pytest.raises(ValueError, match="revision mismatch"):
            policy.compare("ruff", head, head, *args)
    else:
        assert policy.compare("ruff", head, head, *args) is (mode not in {"inherited", "syntax"})
        assert (head / "ruff-comparison.json").is_file()


def test_finding_fingerprint_aligns_occurrences(tmp_path):
    base, head = tmp_path / "base", tmp_path / "head"
    base.mkdir()
    head.mkdir()
    source = "def first():\n    value = 1\ndef second():\n    value = 1\n"
    (base / "input.py").write_text(source, encoding="utf-8")
    (head / "input.py").write_text("# comment\n" + source, encoding="utf-8")
    original = policy.fingerprint(base, "input.py", 2, "F841")
    maps = {}
    assert policy.fingerprint(head, "input.py", 3, "F841", baseline_root=base, line_maps=maps) == original
    assert policy.fingerprint(head, "input.py", 5, "F841", baseline_root=base, line_maps=maps) != original
    (head / "input.py").write_text(source.replace("value = 1", "value = 2", 1), encoding="utf-8")
    assert policy.fingerprint(head, "input.py", 2, "F841", baseline_root=base, line_maps={}) != original
    (head / "new.py").write_text("pass\n", encoding="utf-8")
    assert policy.fingerprint(head, "new.py", 1, "F841", baseline_root=base, line_maps={})
    for folder, row, message in ((base, 2, "Redefinition from line 1"), (head, 2, "Redefinition from line 2")):
        (folder / "ruff.json").write_text(json.dumps([{"filename": "input.py", "location": {"row": row},
                                                     "code": "F811", "message": message}]), encoding="utf-8")
    (head / "input.py").write_text(source, encoding="utf-8")
    assert policy.report_rows("ruff", base, base) == policy.report_rows("ruff", head, head, base)


def test_finding_fingerprint_rejects_unverified_path_or_line(tmp_path):
    """Reject paths and line locations outside actual scanner evidence."""
    with pytest.raises(ValueError, match="Unexpected"):
        policy.fingerprint(tmp_path, "missing.py", 1, "rule")
    (tmp_path / "input.py").write_text("pass\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid finding line"):
        policy.fingerprint(tmp_path, "input.py", 2, "rule")


def test_finding_policy_main_dispatch(tmp_path, monkeypatch):
    """Require PR comparison and full manual audits from the CLI entry point."""
    import runpy
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    for role in ("quality-scope", "quality-baseline", "quality-base"):
        (tmp_path / role).mkdir()
    monkeypatch.setattr(policy, "compare", lambda *args: args[3] == tmp_path / "quality-baseline")
    monkeypatch.setattr(sys, "argv", ["finding_policy.py", "ruff"])
    assert policy.main()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    assert not policy.main()
    # CLI failure without reports is intentional (not a successful empty scan).
    with pytest.raises(FileNotFoundError):
        runpy.run_path(str(ROOT / "checks/quality/finding_policy.py"), run_name="__main__")

def docker_coverage_functions():
    """Load only the coverage validator helpers, not the workflow startup."""
    workflow = (ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8")
    block = workflow.split("      - name: Enforce 100% changed Python line coverage", 1)[1]
    script = textwrap.dedent(block.split("          python - <<'PY' || status=1\n", 1)[1].split("\n          PY", 1)[0])
    functions = [node for node in ast.parse(script).body if isinstance(node, ast.FunctionDef)]
    import os
    import subprocess
    import tokenize
    namespace = {"os": os, "subprocess": subprocess, "Path": Path, "re": re, "tokenize": tokenize}
    # These functions come from YAML, not a Python source file.
    compiled = compile(ast.Module(body=functions, type_ignores=[]), "<docker-coverage-workflow>", "exec")
    for code in compiled.co_consts:
        if isinstance(code, CodeType):
            namespace[code.co_name] = FunctionType(code, namespace)
    return namespace


def test_android_lint_baseline_identity(tmp_path):
    import collections
    from xml.etree.ElementTree import Element, ElementTree, SubElement, parse

    workflow = (ROOT / ".github/workflows/android-ci.yml").read_text(encoding="utf-8")
    block = workflow.split("      - name: Android Lint (new findings block)", 1)[1]
    script = textwrap.dedent(block.split("<<'PY'\n", 1)[1].split("\n          PY", 1)[0])
    functions = [node for node in ast.parse(script).body if isinstance(node, ast.FunctionDef)]
    namespace = {"collections": collections, "Path": Path, "ElementTree": SimpleNamespace(parse=parse),
                 "fingerprint": policy.fingerprint}
    compiled = compile(ast.Module(body=functions, type_ignores=[]), "<android-lint-workflow>", "exec")
    for code in compiled.co_consts:
        if isinstance(code, CodeType):
            namespace[code.co_name] = FunctionType(code, namespace)
    candidates = []
    for role in ("base", "head"):
        checkout = tmp_path / role
        checkout.mkdir()
        source = checkout / "src/example.java"
        source.parent.mkdir()
        original = "class Example {\n  warn();\n  keep();\n  warn();\n}\n"
        source.write_text(original if role == "base" else "// added\n" + original, encoding="utf-8")
        report = checkout / "lint.xml"
        root = Element("issues")
        issue = SubElement(root, "issue", id="Example", severity="Error", message="Issue")
        location = SubElement(issue, "location", file=str(source), line="2" if role == "base" else "3", column="3")
        ElementTree(root).write(report)
        issues, errors = namespace["read_report"](report, 1)
        assert errors == 1
        baseline_root = tmp_path / "base" if role == "head" else None
        candidates.append(namespace["identities"](issues, checkout, baseline_root))
        with pytest.raises(SystemExit, match="Lint execution failed"):
            namespace["read_report"](report, 2)
        if role == "head":
            location.set("line", "5")
            assert namespace["identities"]([issue], checkout, baseline_root) != candidates[0]
    assert candidates[0] == candidates[1]
    directory_issue = Element("issue", id="IconMissingDensityFolder", severity="Warning", message="Issue")
    for role in ("base", "head"):
        directory = tmp_path / role / "res"
        directory.mkdir()
        location = SubElement(directory_issue, "location", file=str(directory)) if role == "base" else directory_issue.find("location")
        location.set("file", str(directory))
        result = namespace["identities"]([directory_issue], tmp_path / role,
                                         tmp_path / "base" if role == "head" else None)
        if role == "base":
            inherited = result
        else:
            assert result == inherited
    location.set("file", str(tmp_path))
    with pytest.raises(ValueError):
        namespace["identities"]([directory_issue], tmp_path / "head")


def workflow_function(path, marker, name, globals_):
    """Load one production inline workflow function without executing the job."""
    block = (ROOT / path).read_text(encoding="utf-8").split(marker, 1)[1]
    script = textwrap.dedent(block.split("<<'PY'\n", 1)[1].split("\n          PY", 1)[0])
    node = next(node for node in ast.parse(script).body
                if isinstance(node, ast.FunctionDef) and node.name == name)
    compiled = compile(ast.Module(body=[node], type_ignores=[]), "<workflow-helper>", "exec")
    code = next(item for item in compiled.co_consts if isinstance(item, CodeType))
    defaults = tuple(ast.literal_eval(value) for value in node.args.defaults)
    return FunctionType(code, globals_, name, defaults)


def test_zizmor_uses_primary_source_occurrence(tmp_path):
    """An unrelated step insertion is inherited, but a moved finding is new."""
    import collections
    workflow = ".github/workflows/test.yml"
    old = tmp_path / "base"
    new = tmp_path / "candidate"
    for root, contents in ((old, "name: Test\n  - run: bad\n  - run: good\n  - run: bad\n"),
                           (new, "name: Test\n  - run: added\n  - run: bad\n  - run: good\n  - run: bad\n")):
        path = root / workflow
        path.parent.mkdir(parents=True)
        path.write_text(contents, encoding="utf-8")
    def report(role, row, index, feature):
        out = tmp_path / role
        out.mkdir(exist_ok=True)
        primary = {"symbolic": {"kind": "Primary", "key": {"Local": {"verbatim_path": workflow}},
                               "route": {"route": [{"Key": "jobs"}, {"Key": "job"}, {"Key": "steps"},
                                                   {"Index": index}, {"Key": "run"}]},
                               "feature_kind": "Normal", "annotation": "finding"},
                   "concrete": {"location": {"start_point": {"row": row, "column": 2}}, "feature": feature}}
        payload = [{"ident": "rule", "determinations": {"severity": "High"}, "locations": [primary]}]
        (out / "zizmor.json").write_text(json.dumps(payload), encoding="utf-8")
    reader = workflow_function(".github/workflows/actionlint.yml", "          scan_revisions scan\n          python3 -", "read",
                               {"Path": Path, "temp": tmp_path, "collections": collections,
                                "json": json, "fingerprint": policy.fingerprint})
    report("quality-baseline", 1, 0, "original entire feature")
    baseline, high = reader("quality-baseline", old)
    assert high == 1
    report("quality-scope", 2, 1, "unrelated changed feature")
    assert reader("quality-scope", new, old)[0] == baseline
    report("quality-scope", 4, 3, "same rule, another occurrence")
    assert (reader("quality-scope", new, old)[0] - baseline).total() == 1


def test_markdown_finding_keeps_occurrences(tmp_path):
    """A fixed occurrence cannot hide a new finding on a repeated line."""
    import collections
    old, new = tmp_path / "base", tmp_path / "candidate"
    for root, content in ((old, "same\ncontext\nsame\n"), (new, "intro\nsame\ncontext\nsame\n")):
        root.mkdir()
        (root / "README.md").write_text(content, encoding="utf-8")
    def report(role, line):
        out = tmp_path / role
        out.mkdir(exist_ok=True)
        (out / "links.json").write_text(json.dumps({"total": 1, "timeouts": 0, "unknown": 0,
                                                   "error_map": {}, "errors": 0}), encoding="utf-8")
        (out / "markdownlint.txt").write_text(
            f"Linting: 1 file\nSummary: 1 issue in 1 file\nREADME.md:{line}:1 error MD001/rule detail\n",
            encoding="utf-8")
    reader = workflow_function(".github/workflows/repository-docs.yml", "          scan_revisions scan\n          python3 -", "findings",
                               {"Path": Path, "temp": tmp_path, "collections": collections, "json": json,
                                "re": re, "fingerprint": policy.fingerprint})
    report("quality-baseline", 1)
    report("quality-scope", 2)
    baseline = reader("quality-baseline", old)
    assert reader("quality-scope", new, old) == baseline
    report("quality-scope", 4)
    assert (reader("quality-scope", new, old) - baseline).total() == 1


def test_fork_regression_execution_audit():
    """Reject deselected, duplicate and never-executed collected cases."""
    from checks.quality.junit_evidence import ExecutionAudit

    audit = ExecutionAudit()
    cases = [SimpleNamespace(nodeid="tests/test_fork_example.py::test_one"),
             SimpleNamespace(nodeid="tests/test_fork_example.py::test_two")]
    audit.pytest_collection_finish(SimpleNamespace(items=cases))
    assert not audit.verified()
    for case in cases:
        audit.pytest_runtest_logreport(SimpleNamespace(when="setup", passed=True, nodeid=case.nodeid))
        audit.pytest_runtest_logreport(SimpleNamespace(when="call", passed=True, nodeid=case.nodeid))
    assert audit.verified()
    audit.pytest_deselected([cases[0]])
    assert not audit.verified()
    audit.deselected.clear()
    audit.passed.append(cases[0].nodeid)
    assert not audit.verified()


def test_report_directory_rejects_unverified_roots(tmp_path):
    """Reject missing, non-directory and external scanner roots."""
    tmp_path = tmp_path.resolve()
    (tmp_path / "valid").mkdir()
    assert policy.report_directory(tmp_path, "valid") == tmp_path / "valid"
    with pytest.raises(ValueError, match="directory not verified"):
        policy.report_directory(tmp_path, "missing")
    # A regular file also fails the directory requirement, without relying on
    # elevated Windows symlink permission.
    (tmp_path / "file").write_text("not a directory", encoding="utf-8")
    with pytest.raises(ValueError, match="directory not verified"):
        policy.report_directory(tmp_path, "file")
    with pytest.raises(ValueError, match="directory not verified"):
        policy.report_directory(tmp_path / "valid", str(tmp_path))


def test_coverage_rename_and_changed_line(selection_history, monkeypatch):
    """A pure rename adds no statements; a modified renamed file has only its edit."""
    root = selection_history.repo
    git = selection_history.git
    monkeypatch.chdir(root)
    (root / "old.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n", encoding="utf-8")
    git("add", "old.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    monkeypatch.setattr(policy, "scanner_git", lambda *args: base.encode())
    assert policy.revision(root) == base
    git("mv", "old.py", "new.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "rename")
    changed = docker_coverage_functions()["changed_python"]
    assert list(changed(base)) == []
    (root / "new.py").write_text("a = 1\nb = 2\nc = 9\nd = 4\ne = 5\n", encoding="utf-8")
    git("add", "new.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "edit")
    assert list(changed(base)) == [("new.py", {3})]


def test_coverage_continuation_and_comment_only(tmp_path, monkeypatch):
    """Exercise missing/excluded statements with the same translated-line contract."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "comments.py").write_text("# first\n", encoding="utf-8")
    (tmp_path / "expression.py").write_text("values = [\n    1,\n    2,\n    # comment\n]\n", encoding="utf-8")
    helpers = docker_coverage_functions()
    class Parser:
        def __init__(self, filename):
            self.statements = {1} if filename == "expression.py" else set()
            self.excluded = set()
        def parse_source(self):
            pass
        def translate_lines(self, lines):
            return {1} if self.statements and lines else set()
    helpers["PythonParser"] = Parser
    uncovered = helpers["uncovered"]
    assert uncovered("comments.py", {1}, None) == ([], [])
    assert uncovered("expression.py", {4}, None) == ([], [])
    assert uncovered("expression.py", {3}, None) == ([1], [])
    assert uncovered("expression.py", {3}, {"executed_lines": [], "missing_lines": [1], "excluded_lines": []}) == ([1], [])
    assert uncovered("expression.py", {3}, {"executed_lines": [1], "missing_lines": [], "excluded_lines": []}) == ([], [])
    assert uncovered("expression.py", {3}, {"executed_lines": [], "missing_lines": [], "excluded_lines": [1]}) == ([1], [1])


@pytest.mark.parametrize("mode", ["pass", "empty", "duplicate", "missing-name",
                                  "count", "suite-skip", "case-skip", "wrong-expected", "cancel-count", "nested", "orphan", "root-suite"])
def test_shared_junit_validation(mode):
    """Every fork-owned validator rejects unexpected skips and inconsistent reports."""
    from xml.etree.ElementTree import Element, ElementTree, SubElement

    from checks.quality.junit_evidence import require_passing_cases

    root = Element("testsuites")
    suite = SubElement(root, "testsuite", tests="1", failures="0", errors="0", skipped="0")
    case = SubElement(suite, "testcase", classname="suite", name="case")
    expected = 1
    if mode == "empty":
        suite.remove(case)
        suite.set("tests", "0")
    elif mode == "duplicate":
        SubElement(suite, "testcase", classname="suite", name="case")
        suite.set("tests", "2")
        expected = 2
    elif mode == "missing-name":
        case.attrib.pop("name")
    elif mode == "count":
        suite.set("tests", "2")
    elif mode == "suite-skip":
        suite.set("skipped", "1")
    elif mode == "case-skip":
        SubElement(case, "skipped")
    elif mode == "wrong-expected":
        expected = 2
    elif mode == "cancel-count":
        suite.set("tests", "0")
        second = SubElement(root, "testsuite", tests="2", failures="0", errors="0", skipped="0")
        SubElement(second, "testcase", classname="other", name="case")
        expected = 2
    elif mode == "nested":
        SubElement(suite, "testsuite", tests="0", failures="0", errors="0", skipped="0")
    elif mode == "orphan":
        SubElement(root, "testcase", classname="orphan", name="case")
    elif mode == "root-suite":
        root = suite
    if mode in {"pass", "root-suite"}:
        assert require_passing_cases(ElementTree(root), expected_count=expected) == [case]
    else:
        with pytest.raises(ValueError):
            require_passing_cases(root, expected_count=expected)


@pytest.mark.parametrize(("source", "flow", "expected"), [
    ("scripts/ci_evidence.py", False, "clean"),
    ("feature.txt", False, "blocking"),
    ("scripts/ci_evidence.py", True, "blocking"),
    ("missing.py", False, "blocking"),
])
def test_snyk_exact_pr_line_scope(selection_history, source, flow, expected):
    """Run the inline SARIF decision on a real synthetic merge, without Snyk quota."""
    history = selection_history
    history.git("switch", "--detach", history.base)
    history.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "merge", "--no-ff", "-m", "Synthetic PR", history.contribution)
    event = history.destination / "event.json"
    event.write_text(json.dumps({"pull_request": {
        "base": {"sha": history.base}, "head": {"sha": history.contribution}}}), encoding="utf-8")
    merge = history.git("rev-parse", "HEAD")

    def sarif_location(path):
        return {"physicalLocation": {"artifactLocation": {"uri": path}, "region": {"startLine": 1}}}

    result = {"ruleId": "fixture", "level": "error", "locations": [sarif_location(source)]}
    if flow:
        result["codeFlows"] = [{"threadFlows": [{"locations": [{"location": sarif_location("feature.txt")}]}]}]
    report = history.destination / "snyk.json"
    report.write_text(json.dumps({"version": "2.1.0", "runs": [{
        "tool": {"driver": {"name": "Fixture"}}, "results": [result]}]}), encoding="utf-8")
    shell = (ROOT / ".github/scripts/snyk-scan.sh").read_text(encoding="utf-8")
    script = shell.split("<<'PY'\n", 1)[1].split("\nPY", 1)[0]
    history.selector = f"import sys\nsys.argv = {[str(report), str(report), '1', 'code']!r}\n" + script
    actual = select_evidence(history, merge, GITHUB_EVENT_PATH=str(event), GITHUB_SHA=merge)
    assert actual.returncode == 0, actual.stderr
    assert actual.stdout.strip() == expected


def test_android_declared_inventory_rejects_omissions(tmp_path):
    """A passing subset cannot satisfy the full instrumentation case inventory."""
    from checks.quality.junit_evidence import (
        android_case_inventory,
        require_exact_inventory,
    )
    (tmp_path / "Example.java").write_text(
        "package org.romarr.android;\nclass Example {\n"
        " @Test public void first() {}\n @Test public void second() {}\n}\n", encoding="utf-8")
    expected = {("org.romarr.android.Example", "first"), ("org.romarr.android.Example", "second")}
    assert android_case_inventory(tmp_path) == expected
    require_exact_inventory(expected, expected)
    with pytest.raises(ValueError, match="missing"):
        require_exact_inventory(expected, {("org.romarr.android.Example", "first")})
    (tmp_path / "Unknown.kt").write_text("class Unknown", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported"):
        android_case_inventory(tmp_path)


@pytest.mark.parametrize("response,valid", [
    ({"total": 0, "paging": {"total": 0}, "issues": []}, True),
    ({"total": 2, "paging": {"total": 2}, "issues": [{"key": "issue"}]}, True),
    ({"total": 0, "paging": {"total": 0}}, False),
    ({"total": 0, "paging": {"total": 0}, "issues": [{"key": "issue"}]}, False),
    ({"total": 1, "paging": {"total": 1}, "issues": []}, False),
    ({"total": 1, "paging": {"total": 0}, "issues": [{"key": "issue"}]}, False),
])
def test_sonarcloud_issue_collection(response, valid):
    """A count is valid only when the requested page actually corroborates it."""
    reader = workflow_function(".github/workflows/fork-sonarcloud-findings.yml",
                               "          python3 -u - ", "verified_issue_count", {})
    if valid:
        assert reader(response, 1) == response["total"]
    else:
        with pytest.raises(SystemExit, match="SonarCloud"):
            reader(response, 1)


def test_shfmt_edits_ignore_changed_diff_context(tmp_path):
    """Preserve actual edited occurrences, independent of nearby non-edit text."""
    first = ["if true; then", "echo one", "fi", "echo three"]
    second = [*first[:3], "echo changed"]
    template = "--- sample.sh\n+++ sample.sh\n@@ -1,4 +1,4 @@\n if true; then\n-echo one\n+  echo one\n fi\n "
    a = policy.diff_edits(template + first[-1] + "\n", first)
    b = policy.diff_edits(template + second[-1] + "\n", second)
    assert a == b == [(2, "remove", "echo one"), (2, "add", "  echo one")]
    with pytest.raises(ValueError, match="does not match"):
        policy.diff_edits(template + "incorrect\n", second)
    old, new = tmp_path / "base", tmp_path / "head"
    for root, lines in ((old, first), (new, ["# intro", *second])):
        root.mkdir()
        (root / "sample.sh").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert policy.fingerprint(old, "sample.sh", 2, "remove", "echo one") == policy.fingerprint(
        new, "sample.sh", 3, "remove", "echo one", baseline_root=old, line_maps={})


def test_mutations_preserve_occurrence_and_ignore_outcome(tmp_path):
    """Identical mutations in different statements remain separate identities."""
    source = "def demo():\n    value = 1\n    keep()\n    value = 1\n"
    first = "--- x\n+++ x\n@@ -1,4 +1,4 @@\n def demo():\n-    value = 1\n+    value = 2\n     keep()\n     value = 1\n"
    second = "--- x\n+++ x\n@@ -1,4 +1,4 @@\n def demo():\n     value = 1\n     keep()\n-    value = 1\n+    value = 2\n"
    function = "romarr.version.x_demo"
    a = policy.mutation_edits(source, function, first)
    b = policy.mutation_edits(source, function, second)
    assert a != b
    old, new = tmp_path / "base", tmp_path / "head"
    for root, text in ((old, source), (new, "# new comment\n" + source)):
        (root / "romarr").mkdir(parents=True)
        (root / "romarr/version.py").write_text(text, encoding="utf-8")
    current = policy.mutation_edits("# new comment\n" + source, function, first)
    reference, reference_outcomes = policy.mutation_identities([(function, "no tests", a)], old)
    candidate, candidate_outcomes = policy.mutation_identities([(function, "survived", current)], new, old)
    assert reference == candidate and reference_outcomes != candidate_outcomes
    different, _ = policy.mutation_identities([(function, "survived", b)], old)
    assert (different - reference).total() == 1


def test_jscpd_inherited_subset_pair_and_new_copy(tmp_path):
    """Deleting or trimming old clones passes; an added copy or extension is new."""
    import collections

    old, new = tmp_path / "base", tmp_path / "head"
    old.mkdir()
    new.mkdir()
    lines = [f"line_{i}" for i in range(1, 7)]
    for name in ("a.py", "b.py", "c.py"):
        (old / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, content in (("b.py", [*lines[:2], *lines[3:], "added"]), ("c.py", lines), ("d.py", lines)):
        (new / name).write_text("\n".join(content) + "\n", encoding="utf-8")
    def member(path, start, end):
        return {"name": path, "start": start, "end": end, "startLoc": {"line": start, "column": 0},
                "endLoc": {"line": end, "column": 2}}
    def pair(a, a_end, b, b_end):
        return {"format": "python", "kind": "exact", "fragment": "example",
                "firstFile": member(a, 1, a_end), "secondFile": member(b, 1, b_end)}
    baseline = [pair("a.py", 6, "b.py", 6), pair("a.py", 6, "c.py", 6)]
    candidate = [pair("b.py", 5, "c.py", 6), pair("b.py", 6, "c.py", 6),
                 pair("c.py", 6, "d.py", 6)]
    rows = collections.Counter(policy.clone_key(new, row, {}, old) for row in candidate)
    inherited = policy.inherited_clones(candidate, baseline, new, old, rows)
    assert inherited.total() == 1
    assert inherited[policy.clone_key(new, candidate[0], {}, old)] == 1
    assert (rows - inherited).total() == 2


def test_secret_history_remerge_gate():
    """Only supported merge resolutions are eligible for the PR history scan."""
    workflow = (ROOT / ".github/workflows/repository-secret-patterns.yml").read_text(encoding="utf-8")
    assert "--diff-merges=remerge" in workflow
    assert "--min-parents=3" in workflow
    assert "--diff-merges=first-parent" not in workflow


def test_macos_carry_forward_preserves_original_no_runner_evidence():
    """Targeted reruns may copy cancelled checks without copying annotations."""
    marker = "      - name: Verify macOS results without changing the maintainer jobs"
    globals_ = {"re": re, "run_id": "55", "head": "a" * 40}
    copied = workflow_function(".github/workflows/cross-platform.yml", marker, "copied_cancellation", globals_)
    globals_["copied_cancellation"] = copied
    matches = workflow_function(".github/workflows/cross-platform.yml", marker, "carry_forward_matches", globals_)
    prior = {"name": "macOS Suite / py3.13", "run_id": 55, "head_sha": "a" * 40, "run_attempt": 1,
             "status": "completed", "conclusion": "cancelled", "runner_id": 0, "steps": [],
             "created_at": "2026-12-31T20:42:57Z", "completed_at": "2026-12-31T20:58:31Z"}
    current = {**prior, "run_attempt": 2, "runner_id": None, "created_at": "2026-12-31T21:17:25Z"}
    assert copied(current) and matches(current, prior, 1)
    assert not matches(current, {**prior, "head_sha": "b" * 40}, 1)
    assert not matches(current, {**prior, "conclusion": "failure"}, 1)
    assert not matches(current, {**prior, "steps": [{"name": "Whole suite"}]}, 1)
    assert not copied({**current, "completed_at": "2026-12-31T21:18:25Z"})
    assert not copied({**current, "runner_id": 8})


@pytest.mark.parametrize(("diff", "source", "message"), [
    ("@@ -0,0 +1 @@\n+new\n", [], "insertion occurrence"),
    ("@@ -1,2 +1,2 @@\n-a\n+b\n@@ -1 +1 @@\n-a\n+b\n", ["a"], "Incomplete unified diff hunk"),
    ("@@ -1 +1 @@\n?bad\n", ["a"], "Unexpected unified diff row"),
    ("@@ -1,0 +1,0 @@\n+new\n", ["a"], "exceeds reported range"),
    ("@@ -1 +1 @@\n a\n", ["a"], "Incomplete or empty unified diff"),
])
def test_diff_rejects_unverified_hunks(diff, source, message):
    with pytest.raises(ValueError, match=message):
        policy.diff_edits(diff, source)


def test_diff_insertions_keep_distinct_original_anchors():
    assert policy.diff_edits("@@ -0,0 +1 @@\n+before\n", ["a"]) == [(1, "insert-before", "before")]
    assert policy.diff_edits("@@ -1,0 +2 @@\n+after\n", ["a"]) == [(1, "insert-after", "after")]


@pytest.mark.parametrize(("function", "diff", "message"), [
    ("other.demo", "", "Unexpected mutation function"),
    ("romarr.version.x_missing", "", "Unverified mutation function"),
    ("romarr.version.x_demo", "@@ -1 +1 @@\n-unknown\n+new\n", "Unverified mutation source occurrence"),
])
def test_mutations_reject_unverified_source(function, diff, message):
    with pytest.raises(ValueError, match=message):
        policy.mutation_edits("def demo():\n    pass\n", function, diff)


@pytest.mark.parametrize(("source", "message"), [
    ("package a;\nclass Example { @Test void bad() {} }", "test declarations"),
    ("class Example {\n @Test public void test() {}\n}", "test identities"),
    ("package a;\nclass Example {\n @Test public void test() {}\n @Test public void test() {}\n}", "test identities"),
    ("package a;\nclass Example {}", "Missing Android instrumentation inventory"),
])
def test_android_inventory_rejects_unsupported_declarations(tmp_path, source, message):
    from checks.quality.junit_evidence import android_case_inventory

    (tmp_path / "Example.java").write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        android_case_inventory(tmp_path)


def test_android_inventory_rejects_duplicate_classes(tmp_path):
    from checks.quality.junit_evidence import android_case_inventory

    source = "package a;\nclass Example {\n @Test public void test() {}\n}"
    for folder in ("first", "second"):
        path = tmp_path / folder / "Example.java"
        path.parent.mkdir()
        path.write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate Android test identity"):
        android_case_inventory(tmp_path)


def test_clone_occurrence_reindent_does_not_hide_added_copy(tmp_path):
    import collections

    old, new = tmp_path / "base", tmp_path / "head"
    old.mkdir()
    new.mkdir()
    text = "one()\ntwo()\n"
    for root, paths, content in ((old, ("a.py", "b.py"), text),
                                 (new, ("a.py", "b.py", "c.py"), "    one()\n    two()\n")):
        for path in paths:
            (root / path).write_text(content, encoding="utf-8")

    def pair(a, b, column):
        def member(path):
            return {"name": path, "start": 1, "end": 2, "startLoc": {"line": 1, "column": column},
                    "endLoc": {"line": 2, "column": column + 5}}
        return {"format": "python", "kind": "exact", "fragment": "one()\ntwo()",
                "firstFile": member(a), "secondFile": member(b)}

    baseline = [pair("a.py", "b.py", 0)]
    candidate = [pair("a.py", "b.py", 4), pair("a.py", "c.py", 4)]
    rows = collections.Counter(policy.clone_key(new, row, {}, old) for row in candidate)
    inherited = policy.inherited_clones(candidate, baseline, new, old, rows)
    assert inherited.total() == 1
    assert (rows - inherited).total() == 1
    assert policy.clone_occurrence(new, candidate[0]["firstFile"], {}, old)[0] == ("a.py", 1, 0, 2, 5)
    with pytest.raises(ValueError, match="duplicate source"):
        policy.clone_occurrence(new, {**candidate[0]["firstFile"], "name": "missing.py"})
    with pytest.raises(ValueError, match="duplicate range"):
        policy.clone_occurrence(new, {**candidate[0]["firstFile"], "end": 3})
    with pytest.raises(ValueError, match="duplicate columns"):
        policy.clone_occurrence(new, {**candidate[0]["firstFile"], "endLoc": {"line": 1, "column": 0}})


def test_ruff_summary_separates_changed_syntax(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scope = {"inputs": {"ruff": ["a.py", "b.py"]}, "changed_paths": ["a.py"]}
    rows = [{"filename": path, "code": "invalid-syntax", "message": "parser",
             "location": {"row": 1, "column": 1}} for path in ("a.py", "b.py")]
    assert "1 syntax diagnostics outside changed-file scope, 1 in changed inputs" in scanner.ruff_summary(scope, rows, 1)


def test_scorecard_uses_only_exact_native_producer_record():
    from datetime import datetime

    reader = workflow_function(".github/workflows/scorecard.yml",
                               "      - name: Fail on incomplete Scorecard checks and reported findings",
                               "scorecard_record", {"datetime": datetime, "json": json})
    producer = {"started_at": "2026-12-31T20:09:20Z", "completed_at": "2026-12-31T20:10:02Z"}
    record = {"date": "2026-12-31T20:09:27Z", "repo": {"name": "github.com/TenchiMisaki/romarr", "commit": "a" * 40},
              "scorecard": {"version": "v5.7.0"}, "checks": [{"name": "License", "score": 10}]}

    def log(data):
        return f"2026-12-31T20:09:47Z {json.dumps(data)}"

    assert reader("timestamp unrelated\ntimestamp {invalid\n" + log(record), "TenchiMisaki/romarr", "a" * 40, producer) == record
    for bad in ("", log(record) + "\n" + log(record)):
        with pytest.raises(SystemExit, match="completion evidence"):
            reader(bad, "TenchiMisaki/romarr", "a" * 40, producer)
    for bad in ({**record, "date": "2026-12-31T20:11:00Z"}, {**record, "repo": {**record["repo"], "commit": "b" * 40}}):
        with pytest.raises(SystemExit, match="identity mismatch"):
            reader(log(bad), "TenchiMisaki/romarr", "a" * 40, producer)


def test_jscpd_compare_exact_base_and_reformatted_pair(tmp_path, monkeypatch):
    old, new = tmp_path / "base", tmp_path / "head"
    old.mkdir()
    new.mkdir()
    def member(root, path, indent):
        (root / path).write_text(indent + "one()\n" + indent + "two()\n", encoding="utf-8")
        column = len(indent)
        return {"name": path, "start": 1, "end": 2, "startLoc": {"line": 1, "column": column},
                "endLoc": {"line": 2, "column": column + 5}}

    for root, name, indent in ((old, "base", ""), (new, "head", "    ")):
        row = {"format": "python", "kind": "exact", "fragment": "one()\ntwo()",
               "firstFile": member(root, "a.py", indent), "secondFile": member(root, "b.py", indent)}
        (root / "scope.json").write_text(json.dumps({"revision": name, "changed_paths": []}), encoding="utf-8")
        (root / "jscpd-report.json").write_text(json.dumps({"duplicates": [row]}), encoding="utf-8")
    monkeypatch.setattr(policy, "revision", lambda root: "head" if root == new else "base")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    assert not policy.compare("jscpd", new, new, old, old)
    result = json.loads((new / "jscpd-comparison.json").read_text())
    assert not result["new"] and len(result["inherited"]) == 1
    assert not policy.compare("jscpd", old, old, old, old)


def test_scorecard_retained_producer_preserves_exact_execution():
    from datetime import datetime

    reader = workflow_function(".github/workflows/scorecard.yml",
                               "      - name: Fail on incomplete Scorecard checks and reported findings",
                               "scorecard_producer", {"datetime": datetime})
    original = {"id": 1, "name": "Scorecard analysis", "run_id": 55, "run_attempt": 1,
                "head_sha": "a" * 40, "status": "completed", "conclusion": "success",
                "created_at": "2026-12-31T20:09:19Z", "started_at": "2026-12-31T20:09:20Z",
                "completed_at": "2026-12-31T20:10:02Z", "runner_id": 100,
                "steps": [{"name": "Scorecard"}]}
    copied = {**original, "id": 2, "run_attempt": 2, "created_at": "2026-12-31T21:17:25Z"}
    assert reader(lambda n: {1: [original], 2: [copied]}[n], "55", "2", "a" * 40) == original
    assert reader(lambda n: {1: [original], 2: []}[n], "55", "2", "a" * 40) == original
    for bad in ({**original, "head_sha": "b" * 40}, {**original, "conclusion": "failure"},
                {**original, "completed_at": "2026-12-31T20:10:03Z"},
                {**original, "run_id": 56}):
        with pytest.raises(SystemExit, match="producer"):
            reader(lambda n, bad=bad: {1: [bad], 2: [copied]}[n], "55", "2", "a" * 40)
    with pytest.raises(SystemExit, match="execution"):
        reader(lambda n: [{**original, "runner_id": None}], "55", "1", "a" * 40)
    with pytest.raises(SystemExit, match="producer"):
        reader(lambda n: [original, original], "55", "1", "a" * 40)
    with pytest.raises(SystemExit, match="producer"):
        reader(lambda n: [], "55", "2", "a" * 40)
