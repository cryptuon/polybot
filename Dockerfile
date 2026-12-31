# =============================================================================
# PolyBot Dockerfile
# Multi-stage build for optimized production image
# =============================================================================

# -----------------------------------------------------------------------------
# Stage 1: Build frontend (if exists)
# -----------------------------------------------------------------------------
FROM node:26-alpine AS frontend-builder

WORKDIR /app/frontend

# Check if frontend exists and build
COPY frontend/package*.json ./
RUN if [ -f package.json ]; then npm ci --no-audit; fi

COPY frontend/ ./
RUN if [ -f package.json ]; then npm run build; else mkdir -p dist; fi

# -----------------------------------------------------------------------------
# Stage 2: Build Python dependencies
# -----------------------------------------------------------------------------
FROM python:3.13-slim AS python-builder

WORKDIR /app

# Install uv for fast dependency installation
RUN pip install --no-cache-dir uv

# Copy project metadata and source (hatchling needs README and src to build)
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

# Bundle the dashboard into the package so it is served at /ui
COPY --from=frontend-builder /app/frontend/dist ./src/polybot/ui/dist/

# Install the project and its runtime dependencies into /app/.venv
RUN uv sync --frozen --no-dev --no-editable

# -----------------------------------------------------------------------------
# Stage 3: Production image
# -----------------------------------------------------------------------------
FROM python:3.13-slim AS production

# Install runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user for security
RUN useradd --create-home --shell /bin/bash polybot

WORKDIR /app

# Copy virtual environment from builder
COPY --from=python-builder /app/.venv /app/.venv

# Copy runtime configuration (market mappings)
COPY config/ ./config/

# Create data directories with proper permissions
RUN mkdir -p /app/data /app/logs /app/backups && \
    chown -R polybot:polybot /app

# Set environment variables
# API_HOST=0.0.0.0 is needed inside the container, so `polybot api` refuses to
# start unless API authentication is on: pass AUTH_API_KEYS_HASH (or
# AUTH_JWT_SECRET) at run time. See .env.example.
ENV PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    SQLITE_PATH=/app/data/polybot.db \
    DUCKDB_PATH=/app/data/analytics.duckdb \
    STRATEGY_LOGS_PATH=/app/data/strategy_logs.duckdb \
    LOG_FORMAT=json \
    LOG_LEVEL=INFO \
    API_HOST=0.0.0.0 \
    API_PORT=8000

# Expose API port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -f http://localhost:8000/health/live || exit 1

# Switch to non-root user
USER polybot

# Default command - start API server
CMD ["polybot", "api"]
