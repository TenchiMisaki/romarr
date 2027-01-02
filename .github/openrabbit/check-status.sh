#!/usr/bin/env bash
# Update only the GitHub Actions check for an exact personal-fork PR revision.
set -euo pipefail
[[ "${GITHUB_REPOSITORY_ID:-}" == 1486459831 && "${GITHUB_REPOSITORY:-}" == TenchiMisaki/romarr ]]
[[ "${OPENRABBIT_PR:-}" =~ ^[1-9][0-9]*$ && "${OPENRABBIT_HEAD:-}" =~ ^[0-9a-f]{40}$ ]]
repo="repos/$GITHUB_REPOSITORY"
external="romarr-openrabbit:$OPENRABBIT_PR:$OPENRABBIT_HEAD"
url="https://github.com/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT"
id="${OPENRABBIT_CHECK_ID:-0}"

# Return success for the current open personal-fork head; API failures are nonzero.
eligible() {
	local pr
	pr=$(gh api "$repo/pulls/$OPENRABBIT_PR") || return 2
	jq -e --arg sha "$OPENRABBIT_HEAD" --argjson repo "$GITHUB_REPOSITORY_ID" '
    .state == "open" and .draft == false and .head.sha == $sha and
    .head.repo.id == $repo and .base.repo.id == $repo and .base.ref == "main"
  ' <<<"$pr" >/dev/null || return 1
	pr_created=$(jq -er '.created_at | select(test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"))' <<<"$pr") || return 2
}
# Return one exact-head check ID, or 0 for no check; reject ambiguous or failed reads.
find_check() {
	gh api --paginate --slurp "$repo/commits/$OPENRABBIT_HEAD/check-runs?check_name=OpenRabbit&filter=all&per_page=100" |
		jq -er --arg external "$external" '
      [.[].check_runs[] | select(.external_id == $external and .app.slug == "github-actions")] |
      if length == 0 then 0 elif length == 1 then .[0].id else error("Multiple OpenRabbit checks") end
    '
}
# Verify the check belongs to this repository, PR revision and GitHub Actions app.
verify_check() {
	[[ "$id" =~ ^[1-9][0-9]*$ ]]
	gh api "$repo/check-runs/$id" | jq -e --arg external "$external" --arg sha "$OPENRABBIT_HEAD" '
    .name == "OpenRabbit" and .head_sha == $sha and .external_id == $external and .app.slug == "github-actions"
  ' >/dev/null
}
# Create a check once, resolving an ambiguous write by readback. Only the
# dispatched reviewer creates a queued check. The queue can create a terminal
# failure atomically, but must never leave a queued check before dispatch.
create_check() {
	local status=${1:-queued} message=${2:-} payload
	payload=$(jq -n --arg sha "$OPENRABBIT_HEAD" --arg external "$external" \
		--arg url "$url" --arg status "$status" --arg message "$message" '
    {name:"OpenRabbit",head_sha:$sha,external_id:$external,status:$status,details_url:$url} +
    (if $status == "completed" then {conclusion:"failure",output:{title:"OpenRabbit",summary:$message}}
     else {output:{title:"OpenRabbit",summary:("Queued by OpenRabbit workflow " + $url)}}
     end)
  ')
	if ! id=$(gh api --method POST "$repo/check-runs" --input - --jq .id <<<"$payload"); then
		# An ambiguous write is read back, never retried.
		id=$(find_check)
	fi
	verify_check
	gh api "$repo/check-runs/$id" | jq -e --arg status "$status" --arg url "$url" '
    .status == $status and
    (if $status == "completed" then .conclusion == "failure"
     else .output.summary == ("Queued by OpenRabbit workflow " + $url)
     end)
  ' >/dev/null
}
# Change only the verified check and require acknowledgement of the resulting status.
update_check() {
	verify_check
	local status=$1 conclusion=${2:-} message=${3:-}
	jq -n --arg status "$status" --arg conclusion "$conclusion" --arg message "$message" --arg url "$url" '
    {status:$status,details_url:$url} +
    (if $status == "completed" then {conclusion:$conclusion,output:{title:"OpenRabbit",summary:$message}} else {} end)
  ' | gh api --method PATCH "$repo/check-runs/$id" --input - |
		jq -e --arg status "$status" --arg conclusion "$conclusion" '
      .status == $status and ($status != "completed" or .conclusion == $conclusion)
    ' >/dev/null
}
# Read a complete workflow inventory, scoped to the PR lifetime when known.
# A partial history cannot prove that another attempt does not exist.
workflow_history() {
	local workflow=$1 event=$2 runs
	local -a filter=()
	if [[ -n "${pr_created:-}" ]]; then filter=(-f "created=>=$pr_created"); fi
	runs=$(gh api --paginate --slurp --method GET "$repo/actions/workflows/$workflow/runs" \
		-f "event=$event" -f branch=main -f per_page=100 "${filter[@]}") || return 2
	jq -ec 'if length == 0 or (.[0].total_count != ([.[].workflow_runs[]] | length))
      then error("Incomplete workflow history") else [.[].workflow_runs[]] end' <<<"$runs"
}
# Return 0 for a matching dispatch, 1 for none, or nonzero for a failed API read.
dispatch_confirmed() {
	local title manual_title runs
	title="OpenRabbit PR #$OPENRABBIT_PR at $OPENRABBIT_HEAD check $id"
	manual_title="OpenRabbit PR #$OPENRABBIT_PR at $OPENRABBIT_HEAD check 0"
	runs=$(workflow_history pr_agent.yml workflow_dispatch) || return 2
	jq -e --arg title "$title" --arg manual "$manual_title" 'any(.[]; .display_title == $title or (.display_title == $manual and .status != "completed"))' <<<"$runs" >/dev/null
}
# A later CI run must not retry an interrupted/failed queue for this head,
# including an attempt that died before the dispatch response reached us.
prior_queue_failed() {
	local runs
	[[ "$GITHUB_RUN_ID" =~ ^[1-9][0-9]*$ && "$GITHUB_RUN_ATTEMPT" =~ ^[1-9][0-9]*$ ]] || return 2
	if [[ "$GITHUB_RUN_ATTEMPT" != 1 ]]; then return 0; fi
	runs=$(workflow_history openrabbit_first_review.yml workflow_run) || return 2
	jq -e --arg title "Queue OpenRabbit review at $OPENRABBIT_HEAD" --argjson current "$GITHUB_RUN_ID" '
    if any(.[]; .id == $current and .display_title == $title) then
      any(.[]; .id != $current and .display_title == $title and
        .status == "completed" and .conclusion != "success" and .conclusion != "skipped")
    else error("Current queue identity not verified") end
  ' <<<"$runs" >/dev/null
}
# Under the review concurrency lock, finalize a legacy queued check only if its queue ended without a matching dispatch.
recover_orphaned_queue() {
	local check details origin pattern result
	verify_check
	check=$(gh api "$repo/check-runs/$id")
	if ! jq -e '.status == "queued"' <<<"$check" >/dev/null; then return 0; fi
	details=$(jq -er '.details_url' <<<"$check")
	pattern='^https://github[.]com/TenchiMisaki/romarr/actions/runs/([1-9][0-9]*)/attempts/([1-9][0-9]*)$'
	if [[ ! "$details" =~ $pattern ]]; then return 0; fi
	origin=$(gh api "$repo/actions/runs/${BASH_REMATCH[1]}/attempts/${BASH_REMATCH[2]}")
	# Do not touch a check owned by a manual review or a still-running queue attempt.
	if ! jq -e '.path == ".github/workflows/openrabbit_first_review.yml" and .status == "completed"' <<<"$origin" >/dev/null; then return 0; fi
	if dispatch_confirmed; then return 0; else result=$?; fi
	if [[ "$result" != 1 ]]; then return "$result"; fi
	update_check completed failure "The original queue attempt ended without a confirmed dispatch. An explicit review dispatch can recover this check; no automatic retry."
}
case "${1:-}" in
queue)
	eligible
	id=$(find_check)
	if [[ "$id" != 0 ]]; then
		echo "An OpenRabbit check already exists for this exact revision."
		verify_check
		check=$(gh api "$repo/check-runs/$id")
		if jq -e '.status == "queued"' <<<"$check" >/dev/null; then
			printf 'recover_id=%s\n' "$id" >>"$GITHUB_OUTPUT"
		fi
		exit 0
	fi
	# A review with check ID 0 owns check creation in its prepare job. This
	# removes the cancellation window between creating a check and dispatch.
	if dispatch_confirmed; then
		echo "A review workflow already exists for this exact revision; no automatic retry."
		exit 0
	else
		result=$?
		[[ "$result" == 1 ]] || exit "$result"
	fi
	if prior_queue_failed; then
		create_check completed "A previous queue attempt was interrupted. Explicit review dispatch required; no automatic retry."
		exit 1
	else
		result=$?
		[[ "$result" == 1 ]] || exit "$result"
	fi
	if ! gh workflow run pr_agent.yml --repo "$GITHUB_REPOSITORY" --ref main \
		-f "pull_number=$OPENRABBIT_PR" -f "head_sha=$OPENRABBIT_HEAD" -f "check_run_id=0"; then
		if dispatch_confirmed; then
			echo "Matching review dispatch found by readback; no retry."
		else
			create_check completed "Review dispatch could not be confirmed. No automatic retry."
			exit 1
		fi
	fi
	;;
