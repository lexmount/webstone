#!/usr/bin/env bash
# Extract a frozen input bundle without running its entry point.
set -euo pipefail
umask 077
[[ "$BUNDLE" =~ ^[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}$ ]] || {
    echo "Expected a digest-pinned input image" >&2
    exit 1
}
root=$(mktemp -d "$RUNNER_TEMP/webfetch.XXXXXXXX")
cleanup() {
    if [[ -n ${sidecar:-} ]]; then docker rm -f "$sidecar" >/dev/null || true; fi
    if [[ -n ${source_id:-} ]]; then docker rm -v "$source_id" >/dev/null || true; fi
    rm -rf "$root"
}
trap cleanup EXIT
printf '%s\n' "$RECIPIENT" > "$root/recipient.pem"
openssl x509 -in "$root/recipient.pem" -checkend 0 -noout
test -f configs/providers.webfetch-local.json
source_id=$(docker create "$BUNDLE" /bin/true)
docker cp "$source_id:/webfetch/inputs" "$root/inputs"
# Keep browser executables off the PATH used for checkout and sealing.
if [[ "$ENGINE" != kitesurf-local ]]; then
    docker cp "$source_id:/webfetch/engines/$ENGINE" "$root/engine"
    test -f "$root/engine/browser" && test ! -L "$root/engine/browser" && test -x "$root/engine/browser" || exit 1
    case "$ENGINE" in
        moli-webfetch) export MOLI_BINARY="$root/engine/browser" ;;
        *) export "${ENGINE^^}_BINARY=$root/engine/browser" ;;
    esac
fi
uv sync --frozen --extra headless-eval
npm ci --ignore-scripts --no-audit --no-fund
if [[ "$ENGINE" == kitesurf-local ]]; then
    image=$(node -p 'require("./src/harness/web_fetch/data/markdown-cli.json")["kitesurf-local"].image')
    [[ "$image" =~ @sha256:[a-f0-9]{64}$ ]]
    sidecar=$(docker run -d -p 127.0.0.1:18787:8787 "$image")
    timeout 60 bash -c 'until echo > /dev/tcp/127.0.0.1/18787 2>/dev/null; do sleep 1; done'
fi
uv run --frozen --no-sync python scripts/webfetch_ci.py "$root/inputs" "$root/result"
tar -C "$root/result" -czf - . | openssl cms -encrypt -binary -stream -aes-256-gcm \
    -outform DER -out "$RUNNER_TEMP/evidence.cms" "$root/recipient.pem"
