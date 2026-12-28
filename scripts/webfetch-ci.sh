#!/usr/bin/env bash
# Use the image's own plan, browser, dataset and scoring code.
set -euo pipefail
umask 077
[[ "$IMAGE" =~ ^[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}$ ]] || {
    echo "Expected a digest-pinned Web Fetch image" >&2
    exit 1
}
[[ "$MODE" == smoke || "$MODE" == full ]] || exit 1
root=$(mktemp -d "$RUNNER_TEMP/webfetch.XXXXXXXX")
cleanup() {
    if [[ -n ${container:-} ]]; then docker rm -fv "$container" >/dev/null || true; fi
    rm -rf "$root"
}
trap cleanup EXIT
printf '%s\n' "$RECIPIENT" > "$root/recipient.pem"
openssl x509 -in "$root/recipient.pem" -checkend 0 -noout
limits=(--platform linux/amd64 --init --user 10001:10001 --cpus 2 --memory 4g
        --memory-swap 4g --shm-size 512m --cap-drop ALL --security-opt no-new-privileges)
docker pull --platform linux/amd64 "$IMAGE" >/dev/null
docker run --rm "${limits[@]}" --network none "$IMAGE" plan > "$root/plan.json"
container=$(docker create "${limits[@]}" -e "WEBSTONE_IMAGE_ID=$IMAGE" "$IMAGE" "$MODE" "$ENGINE")
# Seed a fresh writable output directory without exposing a host path or Docker socket.
mkdir "$root/out"
tar -C "$root" --owner=10001 --group=10001 -cf - out | docker cp -a - "$container:/"
docker start "$container" >/dev/null
status=$(docker wait "$container")
# Keep partial evidence on failure without printing page data in public logs.
docker cp "$container:/out/." - | gzip -1 | openssl cms -encrypt -binary -stream -aes-256-gcm \
    -outform DER -out "$RUNNER_TEMP/evidence.cms" "$root/recipient.pem"
echo 'sealed=true' >> "$GITHUB_OUTPUT"
if [[ "$status" != 0 ]]; then
    echo "Web Fetch $MODE failed for $ENGINE (exit $status)" >&2
    exit 1
fi
