# Изменения

Формат — [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), версии — [SemVer](https://semver.org/lang/ru/).

## [0.1.0] — 2026-12-14

### Добавлено
- Каркас сферы `health` по образцу price-tracker: FastAPI, Jinja, SQLite + Alembic.
- Вход по паролю (argon2, ограничение попыток, защита от запросов с чужих сайтов), режимы `HEALTH_AUTH=internal|proxy`.
- `GET /health` с версией.
- Страницы «Сводка» (пустое состояние) и «Настройки» (версия, режим, схема базы).
- Стиль perkd: копия `perkd.css`, шрифты Geist, иконки Lucide, иконка perkd.
- Docker-образ (миграции и копия базы при старте), `docker-compose.yml` для сети `web`.
- CI: `checks` (ruff + pytest) и `image` (сборка образа и проверка запуска).
