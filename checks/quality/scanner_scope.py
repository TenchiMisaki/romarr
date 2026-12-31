#!/usr/bin/env python3
"""Inventory committed scanner inputs and validate existing scanner evidence in CI."""
import argparse
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath

DUP_SUFFIXES = {
    ".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".java", ".kt", ".kts",
    ".cs", ".css", ".swift", ".sh", ".bash", ".ps1", ".psm1", ".yml", ".yaml",
    ".json", ".html", ".htm", ".xml", ".ini", ".properties", ".toml", ".rb",
    ".c", ".h", ".cpp", ".hpp", ".rs",
}
DUP_ROOTS = {"romarr", "desktop", "tests", "checks", "scripts"}
SHELL = re.compile(rb"^#![^\r\n]*\b(?:bash|sh|dash|ksh|mksh|ash|bats)\b")
ZSH_SHEBANG = re.compile(rb"^#![^\r\n]*\bzsh\b")
SHA = re.compile(r"[0-9a-f]{40}")


def git(*args):
    """Use the exact checked-out Git tree, not tooling's ignored file discovery."""
    return subprocess.check_output(["/usr/bin/git", *args], timeout=60)


def tracked_paths():
    """Reject unsupported tree entries, missing files and unsafe paths."""
    paths = []
    for entry in git("ls-tree", "-rz", "HEAD").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        path = name.decode("utf-8")
        parts = PurePosixPath(path).parts
        if (kind != "blob" or mode not in {"100644", "100755"} or not SHA.fullmatch(oid)
                or path.startswith("/") or any(part in {"", ".", "..", ".git"} for part in parts)
                or not Path(path).is_file() or Path(path).is_symlink()):
            raise ValueError("Unsupported tracked scanner input")
        paths.append(path)
    if not paths:
        raise ValueError("Empty checked-out tree")
    return sorted(paths)


def is_shell(path):
    """Include filename-based shell scripts and extensionless shebang scripts."""
    if PurePosixPath(path).suffix.lower() in {".sh", ".bash", ".bats", ".ksh", ".dash"}:
        return True
    with open(path, "rb") as source:
        return bool(SHELL.match(source.read(300).split(b"\n", 1)[0]))


def is_shfmt(path):
    """Include shfmt's mksh/zsh extension and shebang discovery separately."""
    if PurePosixPath(path).suffix.lower() in {".mksh", ".zsh"}:
        return True
    with open(path, "rb") as source:
        return bool(ZSH_SHEBANG.match(source.read(300).split(b"\n", 1)[0]))


def is_docker(path):
    """Include conventional Dockerfile names in any tracked directory."""
    name = PurePosixPath(path).name.lower()
    return name == "dockerfile" or name.startswith("dockerfile.") or name.endswith(".dockerfile")


def python_target():
    """Derive the minimum supported Python version from committed compatibility metadata."""
    values = re.findall(r"(?m)^\s*sonar\.python\.version\s*=\s*([^\r\n]+)",
                        Path("sonar-project.properties").read_text(encoding="utf-8"))
    if len(values) != 1:
        raise ValueError("Missing or ambiguous Python compatibility")
    parts = [v.strip().split(".") for v in values[0].split(",")]
    if any(len(p) != 2 or not all(x.isdigit() for x in p) for p in parts):
        raise ValueError("Invalid Python compatibility")
    major, minor = min(tuple(map(int, p)) for p in parts)
    if major != 3:
        raise ValueError("Unsupported Python target")
    return f"py{major}{minor}"


def nul_list(path, values):
    """Write shell-safe NUL-delimited paths, without generating shell commands."""
    path.write_bytes(b"".join(os.fsencode(v) + b"\0" for v in values))


