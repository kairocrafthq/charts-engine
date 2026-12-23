# ML service of the User Engine (roadmap 43): the backtester's code and libraries plus the training service (ml/).
# Its own image so the backtester stays small: only engines that turn on the "ml" compose profile pull it.
# Reached only by the engine on the internal compose network (no published port); answers only the engine's licence.
FROM python:3.13.18-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ARG SOURCE_DATE_EPOCH

WORKDIR /app
COPY backtester/requirements.txt backtester/requirements-ml.txt LICENSE THIRD-PARTY-NOTICES.md ./
# two steps: the backtester's packages from PyPI exactly as in its image, then PyTorch's CPU build from its index
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt \
 && pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-ml.txt \
 && pip uninstall -y -q pip
COPY backtester ./
COPY engine/jwt.py ./licjwt.py
RUN useradd -r -u 10001 bt && mkdir -p /cache /data/models && chown bt /cache /data/models
USER bt
ENV PYTHONUNBUFFERED=1 BT_CACHE=/cache NUMBA_CACHE_DIR=/cache/numba PORT=8091 MODELS_DIR=/data/models ML_THREADS=2
EXPOSE 8091
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8091/health', timeout=4)" || exit 1
CMD ["python3", "-m", "ml.server"]
