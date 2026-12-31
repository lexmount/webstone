#!/usr/bin/env bash
# Use the image's own plan, providers, dataset and scoring code.
set -euo pipefail
umask 077
if [[ -n ${BUILT_DIGEST:-} ]]; then
    [[ -z ${IMAGE:-} && $BUILT_DIGEST =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
elif [[ -n ${DOCKERFILE:-} || ! ${IMAGE:-} =~ ^[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}$ ]]; then
    echo "Supply a source branch or a digest-pinned image. Dockerfile paths require a branch." >&2
    exit 1
fi
case "${1:-}" in
    plan) : "${GITHUB_OUTPUT:?Missing job output file}" ;;
    measure)
        case "${BENCHMARK_DNS_MODE:-system}" in
            system|public_doh) ;;
            *) echo "Invalid DNS mode" >&2; exit 1 ;;
        esac
        [[ "$MODE" == smoke || "$MODE" == full ]] || exit 1
        [[ "$PROVIDER" =~ ^[a-z0-9][a-z0-9._-]{0,99}$ && "$PROVIDER" != *-partial ]] || exit 1
        if [[ -n ${CI_ARTIFACT_DIR:-} ]]; then
            [[ "$CI_ARTIFACT_DIR" == /* && -d "$CI_ARTIFACT_DIR" && -w "$CI_ARTIFACT_DIR" ]] || {
                echo "Runner evidence directory is unavailable" >&2
                exit 1
            }
        fi
        ;;
    *) echo "Expected plan or measure" >&2; exit 1 ;;
esac

# Measurement follows the runner lifetime unless a diagnostic sets a deadline.
limit=5400
if [[ $1 == measure && ${MODE:-} == full ]]; then limit=12000; fi
budget=${BENCHMARK_COLLECTION_SECONDS:-}
if [[ $1 == plan || -z ${CI_ARTIFACT_DIR:-} ]]; then budget=${budget:-$limit}; fi
recovery=${BENCHMARK_RECOVERY_SECONDS:-480}
[[ -z "$budget" || "$budget" =~ ^[1-9][0-9]{0,4}$ ]] || exit 1
[[ "$recovery" =~ ^[1-9][0-9]{0,2}$ ]] || exit 1
(( ${budget:-0} <= limit && recovery <= 480 )) || exit 1

root=$(mktemp -d "$RUNNER_TEMP/benchmark.XXXXXXXX")
# Name both containers before creation so cleanup can work even if the client hangs.
container=${root##*/}
export root container budget
cleanup() {
    if [[ -f "$root/planning" ]]; then
        timeout -k 5s 20s docker rm -fv "$container-plan" >/dev/null || true
    fi
    if [[ -f "$root/creating" ]]; then
        timeout -k 5s 20s docker rm -fv "$container" >/dev/null || true
    fi
    if [[ -f "$root/resolver" ]]; then
        timeout -k 5s 20s docker rm -fv "$container-dns" >/dev/null || true
    fi
    if [[ -f "$root/staging" ]]; then
        timeout -k 5s 20s rm -rf -- "$stage" || true
    fi
    rm -rf -- "$root"
}
trap cleanup EXIT

# Pin dnsproxy v0.87.2. Each disposable runner has its own Docker bridge.
# Only proxy bootstrap uses system DNS. No fallback, host port or shared cache.
start_resolver() {
    local proxy=adguard/dnsproxy@sha256:4be08f3e982c1e09226b9d1bcd1a09e2b6d73c018175b63c38f6f09cce6cd907
    local endpoint=https://cloudflare-dns.com/dns-query
    local name="$container-dns"
    touch "$root/resolver"
    timeout -k 5s 180 docker run -d --name "$name" --platform linux/amd64 --network bridge \
        --user 10001:10001 --read-only --cap-drop ALL --cap-add NET_BIND_SERVICE \
        --security-opt no-new-privileges --memory 128m --pids-limit 64 \
        "$proxy" --listen=0.0.0.0 --port=53 --timeout=5s -u "$endpoint" >/dev/null
    resolver=$(docker inspect -f '{{.NetworkSettings.Networks.bridge.IPAddress}}' "$name")
    [[ $resolver =~ ^[0-9]+(\.[0-9]+){3}$ ]] || return 1
    timeout -k 5s 20 docker exec "$name" nslookup -type=A example.com 127.0.0.1 >/dev/null
    printf 'mode=public_doh\nendpoint=%s\nproxy=%s\n' "$endpoint" "$proxy" > "$root/dns.txt"
}

collect() {
    limits=(--platform linux/amd64 --init --user 10001:10001 --cpus 4 --memory 6g
            --memory-swap 6g --shm-size 512m --cap-drop ALL --security-opt no-new-privileges)
    IMAGE=$(bash scripts/benchmark-image.sh pull)
    unset PACKAGE_TOKEN
    if [[ $1 == plan ]]; then
        touch "$root/planning"
        # Bound the plan before parsing. Keep image output out of public logs.
        docker run --rm --name "$container-plan" "${limits[@]}" --network none \
            -e "WEBSTONE_IMAGE_ID=$IMAGE" "$IMAGE" plan 2>/dev/null | head -c 65537 > "$root/plan.json"
        rm -f "$root/planning"
        return
    fi
    if [[ ${BENCHMARK_DNS_MODE:-system} == public_doh ]]; then
        local resolver
        start_resolver
        limits+=(--network bridge --dns "$resolver")
    fi
    touch "$root/creating"
    docker create --name "$container" "${limits[@]}" -e "WEBSTONE_IMAGE_ID=$IMAGE" \
        "$IMAGE" "$MODE" "$PROVIDER" >/dev/null
    # Seed a fresh output directory for the numeric Docker user without cp -a.
    mkdir -m 1777 "$root/out"
    tar -C "$root" -cf - out | docker cp - "$container:/"
    # Recovery runs in another process. Record the exact image used by create.
    printf '%s\n' "$IMAGE" > "$root/image"
    touch "$root/collecting"
    docker start "$container" >/dev/null
    if [[ -z ${CI_ARTIFACT_DIR:-} || -n $budget ]]; then
        docker wait "$container"
        return
    fi
    # Refresh diagnostic evidence while the same container keeps running.
    # Only the wait client expires. Its stdout is reserved for the exit code.
    local result rc
    while true; do
        if result=$(timeout -k 5s 600 docker wait "$container"); then
            printf '%s\n' "$result"
            return
        else
            rc=$?
            [[ $rc == 124 || $rc == 137 ]] || return "$rc"
        fi
        if ! timeout -k 5s "$recovery" bash -euo pipefail -c checkpoint >&2; then
            echo "Failed to checkpoint $PROVIDER. Keeping the previous copy." >&2
        fi
    done
}

checkpoint() {
    local tmp="$snapshot.tmp" digest file old
    docker cp "$container:/out/." - | gzip -1 > "$tmp"
    digest=$(sha256sum < "$tmp")
    file="$snapshot.${digest%% *}.partial.tar.gz"
    chmod 0644 "$tmp"
    mv -T -- "$tmp" "$file"
    for old in "$snapshot".*.partial.tar.gz; do
        if [[ "$old" != "$file" ]]; then rm -f -- "$old"; fi
    done
    echo "Saved diagnostic checkpoint for $PROVIDER: ${file##*/}"
}

archive() {
    local name="$MODE-$PROVIDER" files=(evidence.tar.gz)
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
            printf '%s mode=%s provider=%s budget_seconds=%s exit=%s image=%s\n' \
                "$receipt" "$MODE" "$PROVIDER" "${budget:-none}" "$status" "$IMAGE" > "$receipt.txt"
            files+=("$receipt.txt")
        fi
        if [[ -f "$root/dns.txt" ]]; then
            cp "$root/dns.txt" dns.txt
            files+=(dns.txt)
        fi
        sha256sum "${files[@]}" > SHA256SUMS
        chmod 0644 "${files[@]}" SHA256SUMS
        chmod 0755 .
        cat SHA256SUMS
    )
    mv -T -- "$stage" "$ARTIFACT_DIR/$name"
    # Only temporary archives are eligible for explicit publication.
    if [[ -z ${CI_ARTIFACT_DIR:-} ]]; then
        printf 'archive=%s\n' "$ARTIFACT_DIR/$name" >> "$GITHUB_OUTPUT"
    fi
}

