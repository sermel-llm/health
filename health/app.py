"""Веб-приложение perkd/health."""

import json
import logging
import re
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

from health import __version__, auth, backup, export_io, petct, scheduler, storage
from health.db import SessionLocal
from health.labs import dictionary, pipeline
from health.labs import report as labreport
from health.labs import series as labseries
from health.labs.extract import page_count, page_png
from health.labs.llm import calls_today, get_backend
from health.models import DocStatus, Document, Focus, Panel, Parameter, Study, utcnow
from health.settings import get_settings

BASE_DIR = Path(__file__).parent
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def start_queue() -> None:
    """Распознать загруженное в фоне (в тестах выключено настройкой worker_enabled)."""
    pipeline.start_worker(SessionLocal, get_backend)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with SessionLocal() as session:
        dictionary.sync_dictionary(session)
        dictionary.rematch_auto(session)
        petct.repair(session)
        pipeline.requeue_stuck(session)
    start_queue()
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="perkd/health", lifespan=lifespan)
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


def get_session(request: Request) -> Iterator[Session]:
    with SessionLocal() as session:
        request.state.db = session  # для счётчика «Проверка» в меню
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def icon(name: str, cls: str = "") -> Markup:
    """Иконка Lucide из спрайта /static/icons.svg."""
    return Markup(
        f'<svg class="icon {escape(cls)}" aria-hidden="true">'
        f'<use href="/static/icons.svg#{escape(name)}"></use></svg>'
    )


STATUS_LABELS = {
    DocStatus.QUEUED: ("в очереди", ""),
    DocStatus.PROCESSING: ("распознаётся", "ai"),
    DocStatus.REVIEW: ("ждёт проверки", "warn"),
    DocStatus.BLOCKED: ("не отправлен", "err"),
    DocStatus.ERROR: ("ошибка", "err"),
    DocStatus.CONFIRMED: ("подтверждён", "ok"),
}


def review_count(request: Request) -> int:
    """Сколько документов ждут действий; на страницах без базы (вход) — 0."""
    session = getattr(request.state, "db", None)
    if session is None:
        return 0
    return session.scalar(
        select(func.count(Document.id)).where(
            Document.status.in_([DocStatus.REVIEW, DocStatus.BLOCKED, DocStatus.ERROR])
        )
    )


def fmt_date(value) -> str:
    return value.strftime("%d.%m.%Y") if value else "—"


templates.env.filters["date"] = fmt_date
_DECIMAL = re.compile(r"^([<>≤≥]?\s*-?\d+)\.(\d+)$")
# единицы с бланков, которые не помещаются в строку таблицы
_UNITS = {
    "количество/мкл": "/мкл",
    "количество в п/зр": "в п/зр",
    "нормализованное отношение": "",
    "единицы ph": "",
}


def fmt_num(value) -> str:
    """Число с бланка — с десятичной запятой (4.20 → 4,20); текст как есть."""
    text = "" if value is None else str(value).strip()
    return _DECIMAL.sub(r"\1,\2", text)


def fmt_unit(unit) -> str:
    return _UNITS.get((unit or "").strip().lower(), unit or "")


