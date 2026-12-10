# Backtester: Python backtest engine (numpy / numba / TA-Lib) for the screener and the strategy tester.
# Reached only by the engine on the internal compose network (no published port). Reads ClickHouse (SELECT only).
# Answers only calls carrying the engine's valid licence JWT (backtester/licence_gate.py).
FROM python:3.13.18-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# Reproducible (README.md "Verify the release and the images"): the base by its digest (Dependabot moves it to each rebuild of the
# official image, which carries Debian's security fixes), exact packages with their hashes, files dated
# SOURCE_DATE_EPOCH (the commit's time; also makes Python's .pyc files hash-based)
ARG SOURCE_DATE_EPOCH

WORKDIR /app
COPY backtester/requirements.txt LICENSE THIRD-PARTY-NOTICES.md ./
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt \
 && pip uninstall -y -q pip   # pip is not needed to run (its vendored libraries are older: Trivy)
COPY backtester ./
COPY engine/jwt.py ./licjwt.py
RUN useradd -r -u 10001 bt && mkdir -p /cache && chown bt /cache
USER bt
ENV PYTHONUNBUFFERED=1 BT_CACHE=/cache NUMBA_CACHE_DIR=/cache/numba PORT=8090
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=4)" || exit 1
CMD ["python3", "server.py"]
