#!/usr/bin/env bash
set -euo pipefail

expected_repo=TenchiMisaki/romarr
workflow_path=.github/workflows/cross-platform.yml
[[ ${GH_REPO:-} == "$expected_repo" ]]
mode=${1:---report}
case "$mode" in
  --report|--notify) ;;
  *) exit 2 ;;
esac

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

check_source() {
  local repo=$1 expected=$2 commit actual short title existing body branch role review remote
  [[ "$expected" =~ ^[0-9a-f]{64}$ ]]
  commit=$(gh api "repos/$repo/commits/main" --jq .sha)
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]]
  gh api -H 'Accept: application/vnd.github.raw+json'     "repos/$repo/contents/$workflow_path?ref=$commit" > "$scratch/workflow"
  [[ -s "$scratch/workflow" ]]
  actual=$(sha256sum "$scratch/workflow" | cut -d' ' -f1)
  if [[ "$actual" == "$expected" ]]; then
    printf '%s matches the recorded workflow digest.\n' "$repo"
    return
  fi

  short=${actual:0:12}
  title="ci: macOS workflow changed in $repo ($short)"
  printf '%s\n' "$title"
  [[ "$mode" == --notify ]] || return 0
  role=fork
  if [[ "$repo" == BlizzHacker/romarr ]]; then
    role=upstream
  fi
  branch="automation/macos-pin-$role-$short"
  existing=$(gh pr list --repo "$expected_repo" --state all --head "$branch" \
    --base main --json number --jq '.[].number')
  if [[ -n "$existing" ]]; then
    return
  fi

  review="$scratch/review-$role"
  git clone --quiet --local --no-hardlinks --no-checkout . "$review"
  git -C "$review" switch --quiet --detach "$(git rev-parse HEAD)"
  awk -v source="$repo" -v digest="$actual" \
    'BEGIN { OFS="\t" } $1 == source { $2 = digest } { print $1, $2 }' \
    .github/macos-workflow-digests.tsv > "$review/.github/macos-workflow-digests.tsv"
  git -C "$review" add .github/macos-workflow-digests.tsv
  git -C "$review" -c user.name='github-actions[bot]' \
    -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
    commit --quiet -m "$title"
  remote="https://github.com/$expected_repo.git"
  if [[ -n "$(git ls-remote --heads "$remote" "refs/heads/$branch")" ]]; then
    git -C "$review" fetch --quiet --no-tags "$remote" "refs/heads/$branch"
    git -C "$review" diff --quiet HEAD FETCH_HEAD
  else
    git -C "$review" push "$remote" "HEAD:refs/heads/$branch"
  fi

  body="$scratch/review-$role.md"
  cat > "$body" <<EOF
GitHub detected a change to the platform workflow that runs native macOS checks.

- Source: https://github.com/$repo/blob/$commit/$workflow_path
- Recorded SHA-256: $expected
- Observed SHA-256: $actual

This updates the drift-check baseline. Review the case-level assertions and exact-source evidence before changing the runner's separate trusted workflow allowlist.
EOF
  gh pr create --repo "$expected_repo" --base main --head "$branch" \
    --title "$title" --body-file "$body" --assignee TenchiMisaki
}

mapfile -t pins < .github/macos-workflow-digests.tsv
[[ ${#pins[@]} == 2 ]]
read -r upstream_repo upstream_digest < <(printf '%s\n' "${pins[0]}")
read -r fork_repo fork_digest < <(printf '%s\n' "${pins[1]}")
[[ "$upstream_repo" == BlizzHacker/romarr && "$fork_repo" == "$expected_repo" ]]
check_source "$upstream_repo" "$upstream_digest"
check_source "$fork_repo" "$fork_digest"
