#!/usr/bin/env bash
# Run the same installed scanner and report validation on both exact revisions.
prepare_quality_revisions() {
	mkdir -p "$RUNNER_TEMP/quality-scope"
	if [[ "$GITHUB_EVENT_NAME" == pull_request ]]; then
		[[ "$PR_BASE" =~ ^[0-9a-f]{40}$ ]]
		test "$(git rev-parse HEAD^1)" = "$PR_BASE"
		git worktree add --detach "$RUNNER_TEMP/quality-base" "$PR_BASE"
		test "$(git -C "$RUNNER_TEMP/quality-base" rev-parse HEAD)" = "$PR_BASE"
		mkdir -p "$RUNNER_TEMP/quality-baseline"
	fi
}
scan_revisions() {
	(
		cd "$GITHUB_WORKSPACE"
		out="$RUNNER_TEMP/quality-scope"
		export out
		"$@"
	)
	if [[ "$GITHUB_EVENT_NAME" == pull_request ]]; then
		(
			cd "$RUNNER_TEMP/quality-base"
			out="$RUNNER_TEMP/quality-baseline"
			export out
			"$@"
		)
	fi
}
