#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || -z "$1" || -e "$1" || -L "$1" ]]; then
    echo "Usage: $0 <new fixture directory>" >&2
    exit 2
fi

fixture=$1
tag=v0.4.1
commit=3b49c1c67ccedfc5f072c19e3dd4990fec0b0d5f
primary=https://git.romarr.app/romarr/rom-hub-archive-org
mirror=https://git.moveweight.com/BlizzHacker/rom-hub-archive-org

scratch=$(mktemp -d "${fixture}.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
export GIT_TERMINAL_PROMPT=0

clone_fixture() {
    git -c http.lowSpeedLimit=1 -c http.lowSpeedTime=20         clone --depth 1 --branch "$tag" "$1" "$2"
}

if clone_fixture "$primary" "$scratch/primary"; then
    checkout="$scratch/primary"
    source=primary
else
    echo "::warning::Could not fetch Archive.org fixture from the primary. Trying the MoveWeight mirror."
    clone_fixture "$mirror" "$scratch/mirror"
    checkout="$scratch/mirror"
    source=mirror
fi

actual=$(git -C "$checkout" rev-parse HEAD)
if [[ "$actual" != "$commit" ]]; then
    printf 'Archive.org fixture from %s resolved to %s, expected %s.\n' "$source" "$actual" "$commit" >&2
    exit 1
fi

mv -- "$checkout" "$fixture"
printf 'Verified Archive.org fixture %s (%s) from %s.\n' "$tag" "$commit" "$source"
