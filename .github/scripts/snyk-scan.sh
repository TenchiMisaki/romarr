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
  0|1)
    result=$(python3 - "$sarif_file" "$status" <<'PY'
import json, sys
from pathlib import Path
report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
runs = report["runs"]
if report.get("version") != "2.1.0" or not isinstance(runs, list) or not runs:
    raise SystemExit("Snyk SARIF coverage not verified")
count = 0
blocking = 0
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
        if security is not None:
            score = float(security)
            if not 0 < score <= 10:
                raise SystemExit("Invalid Snyk security severity")
            blocking += int(score >= 7)
        else:
            level = row.get("level", rule.get("defaultConfiguration", {}).get("level"))
            # Unknown severity must not silently be accepted.
            blocking += int(level not in ("note", "warning"))

if bool(count) != (int(sys.argv[2]) == 1):
    raise SystemExit("Snyk SARIF findings do not match exit status")
print(f"Snyk SARIF: {count} results; {blocking} high/critical or unclassified", file=sys.stderr)
print("blocking" if blocking else "findings" if count else "clean")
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
