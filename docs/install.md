# Установка

Инструкция для сервера, где уже работает инфраструктура [perkd](https://github.com/sermel-llm/perkd) (Caddy с HTTPS, сеть `web`). Подготовка сервера с нуля (пользователь, SSH-ключи, брандмауэр, Docker) — в [price-tracker/docs/install.md](https://github.com/sermel-llm/price-tracker/blob/main/docs/install.md), шаги 1–3.

Что получится: `https://health.<ваш домен>` со входом по паролю, распознаванием анализов через Claude и ночными зашифрованными копиями базы.

> **Медицинские данные.** Секреты и личные данные (пароль, токены, ключи, ваши ФИО для проверки) вводятся только в `.env` на сервере. Не отправляйте их в чаты, issues и коммиты.

## 1. DNS

У регистратора создайте **A-запись** `health` → IP сервера. Проверка: `dig +short health.example.com`.

## 2. Caddy

В `~/perkd/.env` добавьте строку `HEALTH_DOMAIN=health.example.com` (отдельной строкой). Блок в `Caddyfile` уже есть в репозитории perkd — `git pull`. Если ваш Caddyfile свой, добавьте:

```caddy
{$HEALTH_DOMAIN} {
	import common
	reverse_proxy health:8000
}
```

> Применяйте изменения `.env` командой `docker compose up -d`, а не `restart`: `restart` оставляет старые переменные, и при пустом `HEALTH_DOMAIN` Caddy не запустится вовсе — вместе с остальными модулями.

## 3. Модуль

```bash
cd ~ && git clone https://github.com/sermel-llm/health.git && cd health
git checkout vX.Y.Z            # последняя версия — в CHANGELOG.md
cp .env.example .env
docker compose build
```

Секреты — командами внутри образа (значения выводятся только вам в терминал):

```bash
docker compose run --rm --no-deps app health hash-password   # строку целиком — в .env
docker compose run --rm --no-deps app health secret-key      # → HEALTH_SECRET_KEY
docker compose run --rm --no-deps app health files-key       # → HEALTH_FILES_KEY
```

Заполните в `.env`:

| Переменная | Что |
|---|---|
| `HEALTH_ENV` | `prod` |
| `HEALTH_PASSWORD_HASH`, `HEALTH_SECRET_KEY`, `HEALTH_FILES_KEY` | из команд выше |
| `HEALTH_OWNER_NAMES` | ваши ФИО через запятую, все варианты написания, **в кавычках** |
| `CLAUDE_CODE_OAUTH_TOKEN` | токен `claude setup-token` (на своём компьютере; действует год) |
| `HEALTH_BACKUP_AGE_RECIPIENT` | публичный ключ age (шаг 4) |
| `HEALTH_BACKUP_GIT_REMOTE`, `HEALTH_BACKUP_SSH_KEY` | необязательно: приватный репозиторий для копий (шаг 4) |

## 4. Резервные копии

Каждую ночь (`HEALTH_BACKUP_TIME`, по умолчанию 03:30) база копируется в `data/backups/` и шифруется ключом age. В копию идёт только база: в ней нет ФИО, только показатели.

Ключ age создайте **на своём компьютере**, не на сервере:

```bash
age-keygen -o health-backup-key.txt
```

На Windows: `winget install FiloSottile.age` в **обычном** PowerShell (из-под администратора winget откажет: пакет ставится для пользователя), затем откройте PowerShell заново.

Нужен **классический** ключ: `Public key: age1…` — 62 символа. Если `age-keygen` выдал длинный ключ `age1pq…` (так делают age 1.3+), создайте ключ `age-keygen` из age v1.2.1. Строку `Public key: age1…` впишите в `HEALTH_BACKUP_AGE_RECIPIENT`. Сам файл `health-backup-key.txt` храните вне сервера (менеджер паролей, флешка): без него копию не расшифровать, а с ним — расшифрует любой.

### Копии в приватный GitHub-репозиторий (рекомендуется)

Иначе копии лежат на том же сервере, что и база. Копии уходят только зашифрованными — без `HEALTH_BACKUP_AGE_RECIPIENT` отправка запрещена.

1. Создайте **приватный** репозиторий, например `health-data` (можно с README).
2. На сервере — отдельный ключ только для этого репозитория:
   ```bash
   mkdir -p ~/health/data/.ssh && ssh-keygen -t ed25519 -N "" -C health-backup -f ~/health/data/.ssh/backup_key
   cat ~/health/data/.ssh/backup_key.pub
   ```
3. GitHub → репозиторий → Settings → Deploy keys → Add deploy key: вставьте публичный ключ, отметьте **Allow write access**.
4. В `.env`:
   ```
   HEALTH_BACKUP_GIT_REMOTE=git@github.com:<вы>/health-data.git
   HEALTH_BACKUP_SSH_KEY=/data/.ssh/backup_key
   ```
5. `docker compose up -d`, затем «Настройки» → «Сделать копию сейчас»: «Приватный git: да», в репозитории — файл `health.db.age` и коммит `backup …`. Коммит появляется, только если база изменилась.

## 5. Запуск и проверка

```bash
docker compose up -d
docker compose logs -f app       # миграции и «Application startup complete», Ctrl+C
cd ~/perkd && docker compose up -d   # не restart: restart не перечитывает .env
curl -s https://health.example.com/health    # {"status":"ok","version":"…"}
```

Откройте сайт, войдите, в «Настройках» проверьте: Claude «готов», ФИО «заданы», шифрование age «да». Нажмите «Сделать копию сейчас».
