"""Вход в интерфейс: один пользователь, пароль хранится argon2-хэшем в .env.

Защита:
- сессия в подписанной cookie (Secure, HttpOnly, SameSite=Lax);
- CSRF: браузер не отправляет cookie с SameSite=Lax в POST с чужого сайта, а запросы,
  у которых заголовок Origin указывает на другой сайт, отклоняются;
- не больше 5 неудачных попыток входа за 15 минут с одного IP.
"""

import secrets
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from health.settings import Settings, get_settings

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
# Страницы, доступные без входа
PUBLIC_PATHS = ("/health", "/login", "/static/", "/favicon.ico")

_hasher = PasswordHasher()
_failures: dict[str, deque[float]] = defaultdict(deque)
# Секрет на время жизни процесса, если в .env не задан (только для разработки)
_fallback_secret = secrets.token_urlsafe(32)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def check_password(password: str, settings: Settings | None = None) -> bool:
    settings = settings or get_settings()
    if settings.password_hash is None:
        return False
    try:
        return _hasher.verify(settings.password_hash.get_secret_value(), password)
    except (VerificationError, InvalidHashError):
        return False


def session_secret(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    return settings.secret_key.get_secret_value() if settings.secret_key else _fallback_secret


def login_required(settings: Settings | None = None) -> bool:
    """Нужен ли вход. В proxy-режиме вход проверяет общий прокси perkd.

    Пароль не задан: в разработке интерфейс открыт (с предупреждением),
    в рабочей версии (env=prod) — закрыт: лучше недоступный сервис, чем открытый.
    """
    settings = settings or get_settings()
    if settings.auth == "proxy":
        return False
    return settings.password_hash is not None or settings.env == "prod"


def misconfigured(settings: Settings | None = None) -> str | None:
    """Текст проблемы с настройкой входа или None."""
    settings = settings or get_settings()
    if settings.auth == "internal" and settings.password_hash is None:
        if settings.env == "prod":
            return "Вход не настроен: задайте HEALTH_PASSWORD_HASH (health hash-password)."
        return "Пароль не задан — интерфейс открыт без входа (допустимо только для разработки)."
    if settings.env == "prod" and settings.secret_key is None:
        return "Не задан HEALTH_SECRET_KEY: после перезапуска придётся входить заново."
    return None


# --- ограничение попыток ---


def too_many_failures(ip: str, now: float | None = None) -> bool:
    now = now or time.monotonic()
    attempts = _failures[ip]
    while attempts and attempts[0] < now - WINDOW_SECONDS:
        attempts.popleft()
    return len(attempts) >= MAX_FAILURES


def record_failure(ip: str, now: float | None = None) -> None:
    _failures[ip].append(now or time.monotonic())


def reset_failures(ip: str | None = None) -> None:
    if ip is None:
        _failures.clear()
    else:
        _failures.pop(ip, None)


def client_ip(request: Request) -> str:
    # За Caddy uvicorn с --proxy-headers подставляет настоящий IP из X-Forwarded-For
    return request.client.host if request.client else "unknown"


# --- проверки на каждый запрос ---


def _is_public(path: str) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in PUBLIC_PATHS)


def foreign_origin(request: Request) -> bool:
    """POST с другого сайта (Origin или Referer не совпадает с нашим адресом)."""
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source or source == "null":
        return False  # не все браузеры шлют Origin; от CSRF защищает SameSite=Lax
    return urlparse(source).netloc != request.headers.get("host", request.url.netloc)


async def guard(request: Request, call_next) -> Response:
    """Middleware: CSRF-проверка Origin и требование входа."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and foreign_origin(request):
        return PlainTextResponse("Запрос с другого сайта отклонён", status_code=403)
    path = request.url.path
    if not _is_public(path) and login_required() and not request.session.get("user"):
        target = "/login" if path == "/" else f"/login?next={path}"
        return RedirectResponse(target, status_code=303)
    return await call_next(request)
