# health

**health** — сфера «Здоровье» в [perkd](https://github.com/sermel-llm/perkd), открытой персональной информационной системе по модели **«один пользователь = один VPS»**. Медицинские данные хранятся только на вашем сервере.

Сфера состоит из инструментов:

| Инструмент | Что делает | Статус |
|---|---|---|
| `lab-tracker` | анализы крови и мочи: загрузка PDF (ЕМИАС, частные лаборатории), распознавание, динамика, отчёт для врача; затем ПЭТ/КТ | в работе |
| `visit-tracker` | записи и посещения, календарь, напоминания | план |
| `sickleave-tracker` | больничные листы | план |
| `pill-tracker` | лекарства и их приём | план |
| `vitals-tracker` | дневник: давление, пульс, температура, вес | план |

> **Не медицинское изделие.** Сервис хранит и показывает ваши данные, отмечает значения вне референса лаборатории, но не ставит диагнозов и не даёт советов. Решения о лечении принимает врач.

## Состояние

Версия **0.1.0** — каркас: вход по паролю, страница `/health`, стиль perkd, Docker, CI. Анализы появятся в 0.2.0. История изменений — в [CHANGELOG.md](CHANGELOG.md).

## Приватность

- Данные живут в `/data` на вашем сервере (SQLite), наружу ничего не отправляется.
- Распознавание через Claude (с 0.2.0) получает только таблицу результатов, без шапки документа (ФИО, полис, адрес, паспорт).
- В этом репозитории нет и не будет реальных медицинских документов: тесты работают на выдуманных данных.

## Разработка

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # для http-туннеля: HEALTH_COOKIE_SECURE=false
mkdir -p data && alembic upgrade head
uvicorn health.app:app --port 8000
ruff check . && ruff format --check . && pytest -q
```

## Установка на сервер

Нужны VPS с Docker, поддомен с A-записью на сервер и запущенная инфраструктура [perkd](https://github.com/sermel-llm/perkd) (Caddy с HTTPS и сеть `web`).

```bash
git clone https://github.com/sermel-llm/health.git && cd health
cp .env.example .env
docker compose run --rm app health hash-password   # строку — в .env
docker compose run --rm app health secret-key      # строку — в .env
docker compose up -d --build
```

Блок для `Caddyfile` в perkd:

```caddy
{$HEALTH_DOMAIN} {
	import common
	reverse_proxy health:8000
}
```

## Лицензия

[GNU AGPL-3.0](LICENSE)
