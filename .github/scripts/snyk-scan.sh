#!/usr/bin/env bash
set -euo pipefail

scan_name=$1
sarif_file=$2
shift 2

scan_log=$(mktemp)
trap 'rm -f -- "$scan_log"' EXIT

# A report from an earlier invocation or the checkout is not scan evidence.
rm -f -- "$sarif_file"
status=0
"${SNYK_CLI:-snyk}" "$@" --sarif-file-output="$sarif_file" >"$scan_log" 2>&1 || status=$?
cat "$scan_log"

case "$status" in
0 | 1)
	result=$(python3 - "$sarif_file" "$status" "$1" <<'PY'
import json, os, re, subprocess, sys
from pathlib import Path
from urllib.parse import unquote, urlparse

# Snyk's one candidate scan is retained; do not spend a second quota on the
# base. Resolve SARIF locations against the verified PR merge diff, including
# related locations and code-flow steps. An ambiguous required scope fails
# rather than silently treating a finding as inherited.
root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip())
def git(*args):
    return subprocess.check_output(["git", "-C", str(root), *args])
event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
base = event["pull_request"]["base"]["sha"]
head = event["pull_request"]["head"]["sha"]
if (not re.fullmatch(r"[0-9a-f]{40}", base) or not re.fullmatch(r"[0-9a-f]{40}", head)
        or git("rev-parse", "HEAD").decode().strip() != os.environ["GITHUB_SHA"]
        or git("show", "-s", "--format=%P", "HEAD").decode().split() != [base, head]):
    raise SystemExit("Snyk PR source scope not verified")
upstream = os.environ["SNYK_UPSTREAM_BASE"]
if not re.fullmatch(r"[0-9a-f]{40}", upstream):
    raise SystemExit("Snyk maintainer baseline not verified")
git("merge-base", "--is-ancestor", upstream, base)

def changed_paths(revision):
    return set(os.fsdecode(git("diff", "--name-only", "-z", "--no-renames", revision, "HEAD", "--")).split("\0")) - {""}

def fork_tooling(path):
    return path.startswith((".github/", "checks/", "locks/fork-scanners/")) or path in {
        ".coderabbit.yaml", ".sonarcloud.properties", "docs/CI-EVIDENCE.md",
        "locks/additional-checks.in", "locks/additional-checks.txt", "scripts/coderabbit_retry.py",
    }

# Require a contribution change from both the fork's PR base and the common
# official maintainer revision, excluding independently scanned fork tooling.
changed = {path for path in changed_paths(base) & changed_paths(upstream) if not fork_tooling(path)}
tracked = set(os.fsdecode(git("ls-files", "-z")).split("\0")) - {""}
# For resolved dependencies a changed lock or selected project can introduce
# a vulnerability whose manifest attribution has not changed. Without a base
# Snyk scan, that severe finding cannot be certified inherited.
dependency_changed = sys.argv[3] == "test" and (
    bool(os.environ.get("SNYK_PROJECT")) or bool(changed & {"requirements.txt", "locks/ci.txt"}))
ranges = {}

def locations(row):
    yield from row.get("locations", [])
    yield from row.get("relatedLocations", [])
    for flow in row.get("codeFlows", []):
        for thread in flow.get("threadFlows", []):
            for step in thread.get("locations", []):
                yield step["location"]

