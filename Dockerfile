FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HEALTH_DATABASE_PATH=/data/health.db

RUN apt-get update \
    && apt-get install -y --no-install-recommends sqlite3 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.lock .
RUN pip install -r requirements.lock

COPY pyproject.toml alembic.ini ./
COPY health ./health
COPY migrations ./migrations
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN pip install --no-deps . \
    && chmod 755 /usr/local/bin/entrypoint.sh \
    && groupadd --system --gid 1000 app \
    && useradd --system --uid 1000 --gid 1000 --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /data/backups \
    && chown -R app:app /data

# Запуск от root только на мгновение: entrypoint выдаёт права на /data
# (папку на сервере Docker мог создать от root) и сразу переключается на app
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fs http://localhost:8000/health || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
