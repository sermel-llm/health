"""Путь документа: загрузка → вырезка таблицы → проверка на личное → Claude → проверка → данные.

1. ingest: PDF шифруется и ложится в хранилище, в базе — запись «в очереди».
2. process: из PDF — только таблицы; если в них нашлось личное, документ блокируется и
   ничего не отправляется; иначе таблицы уходят в Claude, ответ раскладывается по показателям.
3. confirm: пользователь проверил — данные сохраняются, оригинал удаляется.
"""

import logging
import threading
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from health import storage
from health.labs import dictionary, sensitive, values
from health.labs.extract import GENERIC_TITLE, detect, extract, pdf_column_pages, pdf_pages, render
from health.labs.llm import (
    PROMPT,
    SYSTEM_PROMPT,
    Backend,
    LlmAuthError,
    LlmError,
    calls_today,
    parse_reply,
)
from health.models import DocStatus, Document, LlmCall, Panel, Parameter, Result, utcnow
from health.settings import get_settings

log = logging.getLogger(__name__)

MAX_SIZE = 20 * 1024 * 1024

TEMPLATE_LABELS = {
    "emias": "ЕМИАС",
    "intermedicum": "Интермедикум",
    "invitro": "Инвитро",
    "unknown": "неизвестный бланк",
    "scan": "скан без текста",
}


class UploadError(Exception):
    pass


def ingest(session: Session, data: bytes) -> tuple[Document, bool]:
    """Принять файл. (документ, True) — новый; (документ, False) — уже загружали."""
    if not data.startswith(b"%PDF"):
        raise UploadError("это не PDF")
    if len(data) > MAX_SIZE:
        raise UploadError("файл больше 20 МБ")
    digest = storage.sha256(data)
    existing = session.scalar(select(Document).where(Document.sha256 == digest))
    if existing is not None:
        return existing, False
    storage.save(data)
    doc = Document(sha256=digest, size=len(data), status=DocStatus.QUEUED)
    session.add(doc)
    session.commit()
    return doc, True


def _blocked(session: Session, doc: Document, problem: str) -> None:
    doc.status, doc.problem, doc.sent_text = DocStatus.BLOCKED, problem, None
    session.commit()


def process(session: Session, doc: Document, backend: Backend | None) -> None:
    settings = get_settings()
    doc.status, doc.problem = DocStatus.PROCESSING, None
    session.commit()
    try:
        data = storage.load(doc.sha256)
        pages = pdf_pages(data)
    except Exception:
        log.exception("PDF %s не читается", doc.id)
        doc.status, doc.problem = DocStatus.ERROR, "PDF не читается"
        session.commit()
        return
    if detect(pages) in ("invitro", "unknown"):
        # Незнакомая вёрстка: восстановить столбцы таблицы по положению слов
        try:
            pages = pdf_column_pages(data)
        except Exception:
            log.warning("столбцы документа %s не восстановлены", doc.id)
    ex = extract(pages)
    doc.template = ex.template
    if not ex.has_text:
        return _blocked(
            session, doc, "Скан без текстового слоя: распознавание сканов появится позже."
        )
    if not ex.sections:
        return _blocked(session, doc, "Таблица результатов не найдена: незнакомый бланк.")
    doc.title = ex.sections[0].title[:200]
    sent = render(ex.sections)
    kinds = sensitive.find(sent, settings.owner_name_list)
    if kinds:
        # Ничего не отправляем и не сохраняем сам текст — только виды находок
        return _blocked(
            session,
            doc,
            "В таблице результатов похоже на личные данные ("
            + ", ".join(dict.fromkeys(kinds))
            + "). Документ не отправлен в Claude.",
        )
    doc.sent_text = sent
    if backend is None:
        doc.status, doc.problem = DocStatus.ERROR, "Claude выключен или не установлен на сервере."
        session.commit()
        return
    if calls_today(session) >= settings.llm_daily_limit:
        doc.status = DocStatus.QUEUED
        doc.problem = (
            f"Дневной лимит Claude ({settings.llm_daily_limit}) исчерпан — продолжу завтра."
        )
        session.commit()
        return
    started = time.monotonic()
    call = LlmCall(document_id=doc.id)
    session.add(call)
    try:
        reply = backend.ask(SYSTEM_PROMPT, PROMPT.format(text=sent))
        rows = parse_reply(reply, sent, len(ex.sections))
    except LlmAuthError as e:
        # Вход касается всех документов: этот остаётся в очереди, очередь останавливается
        call.error, call.seconds = str(e)[:300], time.monotonic() - started
        doc.status, doc.problem = DocStatus.QUEUED, str(e)
        session.commit()
        return
    except LlmError as e:
        call.error, call.seconds = str(e)[:300], time.monotonic() - started
        doc.status, doc.problem = DocStatus.ERROR, str(e)
        session.commit()
        return
    call.ok, call.seconds = True, time.monotonic() - started

    doc.panels.clear()
    unverified = 0
    for n, section in enumerate(ex.sections, 1):
        panel = Panel(
            position=n, title=section.title[:200], taken_on=section.taken_on, lab=section.lab
        )
        for pos, row in enumerate(rows.get(n, []), 1):
            result = Result(position=pos)
            _fill(result, row.name, row.value, row.unit, row.ref, row.note)
            result.parameter = dictionary.match(session, row.name, section.title)
            panel.results.append(result)
            unverified += row.unverified
        if panel.results:
            if panel.title == GENERIC_TITLE:  # у бланка нет заголовка — по первому показателю
                panel.title = panel.results[0].raw_name[:200]
            doc.panels.append(panel)
    if doc.panels:
        doc.title = doc.panels[0].title
    doc.status = DocStatus.REVIEW
    problems = []
    if unverified:
        problems.append(
            f"Строк, которых нет на бланке дословно: {unverified} — сверьте с оригиналом."
        )
    twin = find_duplicate(session, doc)
    if twin is not None:
        problems.append(
            f"Похоже на уже подтверждённый документ №{twin}: те же показатели за ту же дату "
            "(файл скачан повторно?). Если это он — удалите этот документ."
        )
    doc.problem = " ".join(problems) or None
    session.commit()


