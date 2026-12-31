"""Compare verified scanner reports without allowing aggregate counts to hide regressions."""
import collections
import difflib
import json
import os
import re
import sys
from pathlib import Path

from checks.quality.scanner_scope import git as scanner_git


def read_json(path):
    """Read a required scanner report."""
    return json.loads(path.read_text(encoding="utf-8"))


def fingerprint(root, path, line, *details, baseline_root=None, line_maps=None):
    """Anchor findings to the exact source content, not unstable runner paths/line offsets."""
    relative = (root / path).resolve().relative_to(root.resolve()).as_posix()
    source = root / relative
    if not source.is_file():
        raise ValueError(f"Unexpected finding source: {relative}")
    anchor = ""
    occurrence = line
    if line:
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        if 0 < line <= len(lines):
            anchor = lines[line - 1].strip()
        else:
            raise ValueError(f"Invalid finding line: {relative}:{line}")
        if baseline_root is not None:
            if relative not in line_maps:
                previous = baseline_root / relative
                old = previous.read_text(encoding="utf-8", errors="replace").splitlines() if previous.is_file() else []
                if old == lines:
                    line_maps[relative] = None
                else:
                    blocks = difflib.SequenceMatcher(None, old, lines, autojunk=False).get_matching_blocks()
                    line_maps[relative] = {b + i + 1: a + i + 1 for a, b, size in blocks for i in range(size)}
            mapping = line_maps[relative]
            occurrence = line if mapping is None else mapping.get(line, ["new", line])
    return json.dumps([relative, anchor, occurrence, *details], sort_keys=True, ensure_ascii=True)


def report_rows(tool, out, root, baseline_root=None):
    """Extract individual rule, source and message identities from native reports."""
    line_maps = {}
    def key(path, line, *details):
        return fingerprint(root, path, line, *details, baseline_root=baseline_root, line_maps=line_maps)

    if tool == "ruff":
        data = read_json(out / "ruff.json")
        return [key(r["filename"], None if r.get("cell") else r["location"]["row"],
                    r["code"], re.sub(r"\bfrom line \d+\b", "from line", r["message"])
                    if r["code"] == "F811" else r["message"], r.get("cell")) for r in data]
    if tool == "pyright":
        data = read_json(out / "pyright.json")
        rows = data["generalDiagnostics"]
        if len(rows) != sum(data["summary"][k] for k in ("errorCount", "warningCount", "informationCount")):
            raise ValueError("Pyright diagnostic count does not match summary")
        return [key(r["file"], r["range"]["start"]["line"] + 1, r.get("rule"),
                    r["severity"], r["message"]) for r in rows]
    if tool == "eslint":
        data = read_json(out / "eslint.json")
        if any(len(r["messages"]) != r["errorCount"] + r["warningCount"] for r in data):
            raise ValueError("ESLint diagnostic count does not match summary")
        return [key(r["filePath"], m["line"], m["ruleId"], m["severity"], m["message"])
                for r in data for m in r["messages"]]
    if tool == "pmd":
        data = read_json(out / "pmd.json")
        return [key(r["filename"], v["beginline"], v["rule"], v["priority"], v["description"])
                for r in data["files"] for v in r["violations"]]
    if tool == "jscpd":
        data = read_json(out / "jscpd-report.json")
        return [json.dumps([r["format"], r["kind"], r["fragment"],
                            sorted(key(r[k]["name"], r[k]["start"])
                                   for k in ("firstFile", "secondFile"))], ensure_ascii=True)
                for r in data["duplicates"]]
    if tool == "skylos":
        data = read_json(out / "skylos.json")
        rows = [key(r["file"], r.get("line"), kind, r.get("full_name", r.get("name")))
                for kind, values in data.items() if kind.startswith("unused_") for r in values]
        rows.extend(key(r["file"], r["line"], r["rule_id"], r["message"])
                    for r in data["circular_dependencies"])
        if len(rows) != data["issue_summary"]["total"]:
            raise ValueError("Skylos issue inventory not fully accounted for")
        return rows
    if tool == "deptry":
        data = read_json(out / "deptry.json")
        rows = [key(r["location"]["file"], r["location"]["line"], r["error"], r["module"]) for r in data]
        rows.extend(json.dumps(["metadata warning", line.strip()]) for line in
                    (out / "deptry.stderr").read_text(encoding="utf-8").splitlines()
                    if "Assuming the corresponding module name" in line)
        return rows
    if tool == "vulture":
        rows = []
        for line in (out / "vulture.txt").read_text(encoding="utf-8").splitlines():
            path, separator, remainder = line.partition(":")
            number, delimiter, message = remainder.partition(": ")
            if not (separator and delimiter and number.isdecimal() and path and message):
                raise ValueError("Unrecognized Vulture result")
            rows.append(key(path, int(number), message))
        return rows
    if tool == "shfmt":
        # Each formatting edit has an individual identity; a pre-existing
        # misformatted file does not grandfather additional formatting changes.
        return [key(*json.loads(line)) for line in (out / "shfmt-fingerprints.txt").read_text(encoding="utf-8").splitlines()]
    if tool == "actionlint":
        return [key(r["filepath"], r["line"], r["kind"], r["message"])
                for r in read_json(out / "actionlint.json")]
    if tool in {"shellcheck", "hadolint"}:
        return [key(r["file"], r["line"], r["code"], r["level"], r["message"])
                for r in read_json(out / f"{tool}.json")]
    raise ValueError(f"Unknown scanner: {tool}")


