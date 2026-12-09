# The User Engine: market data API, screener client, the alert / paper / trading loops and the collector.
# User scripts run in the separate "jsworker" container; backtests in "backtester".
FROM python:3.15.2-slim

WORKDIR /app
# CCXT: the collector's CCXT source plugin (tier 2, engine/collector/plugins/ccxtsrc.py); its synchronous part only
# (the async dependencies, aiohttp / uvloop / zlib-ng, have no wheels for this Python and are not used)
RUN pip install --no-cache-dir --no-deps ccxt==4.5.97 \
 && pip install --no-cache-dir "requests>=2.32,<3" certifi "cryptography>=50,<51" typing_extensions
COPY package.json server.py ./
COPY engine ./engine
COPY static ./static
# mount point of the shared socket volume (owned by the worker's user, nobody)
RUN mkdir -p /run/jsrun && chown 65534:65534 /run/jsrun

ENV HOST=0.0.0.0 PORT=8080 PYTHONUNBUFFERED=1 JSRUN_SOCKET=/run/jsrun/jsrun.sock
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python3 -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/api/version', timeout=4)" || exit 1
CMD ["python3", "server.py"]
