#!/usr/bin/env bash
set -euo pipefail

workspace=$(git rev-parse --show-toplevel)
scan="$workspace/.github/scripts/snyk-scan.sh"
report="$workspace/snyk-extra.sarif"
label="Snyk Open Source ($SNYK_PROJECT)"
args=(--severity-threshold=medium)

case "$SNYK_ECOSYSTEM" in
  pip)
    args+=(--file="$SNYK_MANIFEST" --package-manager=pip --command="$RUNNER_TEMP/snyk-python/bin/python")
    ;;
  npm)
    cd -- "$(dirname -- "$SNYK_MANIFEST")"
    args+=(--file=package.json --package-manager=npm)
    ;;
  gradle)
    cd desktop/android
    if [[ $SNYK_PROJECT == android-app ]]; then
      args+=(--sub-project=app '--configuration-matching=^(releaseCompileClasspath|releaseRuntimeClasspath)$')
    else
      args+=(--init-script="$workspace/.github/scripts/snyk-gradle-buildscript.gradle"
        '--configuration-matching=^snykBuildscriptClasspath$')
    fi
    ;;
  nuget)
    cd -- "$(dirname -- "$SNYK_MANIFEST")"
    args+=(--dotnet-runtime-resolution=false)
    ;;
  *)
    echo "::error::Unsupported Snyk project ecosystem."
    exit 1
    ;;
esac

# The setup action’s wrapper re-parses regular expressions with eval.
SNYK_CLI=/usr/local/bin/snyk-linux bash "$scan" "$label" "$report" test "${args[@]}"
