# The User Engine: market data API, screener client, the alert / paper / trading loops and the collector.
# User scripts run in the separate "jsworker" container; backtests in "backtester".
FROM python:3.15.2-slim

# the base image's Debian packages with their security fixes (Trivy: .github/workflows/security.yml)
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Python packages of the collector's plugins (the engine itself uses only the standard library): listed in
# docker/engine-requirements.txt and engine-nodeps-requirements.txt (CCXT without its async dependencies, which have no wheels
# for this Python); binary wheels only; pip removed afterwards (not needed to run; its vendored libraries are older)
COPY docker/engine-requirements.txt docker/engine-nodeps-requirements.txt /tmp/req/
RUN pip install --no-cache-dir --no-deps -r /tmp/req/engine-nodeps-requirements.txt \
 && pip install --no-cache-dir --only-binary=:all: -r /tmp/req/engine-requirements.txt \
 && rm -rf /tmp/req && pip uninstall -y -q pip
# Access from other devices (roadmap 25.13, engine/access.py): Tailscale (Funnel) and cloudflared, run by the engine
ARG TARGETARCH=amd64
ARG TAILSCALE_VERSION=1.106.4
ARG CLOUDFLARED_VERSION=2026.12.0
RUN python3 - <<PY
import io, tarfile, urllib.request, os
arch = "${TARGETARCH}"
t = urllib.request.urlopen(f"https://pkgs.tailscale.com/stable/tailscale_${TAILSCALE_VERSION}_{arch}.tgz").read()
with tarfile.open(fileobj=io.BytesIO(t)) as z:
    for m in z.getmembers():
        if os.path.basename(m.name) in ("tailscale", "tailscaled"):
            open("/usr/local/bin/" + os.path.basename(m.name), "wb").write(z.extractfile(m).read())
c = urllib.request.urlopen(f"https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED_VERSION}/cloudflared-linux-{arch}").read()
open("/usr/local/bin/cloudflared", "wb").write(c)
for b in ("tailscale", "tailscaled", "cloudflared"):
    os.chmod("/usr/local/bin/" + b, 0o755)
PY
COPY package.json server.py ./
COPY engine ./engine
COPY static ./static
# mount point of the shared socket volume (owned by the worker's user, nobody)
RUN mkdir -p /run/jsrun && chown 65534:65534 /run/jsrun
# runs unprivileged: user engine (10001), in group nogroup (65534) for the script worker's socket (0660 nobody:nogroup);
# it writes only to /data (its volume) and /tmp, so the container can run read-only with no capabilities
RUN groupadd -g 10001 engine && useradd -r -u 10001 -g engine -G nogroup -M -d /tmp -s /usr/sbin/nologin engine \
 && mkdir -p /data && chown engine:engine /data

ENV HOST=0.0.0.0 PORT=8080 ENGINE_DATA_DIR=/data PYTHONUNBUFFERED=1 JSRUN_SOCKET=/run/jsrun/jsrun.sock HOME=/tmp XDG_CACHE_HOME=/tmp/cache \
    PYTHONDONTWRITEBYTECODE=1
USER engine
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python3 -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/api/version', timeout=4)" || exit 1
CMD ["python3", "server.py"]
