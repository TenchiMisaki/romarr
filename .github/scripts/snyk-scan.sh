#!/usr/bin/env bash
set -euo pipefail

scan_name=$1
sarif_file=$2
shift 2

scan_log=$(mktemp)
trap 'rm -f -- "$scan_log"' EXIT

status=0
"${SNYK_CLI:-snyk}" "$@" --sarif-file-output="$sarif_file" >"$scan_log" 2>&1 || status=$?
cat "$scan_log"

case "$status" in
  0) result=clean ;;
  1) result='findings reported' ;;
  *)
    if ! grep -Eq '(^|[^[:alnum:]_-])SNYK-0006([^[:alnum:]_-]|$)' "$scan_log"; then
      echo "::error::$scan_name failed to run (exit $status)."
      exit "$status"
    fi
    rm -f -- "$sarif_file"
    result='skipped (Snyk test quota exhausted)'
    echo "::notice::$scan_name skipped because the Snyk test quota is exhausted."
    ;;
esac

printf '### %s\n\n%s\n\n' "$scan_name" "$result" >>"$GITHUB_STEP_SUMMARY"
