#!/bin/sh
# Install the CI lock and any caller-specific, hash-pinned requirements.
set -eu
cd "$(dirname "$0")/.."

build_constraints=locks/ci-build.txt
if ! grep -Eq '^setuptools==[0-9]+(\.[0-9]+)+ --hash=sha256:[0-9a-f]{64}$' "$build_constraints"; then
    printf '%s\n' "Missing a hash-pinned setuptools build constraint in $build_constraints" >&2
    exit 1
fi

# Match the pip version used by the Docker builders.
printf '%s\n' 'pip==26.3 --hash=sha256:f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13' \
    | python -m pip --isolated --disable-pip-version-check install --force-reinstall --no-cache-dir \
        --only-binary=:all: --no-deps --require-hashes -r /dev/stdin
python -m pip --isolated --disable-pip-version-check install --no-cache-dir --require-hashes \
    --build-constraint "$build_constraints" -r locks/ci.txt "$@"