templates.env.filters["num"] = fmt_num
templates.env.filters["unit"] = fmt_unit
templates.env.filters["ref"] = lambda text: re.sub(r"(\d)\.(\d)", r"\1,\2", text) if text else text
templates.env.filters["short_date"] = lambda d: d.strftime("%d.%m.%y") if d else "—"
templates.env.globals.update(
    icon=icon,
    app_version=__version__,
    auth_warning=auth.misconfigured,
    login_required=auth.login_required,
    status_labels=STATUS_LABELS,
    template_labels=pipeline.TEMPLATE_LABELS,
    review_count=review_count,
)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """Браузеры ищут иконку в корне сайта."""
    return FileResponse(BASE_DIR / "static" / "favicon.ico")


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/", response_class=HTMLResponse)
def index(request: Request, session: SessionDep):
    since = (utcnow() - timedelta(days=30)).date()
    confirmed = Document.status == DocStatus.CONFIRMED
    recent = session.scalar(
        select(func.count(Panel.id)).join(Document).where(confirmed, Panel.taken_on >= since)
    )
    out_of_range = labseries.out_of_range_since(session, since)
    waiting = session.scalar(
        select(func.count(Document.id)).where(
            Document.status.in_([DocStatus.QUEUED, DocStatus.PROCESSING, DocStatus.REVIEW])
        )
    )
    watched = session.scalar(select(func.count(Parameter.id)).where(Parameter.watched))
    stats = [
        ("Исследований за 30 дней", recent, "по дате взятия"),
        ("Вне нормы за 30 дней", out_of_range, "по референсу лаборатории"),
        ("Ждут проверки", waiting, "загружены, но не подтверждены"),
        ("Под наблюдением", watched, "отмеченные показатели"),
    ]
    alerts = labseries.attention(session)
    context = {
        "stats": stats,
        "alerts": alerts[:20],
        "alerts_total": len(alerts),
        "watched": labseries.watched(session),
    }
    return templates.TemplateResponse(request, "index.html", context)


# --- lab-tracker: динамика ---

PERIODS = {
    "3m": ("3 месяца", 92),
    "6m": ("6 месяцев", 183),
    "1y": ("год", 366),
    "all": ("всё", None),
}


@app.get("/labs", response_class=HTMLResponse)
def labs_page(request: Request, session: SessionDep, period: str = "6m"):
    period = period if period in PERIODS else "6m"
    days = PERIODS[period][1]
    since = (utcnow() - timedelta(days=days)).date() if days else None
    m = labseries.matrix(session, since=since, limit=40)
    context = {"m": m, "period": period, "periods": PERIODS}
    return templates.TemplateResponse(request, "labs.html", context)


def _parameter(session: Session, code: str) -> Parameter:
    param = session.scalar(select(Parameter).where(Parameter.code == code))
    if param is None:
        raise HTTPException(404, "Показатель не найден")
    return param


# --- lab-tracker: отчёт «Для врача» ---

REPORT_PRESETS = {"30": "30 дней", "92": "3 месяца", "183": "6 месяцев", "366": "год"}


def _parse_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@app.get("/report", response_class=HTMLResponse)
def report_form(request: Request, session: SessionDep):
    today = utcnow().date()
    context = {
        "groups": labreport.available_groups(session),
        "has_petct": bool(petct.dynamics(session).studies),
        "presets": REPORT_PRESETS,
        "today": today.isoformat(),
        "default_start": (today - timedelta(days=30)).isoformat(),
    }
    return templates.TemplateResponse(request, "report_form.html", context)


@app.get("/report/view", response_class=HTMLResponse)
def report_view(
    request: Request,
    session: SessionDep,
    start: str | None = None,
    end: str | None = None,
    days: str | None = None,
    groups: Annotated[list[str] | None, Query()] = None,
    only_flagged: bool = False,
    watched: bool = False,
    petct_: Annotated[bool, Query(alias="petct")] = False,
):
    today = utcnow().date()
    end_d = _parse_date(end) or today
    if days and days.isdigit():
        start_d = end_d - timedelta(days=int(days))
    else:
        start_d = _parse_date(start) or end_d - timedelta(days=30)
    if start_d > end_d:
        start_d, end_d = end_d, start_d
    chosen = groups or labreport.available_groups(session)
    rep = labreport.build(session, start_d, end_d, chosen, only_flagged, watched)
    dyn = petct.dynamics(session, start_d, end_d) if petct_ else None
    context = {"r": rep, "dyn": dyn, "generated": today, "sparkline": labreport.sparkline}
    return templates.TemplateResponse(request, "report.html", context)


@app.get("/petct", response_class=HTMLResponse)
def petct_page(request: Request, session: SessionDep):
    context = {
        "dyn": petct.dynamics(session),
        "foci": session.scalars(select(Focus).order_by(Focus.position)).all(),
        "refused": request.query_params.get("refused") == "1",
    }
    return templates.TemplateResponse(request, "petct.html", context)