def location_scope(location):
    physical = location.get("physicalLocation", {})
    uri = physical.get("artifactLocation", {}).get("uri")
    if not isinstance(uri, str):
        return None
    parsed = urlparse(uri)
    if parsed.scheme not in ("", "file") or parsed.netloc or parsed.query or parsed.fragment:
        return None
    path = Path(unquote(parsed.path))
    candidate_paths = [path] if path.is_absolute() else [Path.cwd() / path, root / path]
    candidates = set()
    for candidate in candidate_paths:
        try:
            relative = candidate.resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        if relative in tracked:
            candidates.add(relative)
    if len(candidates) != 1:
        return None
    relative = candidates.pop()
    if relative not in changed:
        return False
    region = physical.get("region", {})
    start = region.get("startLine")
    end = region.get("endLine", start)
    if not isinstance(start, int) or not isinstance(end, int) or not 1 <= start <= end:
        return None
    def changed_ranges(revision):
        identity = (revision, relative)
        if identity not in ranges:
            diff = git("diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-textconv",
                       "--no-renames", revision, "HEAD", "--", relative).decode("utf-8", errors="replace")
            ranges[identity] = [(int(first), int(count or 1)) for first, count in
                                re.findall(r"^@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,([0-9]+))? @@", diff, re.M)]
        return ranges[identity]

    pr_ranges, upstream_ranges = changed_ranges(base), changed_ranges(upstream)
    if not pr_ranges or not upstream_ranges:
        return None
    if any(max(start, first, official_first) <= min(end, first + count - 1, official_first + official_count - 1)
           for first, count in pr_ranges for official_first, official_count in upstream_ranges):
        return True
    # A deletion has no destination lines. Findings on either side of the
    # removed lines may be introduced by the PR even if their text is unchanged.
    if any(count == 0 and start <= first + 1 and end >= first for first, count in pr_ranges):
        return None
    return False

report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
runs = report["runs"]
if report.get("version") != "2.1.0" or not isinstance(runs, list) or not runs:
    raise SystemExit("Snyk SARIF coverage not verified")
count = 0
blocking = 0
scoped = 0
uncertain = 0
for run in runs:
    rows = run.get("results", [])
    if not isinstance(rows, list) or not run["tool"]["driver"]["name"]:
        raise SystemExit("Invalid Snyk SARIF run")
    if any(i.get("executionSuccessful") is False for i in run.get("invocations", [])):
        raise SystemExit("Snyk invocation did not complete successfully")
    count += len(rows)
    rules = {r["id"]: r for r in run["tool"]["driver"].get("rules", [])}
    for row in rows:
        rule = rules.get(row.get("ruleId"), {})
        properties = rule.get("properties", {})
        security = properties.get("security-severity")
        level = row.get("level", rule.get("defaultConfiguration", {}).get("level"))
        # Native error/unclassified results cannot be downgraded by a score.
        severe = level not in ("note", "warning")
        if security is not None:
            score = float(security)
            if not 0 <= score <= 10:
                raise SystemExit("Invalid Snyk security severity")
            severe = severe or score >= 7
        # A verified empty contribution scope cannot introduce an application
        # finding, even when the scanner returns an unresolved location.
        if not changed:
            continue
        # Keep every finding in SARIF and gate severe contribution findings
        # or severe findings whose contribution scope cannot be verified.
        statuses = [location_scope(location) for location in locations(row)]
        if True in statuses:
            scoped += 1
            blocking += int(severe)
        elif severe and (dependency_changed or not statuses or None in statuses):
            uncertain += 1

if bool(count) != (int(sys.argv[2]) == 1):
    raise SystemExit("Snyk SARIF findings do not match exit status")
print(f"Snyk SARIF: {count} results; {scoped} PR-line findings; {blocking} high/critical or unclassified on PR lines; {uncertain} severe findings with unverified scope", file=sys.stderr)
print("blocking" if blocking or uncertain else "findings" if count else "clean")
PY
	)
	;;
*)
	if ! grep -Eq '(^|[^[:alnum:]_-])SNYK-0006([^[:alnum:]_-]|$)' "$scan_log"; then
		echo "::error::$scan_name failed to run (exit $status)."
		exit "$status"
	fi
	# A quota response may not erase findings or partial report evidence.
	# A returned report alongside a quota error is ambiguous and must be reviewed.
	if [[ -s "$sarif_file" ]]; then
		echo "::error::$scan_name returned a report alongside its quota error; analysis is not verified."
		exit 1
	fi
	rm -f -- "$sarif_file"
	result=quota
	echo "::notice::$scan_name skipped because the Snyk test quota is exhausted."
	;;
esac

printf '### %s\n\n%s\n\n' "$scan_name" "$result" >>"$GITHUB_STEP_SUMMARY"
printf 'scan_status=%s\n' "$result" >>"$GITHUB_OUTPUT"
