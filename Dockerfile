# syntax=docker/dockerfile:1

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LANG=C.UTF-8

WORKDIR /app

ARG RYOTAOS_VERSION=0.1.0
LABEL org.opencontainers.image.title="RyotaOS" \
      org.opencontainers.image.description="Personal Operating System" \
      org.opencontainers.image.version="${RYOTAOS_VERSION}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY core ./core
COPY ryotaos ./ryotaos
COPY agents ./agents
COPY services ./services
COPY skills ./skills
COPY config ./config

ENTRYPOINT ["python", "-m", "ryotaos"]
CMD ["--help"]

FROM base AS test

RUN python -m pip install --no-cache-dir "pytest>=8" "ruff>=0.6"
COPY Dockerfile ./
COPY .github ./.github
COPY tests ./tests
RUN ruff check . && pytest

FROM base AS runtime

ENV RYOTAOS_DATA_ROOT=/data \
    RYOTAOS_DATABASE=/data/jobs.db \
    RYOTAOS_LOG_FILE=/logs/ryotaos.log \
    RYOTAOS_COURSES_FILE=/app/config/courses.json

RUN groupadd --system --gid 10001 ryotaos \
    && useradd --system --uid 10001 --gid ryotaos --create-home --home-dir /home/ryotaos ryotaos \
    && mkdir -p /data /logs \
    && chown ryotaos:ryotaos /data /logs

USER ryotaos
