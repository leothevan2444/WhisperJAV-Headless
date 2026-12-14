FROM python:3.13-slim-bookworm AS base
RUN sed -i s,http:,https:,g /etc/apt/sources.list.d/debian.sources && apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 curl && rm -rf /var/lib/apt/lists/*
COPY docker/engine.sh /build/
FROM base AS cpu-engine
RUN sh /build/engine.sh cpu
FROM base AS cuda-engine
RUN sh /build/engine.sh cu128
FROM node:22-bookworm-slim AS ui
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ .
RUN npm run build

FROM base AS api
WORKDIR /app
COPY requirements.txt .
RUN python -m venv /api && /api/bin/pip install --no-cache-dir -r requirements.txt && mkdir -p /data /cache /models /media && chown 10001:10001 /data /cache
ENV PYTHONDONTWRITEBYTECODE=1 TMPDIR=/data HOME=/cache HEADLESS_CONFIG=/app/config/example.yaml
EXPOSE 8080
USER 10001:10001
CMD ["/api/bin/python","-m","backend.main"]

FROM api AS cuda
COPY --from=cuda-engine /engine /engine
COPY --from=cuda-engine /upstream /upstream
ENV LD_LIBRARY_PATH=/engine/lib/python3.13/site-packages/nvidia/cublas/lib:/engine/lib/python3.13/site-packages/nvidia/cudnn/lib:/engine/lib/python3.13/site-packages/nvidia/cuda_runtime/lib:/usr/local/nvidia/lib64
COPY --from=ui /web/dist web/dist
COPY config/example.yaml config/example.yaml
COPY backend backend
COPY docs/tasks.md docs/tasks.md

FROM api AS cpu
COPY --from=cpu-engine /engine /engine
COPY --from=cpu-engine /upstream /upstream
COPY --from=ui /web/dist web/dist
COPY config/example.yaml config/example.yaml
COPY backend backend
COPY docs/tasks.md docs/tasks.md
