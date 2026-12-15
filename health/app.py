"""Веб-приложение perkd/health."""

import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from health import __version__, auth
from health.db import SessionLocal
from health.settings import get_settings

BASE_DIR = Path(__file__).parent
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="perkd/health")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
# Порядок важен: добавленный позже middleware — внешний. Сессия должна быть готова до guard.
app.middleware("http")(auth.guard)
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.session_secret(),
    session_cookie="health_session",
    max_age=30 * 24 * 3600,  # 30 дней
    same_site="lax",
    https_only=get_settings().cookie_secure,
)


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def icon(name: str, cls: str = "") -> Markup:
    """Иконка Lucide из спрайта /static/icons.svg."""
    return Markup(
        f'<svg class="icon {escape(cls)}" aria-hidden="true">'
        f'<use href="/static/icons.svg#{escape(name)}"></use></svg>'
    )


templates.env.globals.update(
    icon=icon,
    app_version=__version__,
    auth_warning=auth.misconfigured,
    login_required=auth.login_required,
)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """Браузеры ищут иконку в корне сайта."""
    return FileResponse(BASE_DIR / "static" / "favicon.ico")


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    # Цифры появятся вместе с анализами (0.2.0–0.3.0); пока — пустое состояние
    stats = [
        ("Анализов за 30 дней", "—", "загрузка появится в 0.2.0"),
        ("Вне нормы в последних", "—", "по референсу лаборатории"),
        ("Ждут проверки", "—", "распознанные, но не подтверждённые"),
        ("Под наблюдением", "—", "отмеченные показатели"),
    ]
    return templates.TemplateResponse(request, "index.html", {"stats": stats})


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, session: SessionDep):
    settings = get_settings()
    revision = session.execute(text("SELECT version_num FROM alembic_version")).scalar()
    context = {
        "auth_mode": settings.auth,
        "env": settings.env,
        "timezone": settings.timezone,
        "db_revision": revision,
    }
    return templates.TemplateResponse(request, "settings.html", context)


def safe_next(target: str) -> str:
    """Куда вернуться после входа: только свои страницы (не //evil.com и не https://...)."""
    return target if target.startswith("/") and not target.startswith("//") else "/"


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    return templates.TemplateResponse(request, "login.html", {"next": safe_next(next)})


@app.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "/",
):
    ip = auth.client_ip(request)
    context = {"next": safe_next(next)}
    if auth.too_many_failures(ip):
        context["error"] = "Слишком много неудачных попыток. Подождите 15 минут."
        return templates.TemplateResponse(request, "login.html", context, status_code=429)
    if not auth.check_password(password):
        auth.record_failure(ip)
        context["error"] = "Неверный пароль."
        return templates.TemplateResponse(request, "login.html", context, status_code=401)
    auth.reset_failures(ip)
    request.session.clear()  # новая сессия после входа
    request.session["user"] = "owner"
    return RedirectResponse(safe_next(next), status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
