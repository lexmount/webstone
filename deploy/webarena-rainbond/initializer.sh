#!/bin/sh
set -eu

wait_ctrl() {
  url="$1"
  attempts=0
  # The pinned control server serializes success as the first top-level field.
  # A disconnected /init request can mean a missing base URL, even if HTTP is up.
  until response="$(wget -T 15 -qO- "$url/status" 2>/dev/null)" &&
    printf '%s' "$response" | tr -d '[:space:]' | grep -Eq '^\{"success":true([,].*)?\}$'; do
    attempts=$((attempts + 1))
    if [ "$attempts" -ge "${ENV_CTRL_MAX_ATTEMPTS:-360}" ]; then
      echo "env-ctrl timeout: $url" >&2
      exit 1
    fi
    sleep "${ENV_CTRL_RETRY_SECONDS:-5}"
  done
}

wait_ctrl "$REDDIT_CTRL_URL"
wait_ctrl "$GITLAB_CTRL_URL"

www="$(mktemp -d)"
printf 'ready\n' >"$www/index.html"
if busybox --list | grep -qx httpd; then
  exec busybox httpd -f -p 8080 -h "$www"
fi
if busybox --list | grep -qx nc; then
  while :; do
    printf 'HTTP/1.1 200 OK\r\nContent-Length: 6\r\nConnection: close\r\n\r\nready\n' |
      busybox nc -l -p 8080
  done
fi
echo "initializer image has neither the httpd nor nc BusyBox applet" >&2
exit 1
