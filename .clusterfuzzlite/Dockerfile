# Build image for the ClusterFuzzLite fuzzers (see .github/workflows/clusterfuzzlite.yml).
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:41fc29dfffff39ad900d784f24371df5cce64ccf4c6711f671be3a28bb46ec08
RUN groupadd --gid 10001 fuzzbuild \
    && useradd --uid 10001 --gid 10001 --create-home fuzzbuild \
    && mkdir -p "$SRC/romarr" "$OUT" "$WORK" \
    && chown 10001:10001 "$SRC" "$SRC/romarr" "$OUT" "$WORK"
COPY --chown=10001:10001 romarr/ $SRC/romarr/romarr/
COPY --chown=10001:10001 fuzz/ $SRC/romarr/fuzz/
COPY .clusterfuzzlite/build.sh $SRC/
# The OSS-Fuzz compiler stages its compatibility archive in a writable directory.
ENV LIB_FUZZING_ENGINE_DEPRECATED=/work/libFuzzingEngine.a
WORKDIR $SRC/romarr
USER 10001:10001
