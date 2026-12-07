
FROM python:3.12-slim

ARG APP_VERSION=0.3.0
ARG GIT_SHA=unknown
ARG BUILD_DATE=unknown

ENV APP_VERSION=${APP_VERSION} \
    GIT_SHA=${GIT_SHA} \
    BUILD_DATE=${BUILD_DATE} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml constraints.txt ./
COPY app ./app

RUN pip install --no-cache-dir --constraint constraints.txt .

COPY alembic ./alembic
COPY alembic.ini ./alembic.ini

RUN groupadd --system --gid 10001 reconcileiq \
    && useradd --system --uid 10001 --gid reconcileiq reconcileiq \
    && mkdir -p /var/lib/reconcileiq/imports \
    && chown -R reconcileiq:reconcileiq /app /var/lib/reconcileiq

USER reconcileiq

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
