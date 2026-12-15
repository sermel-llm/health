#!/bin/sh
# Запуск контейнера: копия БД → миграции → веб-сервер.
# Если передана команда (`docker compose run --rm app health hash-password`) — выполнить её
# от пользователя app, без копии, миграций и сервера.
set -eu

if [ "$(id -u)" = "0" ]; then
    # От root: права на данные → перезапуск этого же скрипта от пользователя app
    mkdir -p /data/backups /data/claude /data/files
    chown -R app:app /data
    exec setpriv --reuid=app --regid=app --init-groups "$0" "$@"
fi

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

DB=/data/health.db
BACKUPS=/data/backups
KEEP=5

mkdir -p "$BACKUPS"

if [ -f "$DB" ]; then
    # Копия перед миграциями: откат на прежнюю версию = прежний образ + эта копия
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    sqlite3 "$DB" ".backup '$BACKUPS/pre-start-$stamp.db'"
    echo "entrypoint: копия БД — $BACKUPS/pre-start-$stamp.db"
    # Храним только $KEEP последних копий (имена с датой сортируются по времени)
    ls -1 "$BACKUPS"/pre-start-*.db | sort -r | tail -n +$((KEEP + 1)) | while read -r old; do
        rm -f -- "$old"
    done
fi

alembic upgrade head

# --proxy-headers: настоящий IP посетителя из заголовков Caddy (нужен для лимита попыток входа)
exec uvicorn health.app:app --host 0.0.0.0 --port 8000 \
    --proxy-headers --forwarded-allow-ips='*'
