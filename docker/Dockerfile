# Multi-stage reproducible Dockerfile for Depot (Linux production container).
# Supports read-only mounted asset libraries and remote LAN AI inference endpoints.
# No GPU is required inside the Depot container.

FROM node:20-alpine AS frontend-build
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime

ARG DEPOT_UID=1000
ARG DEPOT_GID=1000

LABEL org.opencontainers.image.title="Depot" \
      org.opencontainers.image.description="Read-only universal creative-asset catalog for humans and authorized agents" \
      org.opencontainers.image.source="https://github.com/logan-smith/Depot"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEPOT_HOST=0.0.0.0 \
    DEPOT_PORT=8000 \
    DEPOT_DATA_DIR=/data

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg \
      p7zip-full \
      libjpeg62-turbo \
      libwebp7 \
      libfreetype6 \
      zlib1g \
      ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY --from=frontend-build /app/frontend/dist ./frontend/dist
COPY docker/entrypoint.sh ./docker/entrypoint.sh

RUN sed -i 's/\r$//' /app/docker/entrypoint.sh \
    && chmod 0755 /app/docker/entrypoint.sh \
    && groupadd --gid "${DEPOT_GID}" depot \
    && useradd --uid "${DEPOT_UID}" --gid "${DEPOT_GID}" --create-home --shell /usr/sbin/nologin depot \
    && mkdir -p /data/thumbnails /data/archive_cache /data/logs /assets \
    && chown -R depot:depot /app /data

USER depot
WORKDIR /app/backend

EXPOSE 8000
VOLUME ["/data"]
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; port = os.environ.get('DEPOT_PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=4).read()"

ENTRYPOINT ["/app/docker/entrypoint.sh"]
