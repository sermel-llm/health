# Разработка

## Запуск

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env       # HEALTH_COOKIE_SECURE=false для http-туннеля
mkdir -p data && .venv/bin/alembic upgrade head
export "$(grep -m1 '^CLAUDE_CODE_OAUTH_TOKEN=' .env)" && .venv/bin/uvicorn health.app:app --host 127.0.0.1 --port 8001
```

- Настройки `HEALTH_*` приложение читает из `.env` само. Оболочке передаётся только токен Claude (его читает `claude -p`). **Не подгружайте `.env` целиком** (`set -a; . ./.env`): значения с пробелами без кавычек оболочка примет за команды, а ошибки могут вывести личные данные.
- Порт 8001 (8000 занят DEV price-tracker). Открывать через `ssh -L 8001:localhost:8001 <сервер>`.

## Проверки

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q
```

- Тесты не трогают настоящую базу, `.env` разработчика, Claude и фоновые задачи (`tests/conftest.py`).
- Бланки в тестах — только выдуманные (`tests/samples.py`). Реальных документов в репозитории нет и быть не должно; `*.pdf`, `*.docx`, `data/`, временные файлы редакторов (`*.swp`) — в `.gitignore`.
- Перед коммитом смотрите `git status --short`: не добавляйте файлы вслепую (`git add -A` однажды захватил файл-замок nano от открытого `.env`).

## Печать отчёта «Для врача»

Как выглядит PDF, проверяется без браузера пользователя: временный экземпляр без входа только на локальном адресе и headless Chrome.

```bash
HEALTH_PASSWORD_HASH= HEALTH_WORKER_ENABLED=false HEALTH_LLM=off .venv/bin/uvicorn health.app:app --host 127.0.0.1 --port 8002 &
google-chrome --headless=new --no-pdf-header-footer --print-to-pdf=report.pdf "http://127.0.0.1:8002/report/view?days=30&groups=ОАК"
```

Страницы — `pypdfium2` → PNG. После проверки PDF удалить (в нём реальные значения), экземпляр остановить.

## Распознавание

- Наружу (Claude) — только таблица результатов: `labs/extract.py` (белый список), затем `labs/sensitive.py` (блокировка при находке).
- Новый бланк: смотреть только вырезанную таблицу (`extract` → `render`), не шапку. Для незнакомых бланков столбцы восстанавливаются по координатам слов (`column_lines`).
- Сравнение моделей: прогнать `sent_text` подтверждённых документов через другую модель и сверить с подтверждёнными результатами (так выбран Haiku: 57 документов, 0 расхождений).

### ПЭТ/КТ

- `petct.extract`: белый список — от `Описание` / `ПРОТОКОЛ ИССЛЕДОВАНИЯ ПЭТ/КТ` до END-маркеров; дата, глюкоза, цель — регулярками локально; затем `sensitive.find` по телу и цели.
- `parse_reply`: размер/SUV не из отправленного текста → `unverified`; оценка ответа не из текста отбрасывается.
- Связь очагов: `suggest` (основы слов, ≥0.6 среди очагов той же даты, иначе ≥0.4) — при показе проверки и при подтверждении; `choose_primary` — центр основной; `repair` при запуске; `merge`/`move` отказывают, если даты пересекаются.
- Новый формат протокола: смотреть только вырезанное тело (`extract(pages).body`), не шапку.

## Выпуск версии

Ветка → PR с зелёным CI (`checks` + `image`) → проба на DEV → «ок» владельца → squash-слияние → тег `vX.Y.Z` → на рабочем сервере:

```bash
cd ~/health && git fetch --tags && git checkout vX.Y.Z && docker compose up -d --build
```