def _fingerprint(panel: Panel) -> tuple:
    rows = sorted(
        (dictionary.normalize(r.raw_name), r.raw_value.replace(" ", "")) for r in panel.results
    )
    return panel.taken_on, tuple(rows)


def find_duplicate(session: Session, doc: Document) -> int | None:
    """Номер подтверждённого документа с теми же исследованиями (дата + показатели + значения)."""
    mine = {_fingerprint(p) for p in doc.panels if p.taken_on}
    if not mine:
        return None
    dates = {fp[0] for fp in mine}
    candidates = session.scalars(
        select(Panel)
        .join(Document)
        .where(
            Document.status == DocStatus.CONFIRMED,
            Document.id != doc.id,
            Panel.taken_on.in_(dates),
        )
    )
    for panel in candidates:
        if _fingerprint(panel) in mine:
            return panel.document_id
    return None


def _fill(result: Result, name, value, unit, ref, note) -> None:
    result.raw_name, result.raw_value = name.strip()[:300], value.strip()[:100]
    result.unit = (unit or "").strip()[:50] or None
    result.ref_text = (ref or "").strip()[:200] or None
    result.note = (note or "").strip()[:300] or None
    result.value = values.number(result.raw_value)
    result.ref_low, result.ref_high = values.reference(result.ref_text)
    result.flag = values.flag(result.value, result.ref_low, result.ref_high)


def update_result(result: Result, name: str, value: str, unit: str, ref: str) -> None:
    """Правка строки на экране проверки."""
    _fill(result, name or result.raw_name, value or result.raw_value, unit, ref, result.note)


def confirm(session: Session, doc: Document) -> None:
    """Данные проверены: незнакомые показатели — в справочник, оригинал — удалить."""
    for panel in doc.panels:
        urine = dictionary.is_urine(panel.title)
        for result in panel.results:
            if result.parameter is None:
                result.parameter = dictionary.match(session, result.raw_name, panel.title)
            if result.parameter is None:
                param = Parameter(
                    code=f"AUTO_{storage.sha256(result.raw_name.encode())[:8].upper()}",
                    name=result.raw_name,
                    group=dictionary.URINE_GROUP if urine else "Прочее",
                    unit=result.unit,
                    synonyms=[dictionary.normalize(result.raw_name)],
                    auto=True,
                )
                existing = session.scalar(select(Parameter).where(Parameter.code == param.code))
                result.parameter = existing or param
                session.add(result.parameter)
                session.flush()
    doc.status, doc.confirmed_at, doc.problem = DocStatus.CONFIRMED, utcnow(), None
    storage.delete(doc.sha256)
    doc.has_file = False
    session.commit()


def discard(session: Session, doc: Document) -> None:
    """Удалить документ целиком (можно будет загрузить заново)."""
    storage.delete(doc.sha256)
    session.delete(doc)
    session.commit()


# --- фоновая очередь ---

_lock = threading.Lock()


def run_queue(session_factory, backend_factory) -> int:
    """Распознать всё, что в очереди. Один обработчик на процесс; вернуть число документов."""
    if not _lock.acquire(blocking=False):
        return 0
    done = 0
    try:
        while True:
            with session_factory() as session:
                doc = session.scalar(
                    select(Document)
                    .where(Document.status == DocStatus.QUEUED, Document.problem.is_(None))
                    .order_by(Document.id)
                    .limit(1)
                )
                if doc is None:
                    return done
                process(session, doc, backend_factory())
                done += 1
                if doc.status == DocStatus.QUEUED:  # лимит или вход — дальше не идём
                    return done
    finally:
        _lock.release()


def start_worker(session_factory, backend_factory) -> None:
    if not get_settings().worker_enabled:
        return
    threading.Thread(
        target=run_queue, args=(session_factory, backend_factory), daemon=True, name="labs-queue"
    ).start()


def resume(session: Session) -> int:
    """Снять паузу с очереди (после нового токена или на следующий день)."""
    docs = session.scalars(select(Document).where(Document.status == DocStatus.QUEUED)).all()
    for doc in docs:
        doc.problem = None
    session.commit()
    return len(docs)


def retry_unconfirmed(session: Session) -> int:
    """Распознать заново всё непроверенное, у чего есть оригинал (после улучшения разбора)."""
    docs = session.scalars(
        select(Document).where(
            Document.status.in_([DocStatus.REVIEW, DocStatus.ERROR, DocStatus.BLOCKED]),
            Document.has_file.is_(True),
        )
    ).all()
    for doc in docs:
        doc.status, doc.problem = DocStatus.QUEUED, None
    session.commit()
    return len(docs)


def requeue_stuck(session: Session) -> None:
    """После перезапуска: прерванные и отложенные по лимиту — снова в очередь."""
    for doc in session.scalars(
        select(Document).where(Document.status.in_([DocStatus.PROCESSING, DocStatus.QUEUED]))
    ):
        doc.status, doc.problem = DocStatus.QUEUED, None
    session.commit()
