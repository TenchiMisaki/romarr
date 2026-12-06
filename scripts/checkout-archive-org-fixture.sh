#!/usr/bin/env bash
set -euo pipefail

source_lock=locks/archive-org-fixture-source.txt
test -f "$source_lock" && test ! -L "$source_lock"
mapfile -t sources < "$source_lock"
if [[ "${#sources[@]}" -ne 1 ]]; then
  printf 'FAIL: %s needs one approved Archive.org fixture source\n' "$source_lock" >&2
  exit 1
fi
source=${sources[0]}
case "$source" in
  https://git.romarr.app/romarr/rom-hub-archive-org.git|https://git.moveweight.com/BlizzHacker/rom-hub-archive-org.git) ;;
  *) printf 'FAIL: Archive.org fixture source is retired or unapproved: %s\n' "$source" >&2; exit 1 ;;
esac
pin=$1
target=$2
[[ "$pin" =~ ^[0-9a-f]{40}$ && ! -e "$target" && ! -L "$target" ]]
export GIT_TERMINAL_PROMPT=0
if ! git -c credential.helper= -c core.hooksPath=/dev/null clone --quiet --no-checkout \
    --single-branch --branch main --no-tags -- "$source" "$target"; then
  printf 'FAIL: cannot fetch Archive.org fixture from %s\n' "$source" >&2
  exit 1
fi
test "$(git -C "$target" remote get-url origin)" = "$source"
if ! git -C "$target" merge-base --is-ancestor "$pin" refs/remotes/origin/main; then
  printf 'FAIL: Archive.org fixture %s is not in the approved main history at %s\n' "$pin" "$source" >&2
  exit 1
fi
git -C "$target" -c core.hooksPath=/dev/null checkout --quiet --detach "$pin"
test "$(git -C "$target" rev-parse HEAD)" = "$pin"
test -f "$target/manifest.toml"
test -z "$(git -C "$target" status --porcelain)"
