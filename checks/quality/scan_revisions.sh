#!/usr/bin/env bash
# Run the same installed scanner and report validation on both exact revisions.
prepare_quality_revisions() {
	mkdir -p "$RUNNER_TEMP/quality-scope"
	if [[ "$GITHUB_EVENT_NAME" == pull_request ]]; then
		[[ "$PR_BASE" =~ ^[0-9a-f]{40}$ ]]
		[[ "$(git cat-file -p HEAD | sed -n '2s/^parent //p')" == "$PR_BASE" ]]
		if ! git cat-file -e "$PR_BASE^{commit}"; then
			git fetch --no-tags --depth=1 origin "$PR_BASE"
		fi
		git worktree add --detach "$RUNNER_TEMP/quality-base" "$PR_BASE"
		[[ "$(git -C "$RUNNER_TEMP/quality-base" rev-parse HEAD)" == "$PR_BASE" ]]
		mkdir -p "$RUNNER_TEMP/quality-baseline"
	fi
}
scan_revisions() {
	local candidate_status
	(
		cd "$GITHUB_WORKSPACE" || exit 1
		"$@" "$RUNNER_TEMP/quality-scope"
	)
	candidate_status=$?
	if ((candidate_status != 0)); then
		return "$candidate_status"
	fi
	if [[ "$GITHUB_EVENT_NAME" == pull_request ]]; then
		(
			cd "$RUNNER_TEMP/quality-base" || exit 1
			"$@" "$RUNNER_TEMP/quality-baseline"
		)
	fi
}

inventory_scope() {
	local out="$1"
	local -a args=()
	if [[ "$GITHUB_EVENT_NAME" == pull_request && "$PWD" == "$GITHUB_WORKSPACE" ]]; then
		args+=(--base "$PR_BASE")
	fi
	python3 "$GITHUB_WORKSPACE/checks/quality/scanner_scope.py" "$out" "${args[@]}"
}

prepare_scanner_scope() {
	prepare_quality_revisions
	scan_revisions inventory_scope
}
