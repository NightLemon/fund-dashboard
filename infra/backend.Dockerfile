FROM node:20-slim AS frontend-builder
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci
COPY frontend/ ./
ENV VITE_BASE_PATH=/
RUN npm run build

FROM python:3.12-slim
WORKDIR /app

COPY backend/pyproject.toml ./
COPY backend/app/ ./app/
COPY backend/alembic.ini ./alembic.ini
COPY backend/alembic/ ./alembic/
RUN pip install --no-cache-dir . \
    && addgroup --gid 1000 app \
    && adduser --uid 1000 --gid 1000 --disabled-password --gecos "" --home /app app \
    && mkdir -p /app/data/artifacts \
    && chown -R app:app /app
COPY --from=frontend-builder /frontend/dist/ ./static/

ENV TZ=Asia/Shanghai
EXPOSE 8000

USER app

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