@app.post("/petct/merge")
def petct_merge(
    session: SessionDep, source: Annotated[int, Form()], target: Annotated[str, Form()] = ""
):
    if target.isdigit() and not petct.merge(session, source, int(target)):
        return RedirectResponse("/petct?refused=1", 303)
    return RedirectResponse("/petct", 303)


@app.post("/petct/move")
def petct_move(
    session: SessionDep,
    source: Annotated[int, Form()],
    taken_on: Annotated[str, Form()],
    target: Annotated[str, Form()] = "",
):
    try:
        day = date.fromisoformat(taken_on)
    except ValueError:
        return RedirectResponse("/petct", 303)
    if target.isdigit() and not petct.move(session, source, day, int(target)):
        return RedirectResponse("/petct?refused=1", 303)
    return RedirectResponse("/petct", 303)


@app.get("/labs/{code}", response_class=HTMLResponse)
def parameter_page(request: Request, session: SessionDep, code: str):
    param = _parameter(session, code)
    s = labseries.series_for(session, param)
    numeric = s.numeric
    ref = s.main_ref
    chart = {
        "labels": [p.taken_on.strftime("%d.%m.%y") if p.taken_on else "—" for p in numeric],
        "values": [p.value for p in numeric],
        "low": [ref.low if ref else p.result.ref_low for p in numeric],
        "high": [ref.high if ref else p.result.ref_high for p in numeric],
        "flags": [s.flag_of(p) for p in numeric],
    }
    vals = [p.value for p in numeric]
    change = None
    if len(vals) >= 2 and vals[-2]:
        change = (vals[-1] - vals[-2]) / abs(vals[-2]) * 100
    context = {
        "param": param,
        "series": s,
        "chart": chart,
        "reasons": labseries.reasons(s),
        "main_ref": ref,
        "stat_min": min(vals) if vals else None,
        "stat_max": max(vals) if vals else None,
        "change": change,
        "default_change": labseries.DEFAULT_CHANGE,
        "other_units": len(numeric) < len([p for p in s.points if p.value is not None]),
    }
    return templates.TemplateResponse(request, "parameter.html", context)


@app.post("/labs/{code}/watch")
def parameter_watch(session: SessionDep, code: str):
    param = _parameter(session, code)
    param.watched = not param.watched
    session.commit()
    return RedirectResponse(f"/labs/{code}", 303)


@app.post("/labs/{code}/threshold")
def parameter_threshold(session: SessionDep, code: str, threshold: Annotated[str, Form()] = ""):
    param = _parameter(session, code)
    try:
        value = float(threshold.replace(",", ".")) if threshold.strip() else None
    except ValueError:
        value = param.change_threshold
    param.change_threshold = value if value is None or 0 < value <= 1000 else param.change_threshold
    session.commit()
    return RedirectResponse(f"/labs/{code}", 303)


# --- lab-tracker: загрузка и проверка ---


@app.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request, session: SessionDep):
    return templates.TemplateResponse(request, "upload.html", {"report": None})


@app.post("/upload", response_class=HTMLResponse)
async def upload(request: Request, session: SessionDep, files: list[UploadFile]):
    report = []  # имя файла показываем только в ответе, в базе его нет
    for upload_file in files:
        data = await upload_file.read()
        name = upload_file.filename or "файл"
        try:
            doc, created = pipeline.ingest(session, data)
        except pipeline.UploadError as e:
            report.append((name, "err", str(e), None))
            continue
        if created:
            report.append((name, "ok", "в очереди на распознавание", doc.id))
        else:
            report.append((name, "warn", "уже загружали — пропущен", doc.id))
    start_queue()
    return templates.TemplateResponse(request, "upload.html", {"report": report})


