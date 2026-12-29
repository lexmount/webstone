#!/usr/bin/env bash
# Use the image's own plan, browser, dataset and scoring code.
set -euo pipefail
SECONDS=0
umask 077
[[ "$IMAGE" =~ ^[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}$ ]] || {
    echo "Expected a digest-pinned Web Fetch image" >&2
    exit 1
}
[[ "$MODE" == smoke || "$MODE" == full ]] || exit 1
root=$(mktemp -d "$RUNNER_TEMP/webfetch.XXXXXXXX")
cleanup() {
    if [[ -n ${container:-} ]]; then
        timeout -k 5s 20s docker rm -fv "$container" >/dev/null || true
    fi
    rm -rf "$root"
}
trap cleanup EXIT
# The runner must expose a fresh, persistent mount for this job only.
[[ "$ENGINE" =~ ^[a-z0-9][a-z0-9-]*$ && "$ARTIFACT_DIR" == /* ]] || exit 1
mountpoint -q "$ARTIFACT_DIR" && [[ -w "$ARTIFACT_DIR" ]] || {
    echo "A writable job artifact mount is required" >&2
    exit 1
}
limits=(--platform linux/amd64 --init --user 10001:10001 --cpus 4 --memory 6g
        --memory-swap 6g --shm-size 512m --cap-drop ALL --security-opt no-new-privileges)
docker pull --platform linux/amd64 "$IMAGE" >/dev/null
docker run --rm "${limits[@]}" --network none "$IMAGE" plan > "$root/plan.json"
container=$(docker create "${limits[@]}" -e "WEBSTONE_IMAGE_ID=$IMAGE" "$IMAGE" "$MODE" "$ENGINE")
# Docker 26 resolves the numeric UID:GID as a passwd name with cp -a.
# Seed just this private container directory, writable by its unprivileged user.
mkdir -m 1777 "$root/out"
tar -C "$root" -cf - out | docker cp - "$container:/"
# Reserve the last ten minutes of the 100-minute step for shutdown and copying.
# Include setup. Never pass zero to timeout, as that would disable the deadline.
budget=${WEBFETCH_COLLECTION_SECONDS:-5400}
[[ "$budget" =~ ^[1-9][0-9]{0,3}$ ]] || exit 1
remaining=$((5400 - SECONDS))
if (( remaining <= 0 )); then
    echo "Setup exhausted the collection deadline" >&2
    exit 1
fi
if (( budget > remaining )); then budget=$remaining; fi
receipt=
status=$(timeout -k 5s "$budget" bash -c '
    docker start "$1" >/dev/null && exec docker wait "$1"
' _ "$container") || {
    status=$?
    case "$status" in
        124|137) receipt=timeout ;;
        *) receipt=client-error ;;
    esac
    # A failed wait client does not stop the provider. Quiesce it before copying.
    timeout -k 5s 45s docker stop --time 15 "$container" >/dev/null ||
        timeout -k 5s 15s docker kill "$container" >/dev/null
}
# Keep partial evidence on failure without printing page data in public logs.
name="$MODE-$ENGINE"
if [[ "$status" != 0 ]]; then name="$name-partial"; fi
# Only the compressed archive crosses the mount. Publish by atomic rename.
stage=$(mktemp -d "$ARTIFACT_DIR/.staging.XXXXXXXX")
trap 'rm -rf -- "$stage"; cleanup' EXIT
docker cp "$container:/out/." - | gzip -1 > "$stage/evidence.tar.gz"
(
    cd "$stage"
    files=(evidence.tar.gz)
    if [[ -n "$receipt" ]]; then
        printf '%s mode=%s engine=%s budget_seconds=%s exit=%s image=%s\n' \
            "$receipt" "$MODE" "$ENGINE" "$budget" "$status" "$IMAGE" > "$receipt.txt"
        files+=("$receipt.txt")
    fi
    sha256sum "${files[@]}" > SHA256SUMS
    chmod 0644 "${files[@]}" SHA256SUMS
    chmod 0755 .
    cat SHA256SUMS
)
mv -T -- "$stage" "$ARTIFACT_DIR/$name"
if [[ "$status" != 0 ]]; then
    echo "Web Fetch $MODE failed for $ENGINE (exit $status)" >&2
    exit 1
fi