export -f collect archive checkpoint start_resolver
if [[ $1 == plan ]]; then
    timeout -k 5s "$budget" bash -euo pipefail -c 'collect plan' || {
        echo "Offline plan failed or exceeded its budget" >&2
        exit 1
    }
    node - "$root/plan.json" >> "$GITHUB_OUTPUT" <<'JS'
const data = require("node:fs").readFileSync(process.argv[2]);
function fail(message) {
    console.error(message);
    process.exit(1);
}
if (data.length > 65536) fail("Plan exceeds 64 KiB");
let plan;
try {
    plan = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(data));
} catch {
    fail("Expected one JSON plan on stdout");
}
// Only the validated array may influence the job matrix.
const ids = plan?.providers;
if (!Array.isArray(ids) || !ids.length || ids.length > 256 || new Set(ids).size !== ids.length)
    fail("Expected 1 to 256 unique providers");
if (!ids.every(id => typeof id === "string" && /^[a-z0-9][a-z0-9._-]{0,99}$/.test(id)
    && !id.endsWith("-partial"))) fail("Invalid provider ID");
console.log("providers=" + JSON.stringify(ids));
JS
    exit 0
fi

if [[ -n ${CI_ARTIFACT_DIR:-} ]]; then
    ARTIFACT_DIR=$CI_ARTIFACT_DIR
else
    : "${GITHUB_OUTPUT:?Missing job output file}"
    ARTIFACT_DIR=$(mktemp -d "$RUNNER_TEMP/evidence.XXXXXXXX")
fi
export ARTIFACT_DIR
stage="$ARTIFACT_DIR/.staging.$container"
snapshot="$ARTIFACT_DIR/$MODE-$PROVIDER.$container"
export stage snapshot recovery
receipt=
measure=(bash -euo pipefail -c 'collect measure')
if [[ -n $budget ]]; then measure=(timeout -k 5s "$budget" "${measure[@]}"); fi
status=$("${measure[@]}") || {
    status=$?
    receipt=client-error
    if [[ -n $budget && ($status == 124 || $status == 137) ]]; then receipt=timeout; fi
    if [[ ! -f "$root/collecting" ]]; then
        echo "Benchmark setup failed for $PROVIDER ($receipt, exit $status)" >&2
        exit 1
    fi
    IFS= read -r IMAGE < "$root/image"
    export IMAGE
}
export status receipt
timeout -k 5s "$recovery" bash -euo pipefail -c archive
rm -f -- "$snapshot.tmp" "$snapshot".*.partial.tar.gz
if [[ "$status" != 0 ]]; then
    echo "Benchmark $MODE failed for $PROVIDER (exit $status)" >&2
    exit 1
fi
