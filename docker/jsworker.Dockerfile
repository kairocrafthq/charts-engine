# Indicator worker: runs user-written indicator code (ChartScript) for alerts.
# Started with network_mode: none, read-only root, no capabilities, as nobody (deploy/docker-compose.yml).
# Reached by the engine only through a Unix socket on the shared "jsrun" volume.
FROM node:26.13.1-slim

# the base image's Debian packages with their security fixes (Trivy: .github/workflows/security.yml)
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY package.json ./
COPY engine/jsworker.js engine/jsgate.js ./engine/
# the same JS the browser uses
COPY static/js ./static/js
RUN mkdir -p /run/jsrun && chown 65534:65534 /run/jsrun
# npm and corepack are not needed to run (npm's own libraries carry known vulnerabilities: Trivy)
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack

ENV JSRUN_SOCKET=/run/jsrun/jsrun.sock
USER 65534:65534
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s CMD ["node", "-e", "require('net').connect(process.env.JSRUN_SOCKET).on('connect', function () { this.destroy(); process.exit(0) }).on('error', () => process.exit(1))"]
CMD ["node", "engine/jsgate.js"]
