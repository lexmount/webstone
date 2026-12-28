FROM python:3.11-slim-trixie@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d AS releases
WORKDIR /build
COPY src/harness/benchmarks/data.py src/harness/benchmarks/data-lock.json harness/benchmarks/
COPY src/harness/web_fetch/data/markdown-cli.json deploy/web-fetch/install.py ./
RUN python install.py

FROM python:3.11-slim-trixie@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d AS runtime
WORKDIR /opt/webstone
RUN test "$(dpkg --print-architecture)" = amd64 \
    && sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -qq update && apt-get -qq install -y --no-install-recommends \
       procps fonts-liberation libfontconfig1 libnss3 libatk-bridge2.0-0 libgbm1 libasound2t64 \
       libxcomposite1 libxdamage1 libxrandr2 libxfixes3 libxkbcommon0 libcups2t64 \
       libpango-1.0-0 libcairo2 libdbus-1-3 libexpat1 libatomic1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.7.8
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS converter
WORKDIR /opt/webstone
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund

FROM ghcr.io/cloudflare/kitesurf:2026.12.7@sha256:b2a84c75d78db6bcae09bb9353ac0cf707077fc2fb1b6c2e4307dbb0b60cef40 AS kitesurf

FROM runtime
COPY --from=converter /usr/local/bin/node /usr/local/bin/
COPY --from=converter /opt/webstone/node_modules node_modules
COPY --from=kitesurf /opt/kitesurf /opt/kitesurf
COPY --from=kitesurf /usr/local/bin/workerd /usr/local/bin/
COPY README.md LICENSE NOTICE THIRD_PARTY.md setup.py ./
COPY --from=releases /engines /opt/engines
COPY --from=releases /inputs /inputs
ENV WEBSTONE_DATA_HOME=/opt/webstone-data \
    PATH="/opt/webstone/.venv/bin:/opt/engines:${PATH}" \
    KITESURF_VERSION=2026.12.7 KITESURF_NATIVE_EVAL=1 KITESURF_HOST=127.0.0.1 KITESURF_PORT=18787 \
    WEBSTONE_CHROMIUM_SANDBOX=container HOME=/tmp PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
COPY src src
RUN uv sync --frozen --no-dev
COPY configs/providers.webfetch-local.json configs/
RUN uv run --frozen --no-sync python -c "from pathlib import Path; from harness.web_fetch.reference_inputs import import_inputs; import_inputs(Path('/inputs/source-inputs.json'), Path('/inputs'))"
COPY deploy/web-fetch/job.py ./
ARG WEBSTONE_COMMIT
RUN test "${#WEBSTONE_COMMIT}" = 40
LABEL org.opencontainers.image.revision=$WEBSTONE_COMMIT
ENV WEBSTONE_COMMIT=$WEBSTONE_COMMIT
USER 10001
ENTRYPOINT ["/opt/webstone/.venv/bin/python", "/opt/webstone/job.py"]
CMD ["plan"]
