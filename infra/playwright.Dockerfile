FROM mcr.microsoft.com/playwright/python:v1.60.0-noble

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY backend/pyproject.toml ./
COPY backend/app/ ./app/
RUN pip install . \
    && mkdir -p /app/data/artifacts \
    && chown -R pwuser:pwuser /app

USER pwuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD celery -A app.crawler.celery_app inspect ping --timeout=3 || exit 1