prepare)
	# Both creation paths share the same per-head non-cancelling concurrency group.
	if [[ "$id" == 0 ]]; then
		eligible
		id=$(find_check)
		if [[ "$id" == 0 ]]; then create_check; fi
	fi
	verify_check
	printf 'id=%s\n' "$id" >>"$GITHUB_OUTPUT"
	;;
start)
	verify_check
	update_check in_progress
	;;
recover)
	recover_orphaned_queue
	;;
reconcile)
	automatic=true
	if [[ "$id" == 0 ]]; then
		automatic=false
		id=$(find_check)
		if [[ "$id" == 0 ]]; then exit 0; fi
	fi
	verify_check
	[[ "${OPENRABBIT_RUN_ID:-}" =~ ^[1-9][0-9]*$ && "${OPENRABBIT_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ]]
	url="https://github.com/$GITHUB_REPOSITORY/actions/runs/$OPENRABBIT_RUN_ID/attempts/$OPENRABBIT_RUN_ATTEMPT"
	check=$(gh api "$repo/check-runs/$id")
	if ! jq -e --arg url "$url" --argjson automatic "$automatic" '
      (.status == "queued" and ($automatic or .details_url == $url or
        .output.summary == ("Queued by OpenRabbit workflow " + $url))) or
      (.status == "in_progress" and .details_url == $url)
    ' <<<"$check" >/dev/null; then
		exit 0
	fi
	case "${2:-}" in
	cancelled) conclusion=cancelled ;;
	timed_out) conclusion=timed_out ;;
	skipped) conclusion=neutral ;;
	*) conclusion=failure ;;
	esac
	update_check completed "$conclusion" "Review workflow ended without finalizing the exact-head check. See the linked workflow."
	;;
finish)
	case "${2:-}" in
	success | neutral | failure | timed_out | cancelled) ;;
	*) exit 1 ;;
	esac
	update_check completed "$2" "$3"
	;;
*) exit 1 ;;
esac