def inventory(out, base):
    """Collect broad tracked inputs and the changed-file subset for existing gates."""
    if subprocess.run(["/usr/bin/git", "diff", "--quiet", "HEAD", "--"], check=False).returncode:
        raise ValueError("Tracked checkout differs from HEAD")
    out.mkdir(parents=True, exist_ok=True)
    paths = tracked_paths()
    shell = [p for p in paths if is_shell(p)]
    shfmt = sorted(set(shell) | {p for p in paths if is_shfmt(p)})
    docker = [p for p in paths if is_docker(p)]
    workflows = [p for p in paths if PurePosixPath(p).parent == PurePosixPath(".github/workflows")
                 and PurePosixPath(p).suffix.lower() in {".yaml", ".yml"}]
    python = [p for p in paths if PurePosixPath(p).suffix.lower() == ".py"]
    ruff = [p for p in paths if PurePosixPath(p).suffix.lower() in {".py", ".pyi", ".ipynb"}]
    java = [p for p in paths if PurePosixPath(p).suffix.lower() == ".java"]
    requirements = [p for p in paths if "/" not in p and re.fullmatch(r"requirements(?:[-_.][\w.-]+)?\.txt", p)]
    dup = [p for p in paths if PurePosixPath(p).parts[0] in DUP_ROOTS
           or PurePosixPath(p).suffix.lower() in DUP_SUFFIXES or p in shfmt or p in docker]
    groups = {"python": python, "ruff": ruff, "java": java, "shell": shell, "shfmt": shfmt, "docker": docker,
              "workflows": workflows, "requirements": requirements, "jscpd": dup}
    if any(not values for values in groups.values()):
        raise ValueError("Expected scanner input group is empty")
    changed = set()
    if base:
        base_sha = git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").decode().strip()
        if not SHA.fullmatch(base_sha):
            raise ValueError("Invalid PR base")
        changed = {p.decode("utf-8") for p in git("diff", "--no-renames", "--name-only",
                   "--diff-filter=ACMT", "-z", base_sha, "HEAD", "--").split(b"\0") if p}
    groups["changed-workflows"] = [p for p in workflows if p in changed]
    groups["changed-shell"] = [p for p in shell if p in changed]
    groups["changed-docker"] = [p for p in docker if p in changed]
    if changed.intersection({".github/workflows/shell-and-docker-lint.yml", "checks/quality/scanner_scope.py"}):
        # Retain the previous workflow-change probes; include every Dockerfile.
        groups["changed-shell"] = sorted(set(groups["changed-shell"]) | {"docker/entrypoint.sh", "proxmox/ct/update.sh"})
        if not set(groups["changed-shell"]) <= set(shell):
            raise ValueError("Required shell workflow probes missing")
        groups["changed-docker"] = docker
    for name, values in groups.items():
        nul_list(out / f"{name}.nul", ["./" + p if p.startswith("-") else p for p in values])
    for name in ("java", "requirements"):
        values = groups[name]
        if any("," in p or p.startswith("-") for p in values):
            raise ValueError("A scanner's comma-delimited argument is unsafe")
        (out / f"{name}.csv").write_text(",".join(values), encoding="utf-8")
    (out / "python-target").write_text(python_target(), encoding="utf-8")
    manifest = {"revision": git("rev-parse", "HEAD").decode().strip(), "inputs": groups,
                "python_target": python_target(), "changed_paths": sorted(changed),
                "deptry_source_count": sum(p.startswith("romarr/") for p in python),
                "counts": {name: len(values) for name, values in groups.items()}}
    (out / "scope.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    # Deliberately no assertion that tools parse every candidate merely because it is listed.
    print("Tracked scanner candidates:", manifest["counts"])


def include_ruff_discovery(out):
    """Preserve Ruff's previous native discovery and explicit tracked Python inputs."""
    manifest_path = out / "scope.json"
    scope = json.loads(manifest_path.read_text(encoding="utf-8"))
    tracked = set(tracked_paths())
    discovered = {Path(p).resolve().relative_to(Path.cwd()).as_posix()
                  for p in (out / "ruff-discovered.txt").read_text(encoding="utf-8").splitlines() if p}
    scope["inputs"]["ruff"] = sorted(set(scope["inputs"]["ruff"]) | (discovered & tracked))
    scope["counts"]["ruff"] = len(scope["inputs"]["ruff"])
    nul_list(out / "ruff.nul", ["./" + p if p.startswith("-") else p for p in scope["inputs"]["ruff"]])
    manifest_path.write_text(json.dumps(scope, indent=2) + "\n", encoding="utf-8")
    print(f"Ruff: {scope['counts']['ruff']} tracked inputs including prior native discovery.")


def annotation_text(value, property_value=False):
    """Escape workflow annotation fields so diagnostics cannot inject commands."""
    text = str(value).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if property_value else text


def ruff_summary(scope, data, status):
    """Report parse limitations separately, failing syntax errors in changed inputs."""
    if not isinstance(data, list) or status not in (0, 1) or bool(data) != (status == 1):
        raise ValueError("Ruff analysis not verified")
    known = set(scope["inputs"]["ruff"])
    changed = set(scope["changed_paths"])
    parse_count = changed_parse = 0
    for row in data:
        path = Path(row["filename"]).resolve().relative_to(Path.cwd()).as_posix()
        if path not in known:
            raise ValueError("Ruff reported an unexpected input path")
        code = row["code"]
        if code == "E902":
            raise ValueError(f"Ruff could not read input: {path}")
        syntax = code in {"invalid-syntax", "E999"}
        parse_count += int(syntax)
        blocking = syntax and path in changed
        changed_parse += int(blocking)
        level = "error" if blocking else "warning"
        location = row["location"]
        message = annotation_text(f"{code}: {row['message']}")
        print(f"::{level} file={annotation_text(path, True)},line={location['row']},col={location['column']}::{message}")
    if changed_parse:
        print("Ruff analysis NOT VERIFIED: syntax errors in changed source.")
        raise ValueError("Ruff syntax errors in changed inputs")
    note = (f"; {parse_count} syntax diagnostics outside changed-file scope; parser coverage NOT VERIFIED"
            if parse_count else "")
    return f"Ruff: {len(known)} tracked inputs, {len(data)} diagnostics{note}."


def jscpd_summary(scope, data, status):
    """Report aggregate duplication coverage without asserting per-file detection."""
    total = data["statistics"]["total"]
    if status != 0 or total["sources"] <= 0:
        raise ValueError("jscpd analysis not verified")
    count = len(data["duplicates"])
    if count:
        raise ValueError(f"jscpd: {count} clone groups; findings block this check")
    return (f"jscpd: {scope['counts']['jscpd']} candidates, {total['sources']} reported sources, "
            "zero clone groups. Aggregate coverage only.")


def skylos_summary(scope, data, status):
    """Require actual analyzed Python count and no analysis errors."""
    count = data["analysis_summary"]["total_files"]
    if status not in (0, 1) or data["analysis_errors"] or count != scope["counts"]["python"]:
        raise ValueError("Skylos analysis incomplete")
    findings = data["issue_summary"]["total"]
    if type(findings) is not int or findings < 0:
        raise ValueError("Skylos finding count not verified")
    if findings:
        raise ValueError(f"Skylos: {findings} findings across {count} analyzed files")
    return f"Skylos: {count} analyzed Python files, zero reported findings."


def pmd_summary(scope, data, status):
    """Distinguish Java rule findings from processing or configuration failures."""
    if status not in (0, 4) or data["processingErrors"] or data["configurationErrors"]:
        raise ValueError("PMD analysis not verified")
    count = sum(len(f["violations"]) for f in data["files"])
    if bool(count) != (status == 4):
        raise ValueError("PMD exit and report disagree")
    return (f"PMD: {scope['counts']['java']} Java inputs, {count} violations; "
            "no processing/configuration errors.")


def deptry_summary(scope, data, status, out):
    """Record combined dependency scope, findings and metadata warnings."""
    if not isinstance(data, list) or status not in (0, 1) or bool(data) != (status == 1):
        raise ValueError("deptry analysis not verified")
    warnings = sum("Assuming the corresponding module name" in line for line in
                   (out / "deptry.stderr").read_text(encoding="utf-8", errors="replace").splitlines())
    if data or warnings:
        raise ValueError(f"deptry: {len(data)} findings, {warnings} dependency-metadata warnings")
    return (f"deptry: {scope['deptry_source_count']} application Python inputs, "
            f"{scope['counts']['requirements']} declarations, zero findings; "
            "combined scope, not per-profile proof.")


def actionlint_summary(scope, data, status):
    """Require clean workflow analysis, including inherited diagnostics."""
    if data is None and status == 0:
        data = []
    if not isinstance(data, list) or status not in (0, 1) or bool(data) != (status == 1):
        raise ValueError("Actionlint analysis not verified")
    known = set(scope["inputs"]["workflows"])
    paths = [row["filepath"].removeprefix("./") for row in data]
    if not set(paths) <= known:
        raise ValueError("Actionlint reported unexpected paths")
    for row in data:
        print(json.dumps(row, ensure_ascii=True))
    blocking = len(paths)
    msg = f"Actionlint: {len(known)} workflows, {blocking} findings."
    if blocking:
        print(msg)
        raise ValueError("Actionlint reported findings")
    return msg


def shellcheck_summary(scope, data, status):
    """Preserve the existing warning/error gate and require a valid report."""
    if not isinstance(data, list) or status != 0 or data:
        raise ValueError("ShellCheck warning-threshold gate failed or report invalid")
    return f"ShellCheck: {scope['counts']['shell']} tracked scripts, no reported findings."


def hadolint_summary(scope, data, status):
    """Preserve the existing error threshold and report all diagnostics."""
    if not isinstance(data, list) or status != 0 or data:
        raise ValueError("Hadolint: findings or invalid report")
    return f"Hadolint: {scope['counts']['docker']} tracked Dockerfiles, zero findings."


def summarize(out, tool, status):
    """Validate the existing scanner's structured evidence and write its summary."""
    scope = json.loads((out / "scope.json").read_text(encoding="utf-8"))
    reports = {"ruff": "ruff.json", "jscpd": "jscpd-report.json", "pmd": "pmd.json", "skylos": "skylos.json",
               "deptry": "deptry.json", "actionlint": "actionlint.json", "hadolint": "hadolint.json",
               "shellcheck": "shellcheck.json"}
    data = json.loads((out / reports[tool]).read_text(encoding="utf-8"))
    callbacks = {"ruff": ruff_summary, "jscpd": jscpd_summary, "skylos": skylos_summary, "pmd": pmd_summary,
                 "actionlint": actionlint_summary, "shellcheck": shellcheck_summary,
                 "hadolint": hadolint_summary}
    msg = deptry_summary(scope, data, status, out) if tool == "deptry" else callbacks[tool](scope, data, status)
    print(msg)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print(msg, file=summary)


def check_code_findings(out):
    """Fail for every reported diagnostic after all four scanners finish."""
    scope = json.loads((out / "scope.json").read_text(encoding="utf-8"))
    if scope["revision"] != git("rev-parse", "HEAD").decode().strip():
        raise ValueError("Scanner evidence does not match the checkout")
    ruff = json.loads((out / "ruff.json").read_text(encoding="utf-8"))
    pmd = json.loads((out / "pmd.json").read_text(encoding="utf-8"))
    pyright = json.loads(Path("pyright.json").read_text(encoding="utf-8"))
    eslint = json.loads(Path("eslint.json").read_text(encoding="utf-8"))
    counts = {
        "Ruff": len(ruff),
        "PMD": sum(len(row["violations"]) for row in pmd["files"]),
        "Pyright": len(pyright["generalDiagnostics"]),
        "ESLint": sum(len(row["messages"]) for row in eslint),
    }
    summary = pyright["summary"]
    if counts["Pyright"] != sum(summary[key] for key in ("errorCount", "warningCount", "informationCount")):
        raise ValueError("Pyright diagnostic count does not match summary")
    if any(len(row["messages"]) != row["errorCount"] + row["warningCount"] for row in eslint):
        raise ValueError("ESLint diagnostic count does not match summary")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print("Blocking findings (full scanned scope, including inherited):", file=summary)
        for tool, count in counts.items():
            print(f"- {tool}: {count}", file=summary)
    if any(counts.values()):
        raise SystemExit("Code findings block this check; see scanner reports.")


def main():
    """Dispatch inventory and report validation without running any scanner."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--check-code-findings", action="store_true")
    parser.add_argument("--include-ruff-discovery", action="store_true")
    parser.add_argument("--tool", choices=("ruff", "jscpd", "skylos", "pmd", "deptry", "actionlint", "hadolint", "shellcheck"))
    parser.add_argument("--status", type=int)
    args = parser.parse_args()
    if args.check_code_findings:
        check_code_findings(args.output)
    elif args.tool:
        if args.status is None or args.base:
            parser.error("Report validation requires --status, not --base")
        summarize(args.output, args.tool, args.status)
    elif args.include_ruff_discovery:
        include_ruff_discovery(args.output)
    else:
        inventory(args.output, args.base)


if __name__ == "__main__":
    main()
