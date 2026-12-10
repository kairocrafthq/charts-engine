# The User Engine: market data API, screener client, the alert / paper / trading loops and the collector.
# User scripts run in the separate "jsworker" container; backtests in "backtester".
FROM python:3.15.2-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

# Reproducible (README.md "Verify the release and the images"): the base by its digest (Dependabot moves it to each rebuild of the
# official image, which carries Debian's security fixes), exact packages with their hashes, files dated
# SOURCE_DATE_EPOCH (the commit's time; also makes Python's .pyc files hash-based)
ARG SOURCE_DATE_EPOCH

WORKDIR /app
# Python packages: cryptography (stored secrets) and the collector's plugins, from the locks with their hashes
# (docker/engine-requirements.txt; engine-nodeps-requirements.txt: CCXT without its async dependencies, which have no
# wheels for this Python); binary wheels only; pip removed afterwards (not needed to run; its vendored libraries are
# older)
COPY docker/engine-requirements.txt docker/engine-nodeps-requirements.txt /tmp/req/
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/req/engine-nodeps-requirements.txt \
 && pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/req/engine-requirements.txt \
 && rm -rf /tmp/req && pip uninstall -y -q pip
# Access from other devices (roadmap 25.13, engine/access.py): Tailscale (Serve, tailnet only) and cloudflared, run by the engine
ARG TARGETARCH=amd64
ARG TAILSCALE_VERSION=1.106.4
ARG CLOUDFLARED_VERSION=2026.12.0
# their sha256 per architecture: a changed download fails the build (Tailscale publishes its sums next to the files)
RUN python3 - <<PY
import hashlib, io, tarfile, urllib.request, os
arch = "${TARGETARCH}"
SUMS = {
    "tailscale_${TAILSCALE_VERSION}_amd64.tgz": "b2ed0c7b6109669d690ceef57e9112a0fc24f45c5cafacdc2ae999a91d1050f1",
    "tailscale_${TAILSCALE_VERSION}_arm64.tgz": "60f9338104b1fef6cb1a9bfc2343ada46af245f31ec725851df267b8fa4d987d",
    "cloudflared-linux-amd64": "55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef",
    "cloudflared-linux-arm64": "113022beb797eb4bb1fa4a32f451aac7ea013dbfad1a55ee22b59c424bf2d373",
}
def get(url):
    data = urllib.request.urlopen(url).read()
    name = url.rsplit("/", 1)[1]
    if hashlib.sha256(data).hexdigest() != SUMS[name]:
        raise SystemExit(f"{name}: sha256 mismatch")
    return data
t = get(f"https://pkgs.tailscale.com/stable/tailscale_${TAILSCALE_VERSION}_{arch}.tgz")
with tarfile.open(fileobj=io.BytesIO(t)) as z:
    for m in z.getmembers():
        if os.path.basename(m.name) in ("tailscale", "tailscaled"):
            open("/usr/local/bin/" + os.path.basename(m.name), "wb").write(z.extractfile(m).read())
c = get(f"https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED_VERSION}/cloudflared-linux-{arch}")
open("/usr/local/bin/cloudflared", "wb").write(c)
for b in ("tailscale", "tailscaled", "cloudflared"):
    os.chmod("/usr/local/bin/" + b, 0o755)
PY
COPY package.json server.py LICENSE THIRD-PARTY-NOTICES.md ./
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