def revision(root):
    """Read the actual worktree revision."""
    return scanner_git("-C", str(root), "rev-parse", "HEAD").decode().strip()


def compare(tool, out, root, baseline_out=None, baseline_root=None):
    """Require exact evidence and block new identities, not merely count increases."""
    scope = read_json(out / "scope.json")
    if scope["revision"] != revision(root):
        raise ValueError("Candidate evidence revision mismatch")
    current = collections.Counter(report_rows(tool, out, root, baseline_root))
    syntax_paths = {(root / r["filename"]).resolve().relative_to(root.resolve()).as_posix()
                    for r in read_json(out / "ruff.json") if r["code"] in {"invalid-syntax", "E999"}} if tool == "ruff" else set()
    parse_incomplete = bool(syntax_paths if baseline_out is None else syntax_paths & set(scope["changed_paths"]))
    previous = collections.Counter()
    if baseline_out is not None:
        if read_json(baseline_out / "scope.json")["revision"] != revision(baseline_root):
            raise ValueError("Baseline evidence revision mismatch")
        previous.update(report_rows(tool, baseline_out, baseline_root))
    new = current - previous
    inherited = current & previous
    resolved = previous - current
    summary = (f"{tool}: {current.total()} candidate; {inherited.total()} inherited; "
               f"{new.total()} new; {resolved.total()} resolved. "
               f"{'Exact base comparison.' if baseline_out else 'Full audit (no baseline exemption).'}")
    result = {"tool": tool, "candidate_revision": revision(root),
              "baseline_revision": revision(baseline_root) if baseline_root else None,
              "summary": summary, "new": sorted(new.items()), "inherited": sorted(inherited.items()),
              "resolved": sorted(resolved.items())}
    (out / f"{tool}-comparison.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as report:
        print(summary, file=report)
    if syntax_paths:
        print("Ruff parser coverage NOT VERIFIED for changed inputs." if parse_incomplete else
              "Ruff parser coverage NOT VERIFIED for inherited, unchanged inputs; separate audit required.")
    return bool(new) or parse_incomplete


def report_directory(temp, name):
    """Require a real, direct child of the runner's private temporary directory."""
    path = temp / name
    if path.parent != temp or path.is_symlink() or path.resolve() != path or not path.is_dir():
        raise ValueError("Scanner report directory not verified")
    return path


def main():
    """Evaluate candidate and baseline reports in their own worktrees."""
    tool = sys.argv[1]
    root = Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True)
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    pr = os.environ["GITHUB_EVENT_NAME"] == "pull_request"
    return compare(tool, report_directory(temp, "quality-scope"), root,
                   report_directory(temp, "quality-baseline") if pr else None,
                   report_directory(temp, "quality-base") if pr else None)


if __name__ == "__main__":
    raise SystemExit(main())
