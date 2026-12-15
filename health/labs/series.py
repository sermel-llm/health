"""Динамика показателей и правила «Требует внимания».

Все правила сравнивают значение только с референсом с того же бланка и с прошлыми
значениями — никаких своих норм и медицинских выводов.
"""

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from health.models import DocStatus, Document, Panel, Parameter, Result

# Порог «резкого изменения», если у показателя свой не задан, %
DEFAULT_CHANGE = 50.0

_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def unit_key(unit: str | None) -> str:
    """«10⁹/л», «10^9/л», «10*9/л» → одна и та же единица; «мМоль/л» = «ммоль/л»."""
    if not unit:
        return ""
    text = unit.lower().replace("ё", "е").translate(_SUPERSCRIPT)
    text = re.sub(r"10\s*[\^*]?\s*(\d+)", r"10^\1", text)
    text = text.replace("мм/час", "мм/ч").replace("тыс/мкл", "10^9/л").replace("млн/мкл", "10^12/л")
    return re.sub(r"\s+", "", text)


@dataclass
class Point:
    """Одно значение показателя на дату."""

    result: Result
    taken_on: date | None
    lab: str | None
    doc_id: int

    @property
    def value(self) -> float | None:
        return self.result.value


@dataclass
class Series:
    parameter: Parameter
    points: list[Point] = field(default_factory=list)  # по возрастанию даты

    @property
    def main_unit(self) -> str:
        """Самая частая единица: на графике только значения в ней."""
        counts: dict[str, int] = {}
        for p in self.points:
            key = unit_key(p.result.unit)
            counts[key] = counts.get(key, 0) + 1
        return max(counts, key=counts.get) if counts else ""

    @property
    def numeric(self) -> list[Point]:
        unit = self.main_unit
        return [p for p in self.points if p.value is not None and unit_key(p.result.unit) == unit]

    @property
    def latest(self) -> Point | None:
        return self.points[-1] if self.points else None


def confirmed_results(session: Session):
    """Результаты подтверждённых документов с показателем, по дате взятия."""
    return session.scalars(
        select(Result)
        .join(Panel)
        .join(Document)
        .where(Document.status == DocStatus.CONFIRMED, Result.parameter_id.is_not(None))
        .options(joinedload(Result.panel), joinedload(Result.parameter))
        .order_by(Panel.taken_on, Result.id)
    ).all()


def all_series(session: Session) -> dict[int, Series]:
    out: dict[int, Series] = {}
    for r in confirmed_results(session):
        s = out.setdefault(r.parameter_id, Series(r.parameter))
        s.points.append(Point(r, r.panel.taken_on, r.panel.lab, r.panel.document_id))
    return out


def series_for(session: Session, parameter: Parameter) -> Series:
    return all_series(session).get(parameter.id, Series(parameter))


# --- «Требует внимания» ---


@dataclass
class Alert:
    series: Series
    reasons: list[str]

    @property
    def point(self) -> Point:
        return self.series.latest


def _toward_edge(points: list[Point]) -> bool:
    """3 последних значения подряд движутся в одну сторону и к границе нормы (или за неё)."""
    if len(points) < 3:
        return False
    a, b, c = (p.value for p in points[-3:])
    last = points[-1].result
    if a < b < c:  # растёт — плохо, если есть верхняя граница
        return (
            last.ref_high is not None and c >= a + 0.5 * (last.ref_high - a) or last.flag == "high"
        )
    if a > b > c:  # падает — плохо, если есть нижняя граница
        return last.ref_low is not None and c <= a - 0.5 * (a - last.ref_low) or last.flag == "low"
    return False


def reasons(series: Series) -> list[str]:
    latest = series.latest
    if latest is None:
        return []
    out = []
    if latest.result.flag:
        out.append("ниже нормы" if latest.result.flag == "low" else "выше нормы")
        prev = series.points[-2] if len(series.points) > 1 else None
        if prev is not None and prev.result.flag is None and prev.result.value is not None:
            out.append("новое отклонение")
    if series.parameter.watched:
        numeric = series.numeric
        if numeric and numeric[-1] is latest:
            if _toward_edge(numeric):
                out.append("3 измерения подряд к границе нормы")
            if len(numeric) >= 2 and numeric[-2].value:
                prev_v, last_v = numeric[-2].value, numeric[-1].value
                limit = series.parameter.change_threshold or DEFAULT_CHANGE
                change = abs(last_v - prev_v) / abs(prev_v) * 100
                if change > limit:
                    out.append(f"изменение на {change:.0f}% к прошлому")
    return out


def attention(session: Session) -> list[Alert]:
    """Показатели, у которых последнее значение требует внимания; сначала новые даты."""
    alerts = [Alert(s, r) for s in all_series(session).values() if (r := reasons(s))]
    alerts.sort(
        key=lambda a: (a.point.taken_on or date.min, a.series.parameter.watched), reverse=True
    )
    return alerts


# --- таблица «показатель × даты» ---

GROUP_ORDER = ["ОАК", "Биохимия", "Коагулограмма", "ОАМ", "Прочее"]


@dataclass
class Matrix:
    dates: list[date]
    groups: list[tuple[str, list[tuple[Series, dict[date, list[Point]]]]]]


def matrix(session: Session, since: date | None = None, limit: int = 12) -> Matrix:
    """Строки — показатели по группам, столбцы — даты взятия (новые слева), до limit дат."""
    series = all_series(session)
    dates = sorted(
        {p.taken_on for s in series.values() for p in s.points if p.taken_on},
        reverse=True,
    )
    if since:
        dates = [d for d in dates if d >= since]
    dates = dates[:limit]
    shown = set(dates)
    groups: dict[str, list] = {}
    for s in sorted(series.values(), key=lambda s: s.parameter.id):
        cells: dict[date, list[Point]] = {}
        for p in s.points:
            if p.taken_on in shown:
                cells.setdefault(p.taken_on, []).append(p)
        if cells:
            groups.setdefault(s.parameter.group, []).append((s, cells))
    order = {g: i for i, g in enumerate(GROUP_ORDER)}
    ordered = sorted(groups.items(), key=lambda kv: (order.get(kv[0], 99), kv[0]))
    return Matrix(dates, ordered)