@app.get("/review", response_class=HTMLResponse)
def review_list(request: Request, session: SessionDep, done: int | None = None):
    docs = session.scalars(
        select(Document).where(Document.status != DocStatus.CONFIRMED).order_by(Document.id)
    ).all()
    busy = any(
        d.status == DocStatus.PROCESSING or (d.status == DocStatus.QUEUED and not d.problem)
        for d in docs
    )
    paused = next((d.problem for d in docs if d.status == DocStatus.QUEUED and d.problem), None)
    confirmed = session.scalars(
        select(Document)
        .where(Document.status == DocStatus.CONFIRMED)
        .order_by(Document.confirmed_at.desc())
        .limit(20)
    ).all()
    context = {"docs": docs, "busy": busy, "paused": paused, "confirmed": confirmed, "done": done}
    return templates.TemplateResponse(request, "review_list.html", context)


def _doc(session: Session, doc_id: int) -> Document:
    doc = session.scalar(
        select(Document)
        .where(Document.id == doc_id)
        .options(
            selectinload(Document.panels).selectinload(Panel.results),
            selectinload(Document.studies).selectinload(Study.lesions),
        )
    )
    if doc is None:
        raise HTTPException(404, "Документ не найден")
    return doc


@app.get("/review/{doc_id}", response_class=HTMLResponse)
def review_page(request: Request, session: SessionDep, doc_id: int):
    doc = _doc(session, doc_id)
    next_id = session.scalar(
        select(Document.id)
        .where(Document.status == DocStatus.REVIEW, Document.id != doc.id)
        .order_by(Document.id)
        .limit(1)
    )
    pages = 0
    if doc.has_file and storage.exists(doc.sha256):
        try:
            pages = page_count(storage.load(doc.sha256))
        except Exception:
            pages = 0  # покажем встроенный просмотрщик
    context = {"doc": doc, "next_id": next_id, "pages": pages}
    if doc.kind == "petct":
        context["foci"] = session.scalars(select(Focus).order_by(Focus.position)).all()
        # Подсказка связи — на момент открытия: очаги могли появиться после распознавания
        context["suggested"] = {
            x.id: x.focus_id or petct.suggest(session, x.name, st.taken_on)
            for st in doc.studies
            for x in st.lesions
        }
        context["diffs"] = [d for st in doc.studies for d in pipeline.compare(session, st)]
    return templates.TemplateResponse(request, "review.html", context)


