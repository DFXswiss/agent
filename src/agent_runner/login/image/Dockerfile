# The image of the login containers of the central executor's Linux host (LOGIN_SANDBOX=container,
# agent_runner.login.container; ADR-538 section 2). Built on that host, never pulled by the runner:
#   docker build --build-arg PLAYWRIGHT_VERSION=<version of the login extra's playwright> src/agent_runner/login/image
# Its ID (docker image inspect --format '{{.Id}}') is LOGIN_CONTAINER_IMAGE. The runner refuses an image whose label
# agent.login.playwright is not its own Playwright version, so the browser server always speaks its client's protocol.
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e

ARG PLAYWRIGHT_VERSION
RUN test -n "${PLAYWRIGHT_VERSION}" \
    && apt-get update \
    && apt-get install -y --no-install-recommends socat tini x11vnc xvfb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/login
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/login/browsers
RUN npm install --omit=dev --no-audit --no-fund --no-save "playwright-core@${PLAYWRIGHT_VERSION}" \
    && node node_modules/playwright-core/cli.js install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* /root/.npm

COPY --chmod=0555 entrypoint.sh /opt/login/entrypoint.sh
COPY --chmod=0555 vnc.sh /opt/login/vnc.sh
COPY --chmod=0444 server.js /opt/login/server.js
RUN groupadd --gid 65532 login && useradd --uid 65532 --gid 65532 --no-create-home --home-dir /tmp login

LABEL agent.login.playwright="${PLAYWRIGHT_VERSION}"
# the browser runs with a window on the container's own Xvfb (server.js); the runner refuses an image without it
LABEL agent.login.screen="window"
# vnc.sh serves that screen to the person who takes a check for humans over (ADR-106 section 2); without this label the
# runner offers no screen, and the picture with clicks stays the way
LABEL agent.login.vnc="x11vnc"
ENV HOME=/tmp
USER 65532:65532
ENTRYPOINT ["/usr/bin/tini", "--", "/opt/login/entrypoint.sh"]
