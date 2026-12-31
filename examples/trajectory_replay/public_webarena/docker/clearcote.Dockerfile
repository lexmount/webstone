# One image for both replay suites: LexBench-Trajectory-Replay and LexBench-WebArena-Replay.
FROM debian:bookworm-slim@sha256:88200866dfff7ea7f5cbcb6ec7c8a701889efe6fe859fe64d6990e4b07ea4171

ARG TARGETARCH
ARG DEBIAN_MIRROR=http://deb.debian.org/debian
ARG DEBIAN_SECURITY_MIRROR=http://deb.debian.org/debian-security
ARG CLEARCOTE_RELEASE=v0.1.0-pre.27
ARG CLEARCOTE_VERSION=158.0.8127.107
ARG CLEARCOTE_AMD64_SHA256=bc9422798295d663460ad16b51fa8174f4515ef0ac495f12dc2b7e8df378f8f6

LABEL lex.webstone.debian-mirror="${DEBIAN_MIRROR}" \
      lex.webstone.debian-security-mirror="${DEBIAN_SECURITY_MIRROR}" \
      lex.webstone.clearcote-release="${CLEARCOTE_RELEASE}"

RUN resolved_arch="${TARGETARCH:-$(dpkg --print-architecture)}" \
    && if [ "$resolved_arch" != amd64 ]; then \
         echo "unsupported architecture=$resolved_arch; Clearcote ships Linux x64 only" >&2; exit 2; \
       fi \
    && sed -i \
        -e "s|http://deb.debian.org/debian-security|${DEBIAN_SECURITY_MIRROR}|g" \
        -e "s|http://deb.debian.org/debian|${DEBIAN_MIRROR}|g" \
        /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates curl fonts-liberation fonts-noto-cjk socat xz-utils \
        libasound2 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 libcairo2 libcups2 \
        libdbus-1-3 libdrm2 libexpat1 libgbm1 libglib2.0-0 libnspr4 libnss3 \
        libpango-1.0-0 libudev1 libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 \
        libxfixes3 libxkbcommon0 libxrandr2 \
    && asset="clearcote-${CLEARCOTE_VERSION}-linux-x64.tar.xz" \
    && curl --proto '=https' --tlsv1.2 -fsSL \
         "https://github.com/clearcotelabs/clearcote-browser/releases/download/${CLEARCOTE_RELEASE}/${asset}" \
         -o /tmp/clearcote.tar.xz \
    && printf '%s  %s\n' "$CLEARCOTE_AMD64_SHA256" /tmp/clearcote.tar.xz | sha256sum -c - \
    && mkdir -p /opt/clearcote \
    && tar -xJf /tmp/clearcote.tar.xz -C /opt/clearcote \
    && test -x /opt/clearcote/chrome \
    && ! ldd /opt/clearcote/chrome | grep 'not found' \
    && ln -s /opt/clearcote/chrome /usr/local/bin/clearcote \
    && rm -rf /tmp/clearcote.tar.xz /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 browser

COPY examples/trajectory_replay/public_webarena/docker/start-clearcote.sh /usr/local/bin/start-browser
RUN chmod 0755 /usr/local/bin/start-browser

USER browser
EXPOSE 9223
ENTRYPOINT ["/usr/local/bin/start-browser"]