@app.get("/review/{doc_id}/file")
def review_file(session: SessionDep, doc_id: int):
    doc = _doc(session, doc_id)
    if not doc.has_file or not storage.exists(doc.sha256):
        raise HTTPException(404, "Оригинал удалён после проверки")
    return Response(
        storage.load(doc.sha256),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="document-{doc.id}.pdf"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/review/{doc_id}/confirm")
async def review_confirm(request: Request, session: SessionDep, doc_id: int):
    doc = _doc(session, doc_id)
    if doc.status != DocStatus.REVIEW:
        raise HTTPException(409, "Документ не ждёт проверки")
    form = await request.form()
    if doc.kind == "petct":
        _apply_petct_form(session, doc, form)
    for panel in doc.panels:
        for result in list(panel.results):
            key = f"r{result.id}"
            if form.get(f"{key}_drop"):
                panel.results.remove(result)
                continue
            pipeline.update_result(
                result,
                str(form.get(f"{key}_name", "")),
                str(form.get(f"{key}_value", "")),
                str(form.get(f"{key}_unit", "")),
                str(form.get(f"{key}_ref", "")),
            )
    pipeline.confirm(session, doc)
    next_id = form.get("next_id")
    target = f"/review/{int(next_id)}" if next_id and str(next_id).isdigit() else "/review"
    return RedirectResponse(f"{target}?done={doc.id}" if target == "/review" else target, 303)


def _apply_petct_form(session: Session, doc: Document, form) -> None:
    for st in doc.studies:
        st.taken_on = _parse_date(str(form.get("s_date", ""))) or st.taken_on
        st.response = str(form.get("s_response", "")).strip()[:200] or None
        for lesion in list(st.lesions):
            key = f"l{lesion.id}"
            if form.get(f"{key}_drop"):
                st.lesions.remove(lesion)
                continue
            size = str(form.get(f"{key}_size", lesion.raw_size or "")).strip()[:60]
            suv = str(form.get(f"{key}_suv", lesion.raw_suv or "")).strip()[:30]
            lesion.raw_size, lesion.dims = size or None, petct.dims(size)
            lesion.raw_suv, lesion.suv = suv or None, petct.number(suv)
            focus = str(form.get(f"{key}_focus", ""))
            lesion.focus = session.get(Focus, int(focus)) if focus.isdigit() else None
            lesion.new_focus = focus == "new"  # явный выбор «новый очаг» — не подбирать


@app.get("/review/{doc_id}/page/{n}.png")
def review_page_image(session: SessionDep, doc_id: int, n: int, full: bool = False):
    doc = _doc(session, doc_id)
    if not doc.has_file or not storage.exists(doc.sha256):
        raise HTTPException(404, "Оригинал удалён после проверки")
    try:
        names = None if full else get_settings().owner_name_list
        png = page_png(storage.load(doc.sha256), n - 1, mask_names=names)
    except IndexError:
        raise HTTPException(404, "Нет такой страницы") from None
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/review/retry-all")
def review_retry_all(session: SessionDep):
    pipeline.retry_unconfirmed(session)
    start_queue()
    return RedirectResponse("/review", 303)


@app.post("/review/resume")
def review_resume(session: SessionDep):
    pipeline.resume(session)
    start_queue()
    return RedirectResponse("/review", 303)


@app.post("/review/{doc_id}/retry")
def review_retry(session: SessionDep, doc_id: int):
    doc = _doc(session, doc_id)
    if doc.status in (DocStatus.ERROR, DocStatus.BLOCKED, DocStatus.REVIEW) and doc.has_file:
        doc.status, doc.problem = DocStatus.QUEUED, None
        session.commit()
        start_queue()
    return RedirectResponse("/review", 303)


@app.post("/review/{doc_id}/discard")
def review_discard(session: SessionDep, doc_id: int):
    pipeline.discard(session, _doc(session, doc_id))
    return RedirectResponse("/review", 303)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, session: SessionDep):
    settings = get_settings()
    revision = session.execute(text("SELECT version_num FROM alembic_version")).scalar()
    context = {
        "auth_mode": settings.auth,
        "env": settings.env,
        "timezone": settings.timezone,
        "db_revision": revision,
        "llm": settings.llm,
        "llm_model": settings.llm_model,
        "llm_ready": get_backend() is not None,
        "llm_today": calls_today(session),
        "llm_limit": settings.llm_daily_limit,
        "owner_names_set": bool(settings.owner_name_list),
        "files_key_env": settings.files_key is not None,
        "backup_status": backup.read_status(settings),
        "next_backup": scheduler.next_backup(),
        "backup_encrypted": bool(settings.backup_age_recipient),
        "backup_key_problem": backup.recipient_problem(settings.backup_age_recipient),
        "backup_git": bool(settings.backup_git_remote),
        "backup_time": settings.backup_time,
        "message": request.query_params.get("msg"),
    }
    return templates.TemplateResponse(request, "settings.html", context)


@app.post("/settings/backup-now")
def backup_now():
    path = backup.run_backup_logged()
    msg = f"Копия сделана: {path.name}" if path else "Копия не сделана — причина ниже"
    return RedirectResponse(f"/settings?msg={msg}", 303)


@app.get("/settings/export")
def export_download(session: SessionDep):
    data = export_io.export_all(session)
    stamp = utcnow().strftime("%Y%m%d")
    return Response(
        json.dumps(data, ensure_ascii=False, indent=1),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="health-export-{stamp}.json"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/settings/import")
async def import_upload(session: SessionDep, file: UploadFile):
    try:
        data = json.loads(await file.read())
        added, skipped = export_io.import_all(session, data)
        msg = f"Импорт: добавлено документов {added}, уже были {skipped}"
    except (ValueError, KeyError, TypeError):
        msg = "Импорт не выполнен: файл повреждён или не JSON"
    except export_io.ImportError_ as e:
        msg = f"Импорт не выполнен: {e}"
    return RedirectResponse(f"/settings?msg={msg}", 303)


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
