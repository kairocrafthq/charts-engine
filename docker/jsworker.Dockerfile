# Indicator worker: runs user-written indicator code (ChartScript) for alerts.
# Started with network_mode: none, read-only root, no capabilities, as nobody (deploy/docker-compose.yml).
# Reached by the engine only through a Unix socket on the shared "jsrun" volume.
FROM node:26.15.0-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818

# Reproducible (README.md "Verify the release and the images"): the base by its digest (Dependabot moves it to each rebuild of the
# official image, which carries Debian's security fixes), files dated
# SOURCE_DATE_EPOCH (the commit's time)
ARG SOURCE_DATE_EPOCH

WORKDIR /app
COPY package.json LICENSE THIRD-PARTY-NOTICES.md ./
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
