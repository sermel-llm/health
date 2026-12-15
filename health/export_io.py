"""Экспорт и импорт всех данных (контракт perkd): перенос на другой сервер и восстановление.

Формат — один JSON: справочник показателей (с вашими отметками и порогами) и подтверждённые
документы с исследованиями и результатами. Неподтверждённые документы не входят: их
оригиналы временные, их проще загрузить заново. Личных данных в файле нет — их нет и в базе.

Импорт ничего не удаляет: показатели обновляются по коду, документ с уже известной
контрольной суммой пропускается.
"""

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from health import __version__
from health.models import DocStatus, Document, Panel, Parameter, Result, utcnow

FORMAT = "perkd-health-export"
FORMAT_VERSION = 1

_PARAM_FIELDS = (
    "name",
    "short",
    "group",
    "unit",
    "synonyms",
    "watched",
    "change_threshold",
    "auto",
)
_RESULT_FIELDS = (
    "raw_name",
    "raw_value",
    "unit",
    "ref_text",
    "note",
    "value",
    "ref_low",
    "ref_high",
    "flag",
)


class ImportError_(Exception):
    """Файл не подходит. Текст безопасно показывать."""


def export_all(session: Session) -> dict:
    params = session.scalars(select(Parameter).order_by(Parameter.id)).all()
    docs = session.scalars(
        select(Document)
        .where(Document.status == DocStatus.CONFIRMED)
        .options(selectinload(Document.panels).selectinload(Panel.results))
        .order_by(Document.id)
    ).all()
    code_of = {p.id: p.code for p in params}
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app_version": __version__,
        "exported_at": utcnow().isoformat(),
        "parameters": [
            {"code": p.code, **{f: getattr(p, f) for f in _PARAM_FIELDS}} for p in params
        ],
        "documents": [
            {
                "sha256": d.sha256,
                "template": d.template,
                "title": d.title,
                "size": d.size,
                "uploaded_at": d.uploaded_at.isoformat() if d.uploaded_at else None,
                "confirmed_at": d.confirmed_at.isoformat() if d.confirmed_at else None,
                "sent_text": d.sent_text,
                "panels": [
                    {
                        "title": p.title,
                        "position": p.position,
                        "taken_on": p.taken_on.isoformat() if p.taken_on else None,
                        "lab": p.lab,
                        "results": [
                            {
                                "position": r.position,
                                "parameter": code_of.get(r.parameter_id),
                                **{f: getattr(r, f) for f in _RESULT_FIELDS},
                            }
                            for r in p.results
                        ],
                    }
                    for p in d.panels
                ],
            }
            for d in docs
        ],
    }


def _dt(value):
    return datetime.fromisoformat(value) if value else None


def import_all(session: Session, data: dict) -> tuple[int, int]:
    """Загрузить экспорт. Вернуть (новых документов, пропущено уже имеющихся)."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ImportError_("это не файл экспорта perkd/health")
    if data.get("format_version", 0) > FORMAT_VERSION:
        raise ImportError_("файл из более новой версии — сначала обновите модуль")
    params = {p.code: p for p in session.scalars(select(Parameter))}
    for item in data.get("parameters", []):
        code = item.get("code")
        if not code:
            continue
        param = params.get(code)
        if param is None:
            param = Parameter(code=code)
            session.add(param)
            params[code] = param
        for f in _PARAM_FIELDS:
            if f in item:
                setattr(param, f, item[f])
    session.flush()

    known = set(session.scalars(select(Document.sha256)))
    added = skipped = 0
    for item in data.get("documents", []):
        if item.get("sha256") in known:
            skipped += 1
            continue
        doc = Document(
            sha256=item["sha256"],
            status=DocStatus.CONFIRMED,
            template=item.get("template"),
            title=item.get("title"),
            size=item.get("size") or 0,
            uploaded_at=_dt(item.get("uploaded_at")) or utcnow(),
            confirmed_at=_dt(item.get("confirmed_at")),
            has_file=False,
            sent_text=item.get("sent_text"),
        )
        for p in item.get("panels", []):
            panel = Panel(
                title=p.get("title") or "Исследование",
                position=p.get("position") or 0,
                taken_on=date.fromisoformat(p["taken_on"]) if p.get("taken_on") else None,
                lab=p.get("lab"),
            )
            for r in p.get("results", []):
                result = Result(
                    position=r.get("position") or 0, parameter=params.get(r.get("parameter"))
                )
                for f in _RESULT_FIELDS:
                    if f in r:
                        setattr(result, f, r[f])
                panel.results.append(result)
            doc.panels.append(panel)
        session.add(doc)
        known.add(doc.sha256)
        added += 1
    session.commit()
    return added, skipped
