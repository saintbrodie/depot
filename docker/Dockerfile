# Multi-stage Dockerfile for Depot (optional containerized deployment).
# Note: On Windows servers accessing SMB/UNC shares, native Windows execution is recommended.

FROM node:20-alpine AS frontend-build
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends p7zip-full && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/ ./backend/
COPY --from=frontend-build /app/frontend/dist ./frontend/dist

ENV DEPOT_HOST=0.0.0.0 \
    DEPOT_PORT=8000 \
    DEPOT_DATA_DIR=/data

EXPOSE 8000
VOLUME ["/data"]
WORKDIR /app/backend
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
