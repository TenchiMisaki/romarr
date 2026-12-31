"""Exercise the fork-only scanner and accessibility policy without calling external tools."""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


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


def test_jscpd_blocks_inherited_clone_groups(scope):
    report = {"statistics": {"total": {"sources": 3}}, "duplicates": []}
    assert "zero clone groups" in scanner.jscpd_summary(scope, report, 0)
    report["duplicates"].append({"firstFile": "a", "secondFile": "b"})
    with pytest.raises(ValueError, match="1 clone groups"):
        scanner.jscpd_summary(scope, report, 0)


@pytest.mark.parametrize(("total", "message"), [(True, "not verified"), (-1, "not verified"), (1, "1 findings")])
def test_skylos_blocks_invalid_counts_and_findings(scope, total, message):
    report = {"analysis_summary": {"total_files": 2}, "analysis_errors": [], "issue_summary": {"total": total}}
    with pytest.raises(ValueError, match=message):
        scanner.skylos_summary(scope, report, 0)


def test_skylos_accepts_only_clean_complete_analysis(scope):
    report = {"analysis_summary": {"total_files": 2}, "analysis_errors": [], "issue_summary": {"total": 0}}
    assert "zero reported findings" in scanner.skylos_summary(scope, report, 0)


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
    if blocked:
        with pytest.raises(ValueError, match="dependency-metadata warnings"):
            scanner.deptry_summary(scope, data, status, tmp_path)
    else:
        assert "zero findings" in scanner.deptry_summary(scope, data, status, tmp_path)


def test_actionlint_blocks_all_known_workflows(scope):
    assert "0 findings" in scanner.actionlint_summary(scope, [], 0)
    with pytest.raises(ValueError, match="reported findings"):
        scanner.actionlint_summary(scope, [{"filepath": "./.github/workflows/b.yml"}], 1)


def test_shellcheck_and_hadolint_require_no_findings(scope):
    assert "2 tracked scripts" in scanner.shellcheck_summary(scope, [], 0)
    assert "zero findings" in scanner.hadolint_summary(scope, [], 0)
    with pytest.raises(ValueError, match="findings or invalid report"):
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
def test_browser_gate_blocks_inherited_and_new_axe_targets(tmp_path, monkeypatch, capsys, mode):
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
    assert comparator.main(tmp_path) is (mode != "clean")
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
    assert "zero findings" in summary.read_text(encoding="utf-8")
