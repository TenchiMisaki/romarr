"""Compare verified scanner reports without allowing aggregate counts to hide regressions."""
import ast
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


def source_line_map(relative, lines, baseline_root, line_maps, *, clone=False):
    """Align source occurrences once per file and comparison mode."""
    key = (relative, clone)
    if key not in line_maps:
        previous = baseline_root / relative
        old = previous.read_text(encoding="utf-8", errors="replace").splitlines() if previous.is_file() else []
        if clone:
            old, lines = [line.strip() for line in old], [line.strip() for line in lines]
        if old == lines:
            line_maps[key] = None
        else:
            blocks = difflib.SequenceMatcher(None, old, lines, autojunk=False).get_matching_blocks()
            line_maps[key] = {b + i + 1: a + i + 1 for a, b, size in blocks for i in range(size)}
    return line_maps[key]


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
            mapping = source_line_map(relative, lines, baseline_root, line_maps)
            occurrence = line if mapping is None else mapping.get(line, ["new", line])
    return json.dumps([relative, anchor, occurrence, *details], sort_keys=True, ensure_ascii=True)


def diff_edits(diff, source_lines, offset=0):
    """Return each unified-diff edit with its verified original source occurrence."""
    edits = []
    cursor = None
    old_left = new_left = 0
    removed, added = [], []
    def flush():
        if removed:
            edits.extend((line, "remove", text) for line, text in removed)
            edits.extend((removed[min(index, len(removed) - 1)][0], "add", text)
                         for index, text in enumerate(added))
        elif added:
            if not source_lines or cursor is None or not 1 <= cursor <= len(source_lines) + 1:
                raise ValueError("Unverified insertion occurrence")
            anchor = min(cursor, len(source_lines))
            side = "insert-before" if cursor <= len(source_lines) else "insert-after"
            edits.extend((anchor, side, text) for text in added)
        removed.clear()
        added.clear()

    for row in diff.splitlines():
        match = re.fullmatch(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*", row)
        if match:
            flush()
            if old_left or new_left:
                raise ValueError("Incomplete unified diff hunk")
            old_left, new_left = (int(match[number]) if match[number] is not None else 1 for number in (2, 4))
            cursor = offset + int(match[1]) + (old_left == 0)
        elif cursor is None or row == r"\ No newline at end of file":
            continue
        elif not row or row[0] not in " +-":
            raise ValueError("Unexpected unified diff row")
        else:
            kind, text = row[0], row[1:]
            if kind in " -":
                if not 1 <= cursor <= len(source_lines) or source_lines[cursor - 1] != text:
                    raise ValueError("Unified diff does not match original source")
                old_left -= 1
            if kind in " +":
                new_left -= 1
            if kind == " ":
                flush()
            elif kind == "-":
                removed.append((cursor, text))
            else:
                added.append(text)
            if kind in " -":
                cursor += 1
            if min(old_left, new_left) < 0:
                raise ValueError("Unified diff hunk exceeds reported range")
    flush()
    if old_left or new_left or not edits:
        raise ValueError("Incomplete or empty unified diff")
    return edits


def mutation_edits(source, function, diff):
    """Map Mutmut's function-relative diff back to the real source file."""
    prefix = "romarr.version.x_"
    if not function.startswith(prefix):
        raise ValueError("Unexpected mutation function")
    name = function.removeprefix(prefix)
    tree = ast.parse(source)
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    if len(nodes) != 1:
        raise ValueError("Unverified mutation function")
    node = nodes[0]
    start = min([node.lineno, *(item.lineno for item in node.decorator_list)])
    lines = source.splitlines()
    # The pinned Mutmut version diffs the original and mutated function text.
    # Leading comments may be retained by its CST printer; verify the offset
    # against original source instead of assuming it from the mutant ordinal.
    previous_end = max([0, *(item.end_lineno for item in tree.body if item.end_lineno < start)])
    possible = []
    for origin in range(previous_end + 1, start + 1):
        try:
            edits = diff_edits(diff, lines, origin - 1)
        except ValueError:
            continue
        if all(start <= line <= node.end_lineno for line, _, _ in edits) and edits not in possible:
            possible.append(edits)
    if len(possible) != 1:
        raise ValueError(f"Unverified mutation source occurrence: {name}")
    return possible[0]


def mutation_identities(rows, root, baseline_root=None):
    """Return separate identity and outcome counters for non-killed mutants."""
    line_maps = {}
    identities = collections.Counter()
    outcomes = collections.defaultdict(collections.Counter)
    for function, outcome, edits in rows:
        key = json.dumps([function, [fingerprint(root, "romarr/version.py", line, kind, text,
                                                    baseline_root=baseline_root, line_maps=line_maps)
                                      for line, kind, text in edits]], sort_keys=True)
        identities[key] += 1
        outcomes[key][outcome] += 1
    return identities, outcomes


def clone_occurrence(root, entry, line_maps=None, baseline_root=None):
    """Validate a native clone interval and optionally map it to the base."""
    relative = (root / entry["name"]).resolve().relative_to(root.resolve()).as_posix()
    source = root / relative
    if not source.is_file():
        raise ValueError(f"Unverified duplicate source: {relative}")
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    start, end = entry["start"], entry["end"]
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
        raise ValueError(f"Unverified duplicate range: {relative}")
    first_column, last_column = entry["startLoc"]["column"], entry["endLoc"]["column"]
    if (type(first_column) is not int or type(last_column) is not int
            or min(first_column, last_column) < 0
            or entry["startLoc"]["line"] != start or entry["endLoc"]["line"] != end):
        raise ValueError(f"Unverified duplicate columns: {relative}")
    contiguous = True
    if baseline_root is not None:
        mapping = source_line_map(relative, lines, baseline_root, line_maps, clone=True)
        mapped = list(range(start, end + 1)) if mapping is None else [
            mapping.get(line) for line in range(start, end + 1)]
        if None in mapped:
            return None, False
        contiguous = mapped == list(range(mapped[0], mapped[-1] + 1))
        old = (baseline_root / relative).read_text(encoding="utf-8", errors="replace").splitlines()
        # Translate scanner columns into the corresponding old indentation.
        def indentation(text):
            return len(text) - len(text.lstrip())
        first_column += indentation(old[mapped[0] - 1]) - indentation(lines[start - 1])
        last_column += indentation(old[mapped[-1] - 1]) - indentation(lines[end - 1])
        start, end = mapped[0], mapped[-1]
    return (relative, start, first_column, end, last_column), contiguous


def clone_key(root, row, line_maps, baseline_root=None):
    """Keep exact native clone evidence for direct baseline comparisons."""
    for member in ("firstFile", "secondFile"):
        clone_occurrence(root, row[member])
    return json.dumps([row["format"], row["kind"], row["fragment"],
                       sorted([fingerprint(root, row[member]["name"], row[member][boundary],
                                            row[member][boundary + "Loc"]["column"],
                                            baseline_root=baseline_root, line_maps=line_maps)
                               for boundary in ("start", "end")]
                              for member in ("firstFile", "secondFile"))], ensure_ascii=True)


def inherited_clones(candidate_rows, base_rows, root, baseline_root, new):
    """Recognize inherited subsets and equivalent pairs, not newly copied ranges."""
    parents = {}
    def representative(node):
        parents.setdefault(node, node)
        while parents[node] != node:
            parents[node] = parents[parents[node]]
            node = parents[node]
        return node

    for row in base_rows:
        group = (row["format"], row["kind"])
        left, right = (group + clone_occurrence(baseline_root, row[member])[0]
                       for member in ("firstFile", "secondFile"))
        parents[representative(right)] = representative(left)
    by_file = collections.defaultdict(list)
    for node in parents:
        by_file[node[:3]].append((representative(node), node[3:]))
    line_maps = {}
    inherited = collections.Counter()
    for row in candidate_rows:
        key = clone_key(root, row, line_maps, baseline_root)
        if inherited[key] >= new[key]:
            continue
        pair = [clone_occurrence(root, row[member], line_maps, baseline_root)
                for member in ("firstFile", "secondFile")]
        if any(interval is None for interval, _ in pair):
            continue
        # Entirely unchanged contiguous code already existed at both locations.
        # A changed scanner representative for that code cannot be a new copy.
        if all(contiguous for _, contiguous in pair):
            inherited[key] += 1
            continue
        group = (row["format"], row["kind"])
        def covering(interval, clone_group):
            path, start, start_col, end, end_col = interval
            return {component for component, bounds in by_file[(*clone_group, path)]
                    if bounds[:2] <= (start, start_col) and (end, end_col) <= bounds[2:]}
        if covering(pair[0][0], group) & covering(pair[1][0], group):
            inherited[key] += 1
    return inherited


def actionlint_identity(root, row, key):
    """Anchor embedded ShellCheck diagnostics to their actual YAML source line."""
    path, line, kind, message = (row[name] for name in ("filepath", "line", "kind", "message"))
    fallback = key(path, line, kind, message)
    if kind != "shellcheck":
        return fallback
    match = re.fullmatch(
        r"shellcheck reported issue in this script: (SC[0-9]+):([a-z]+):([0-9]+):([0-9]+): (.*)",
        message,
    )
    if match is None:
        return fallback
    rule, severity, relative_line, column, detail = match.groups()
    relative_line, column = int(relative_line), int(column)
    relative = (root / path).resolve().relative_to(root.resolve())
    lines = (root / relative).read_text(encoding="utf-8", errors="replace").splitlines()
    if not 1 <= line <= len(lines):
        return fallback
    header = re.fullmatch(r"( +)run: *\|[+-]? *(?:#.*)?", lines[line - 1])
    target = line + relative_line
    if header is None or min(relative_line, column) < 1 or target > len(lines):
        return fallback
    # The simple literal scalar preserves script line offsets. Do not guess
    # coordinates for folded, inline, explicitly indented, or multiline
    # expression cases; those retain the original strict fingerprint.
    block = lines[line:target]
    if any(text.strip() and (len(text) - len(text.lstrip(" ")) <= len(header[1])
                             or "${{" in re.sub(r"\$\{\{.*?\}\}", "", text))
           for text in block) or not block[-1].strip():
        return fallback
    return key(path, target, kind, rule, severity, column, detail, key(path, line, kind))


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
        return [clone_key(root, row, line_maps, baseline_root) for row in data["duplicates"]]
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
        rows = read_json(out / "actionlint.json")
        # The status-aware validator accepts JSON null only on a clean run.
        if rows is None:
            return []
        if not isinstance(rows, list):
            raise ValueError("Invalid Actionlint report")
        return [actionlint_identity(root, r, key) for r in rows]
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
    if tool == "jscpd" and baseline_out is not None:
        equivalents = inherited_clones(read_json(out / "jscpd-report.json")["duplicates"],
                                       read_json(baseline_out / "jscpd-report.json")["duplicates"],
                                       root, baseline_root, new)
        inherited.update(equivalents)
        new.subtract(equivalents)
        new = +new
    resolved_label = "base-only groups" if tool == "jscpd" else "resolved"
    summary = (f"{tool}: {current.total()} candidate; {inherited.total()} inherited; "
               f"{new.total()} new; {resolved.total()} {resolved_label}. "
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
