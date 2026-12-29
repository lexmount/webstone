#!/usr/bin/env bash
# Use the image's own plan, browser, dataset and scoring code.
set -euo pipefail
umask 077
[[ "$IMAGE" =~ ^[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}$ ]] || {
    echo "Expected a digest-pinned Web Fetch image" >&2
    exit 1
}
[[ "$MODE" == smoke || "$MODE" == full ]] || exit 1
[[ "$ENGINE" =~ ^[a-z0-9][a-z0-9-]*$ && "$ARTIFACT_DIR" == /* ]] || exit 1

# Shorter budgets are useful for diagnostics. Never allow timeout's unlimited 0.
budget=${WEBFETCH_COLLECTION_SECONDS:-5400}
recovery=${WEBFETCH_RECOVERY_SECONDS:-480}
[[ "$budget" =~ ^[1-9][0-9]{0,3}$ && "$recovery" =~ ^[1-9][0-9]{0,2}$ ]] || exit 1
(( budget <= 5400 && recovery <= 480 )) || exit 1

root=$(mktemp -d "$RUNNER_TEMP/webfetch.XXXXXXXX")
# Name both containers before creation so cleanup can work even if the client hangs.
container=${root##*/}
stage="$ARTIFACT_DIR/.staging.$container"
export root container stage budget
cleanup() {
    if [[ -f "$root/planning" ]]; then
        timeout -k 5s 20s docker rm -fv "$container-plan" >/dev/null || true
    fi
    if [[ -f "$root/creating" ]]; then
        timeout -k 5s 20s docker rm -fv "$container" >/dev/null || true
    fi
    if [[ -f "$root/staging" ]]; then
        timeout -k 5s 20s rm -rf -- "$stage" || true
    fi
    rm -rf -- "$root"
}
trap cleanup EXIT

collect() {
    mountpoint -q "$ARTIFACT_DIR" && [[ -w "$ARTIFACT_DIR" ]] || {
        echo "A writable job artifact mount is required" >&2
        exit 1
    }
    limits=(--platform linux/amd64 --init --user 10001:10001 --cpus 4 --memory 6g
            --memory-swap 6g --shm-size 512m --cap-drop ALL --security-opt no-new-privileges)
    docker pull --platform linux/amd64 "$IMAGE" >/dev/null
    touch "$root/planning"
    docker run --rm --name "$container-plan" "${limits[@]}" --network none "$IMAGE" plan > "$root/plan.json"
    rm "$root/planning"
    touch "$root/creating"
    docker create --name "$container" "${limits[@]}" -e "WEBSTONE_IMAGE_ID=$IMAGE" \
        "$IMAGE" "$MODE" "$ENGINE" >/dev/null
    # Seed a fresh output directory for the numeric Docker user without cp -a.
    mkdir -m 1777 "$root/out"
    tar -C "$root" -cf - out | docker cp - "$container:/"
    touch "$root/collecting"
    docker start "$container" >/dev/null
    docker wait "$container"
}

archive() {
    local name="$MODE-$ENGINE" files=(evidence.tar.gz)
    if [[ -n "$receipt" ]]; then
        # Killing the wait client alone leaves the provider running.
        timeout -k 5s 45s docker stop --time 15 "$container" >/dev/null ||
            timeout -k 5s 15s docker kill "$container" >/dev/null
    fi
    if [[ "$status" != 0 ]]; then name="$name-partial"; fi
    mkdir "$stage"
    touch "$root/staging"
    (
        cd "$stage"
        docker cp "$container:/out/." - | gzip -1 > evidence.tar.gz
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
}

# One process-group deadline for all setup and collection, then one for recovery.
# The 100-minute step leaves two minutes for kill escalation and final cleanup.
export -f collect archive
receipt=
status=$(timeout -k 5s "$budget" bash -euo pipefail -c collect) || {
    status=$?
    case "$status" in
        124|137) receipt=timeout ;;
        *) receipt=client-error ;;
    esac
    if [[ ! -f "$root/collecting" ]]; then
        echo "Web Fetch setup failed for $ENGINE ($receipt, exit $status)" >&2
        exit 1
    fi
}
export status receipt
timeout -k 5s "$recovery" bash -euo pipefail -c archive
if [[ "$status" != 0 ]]; then
    echo "Web Fetch $MODE failed for $ENGINE (exit $status)" >&2
    exit 1
fi
