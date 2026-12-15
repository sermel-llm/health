"""Динамика показателей и правила «Требует внимания».

Все правила сравнивают значение только с референсом с того же бланка и с прошлыми
значениями — никаких своих норм и медицинских выводов.
"""

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from health.labs import values
from health.models import DocStatus, Document, Panel, Parameter, Result

# Порог «резкого изменения», если у показателя свой не задан, %
DEFAULT_CHANGE = 50.0
# Нормам этого источника доверяем больше всего: по ним полоса графика и отметки
TRUSTED_LAB = "ЕМИАС"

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
class Reference:
    low: float | None
    high: float | None
    text: str
    source: str  # «ЕМИАС» или «бланк»


@dataclass
class Series:
    parameter: Parameter
    points: list[Point] = field(default_factory=list)  # по возрастанию даты

    @property
    def main_ref(self) -> Reference | None:
        """Основная норма: последняя из ЕМИАС в основной единице. Нет такой — None
        (тогда у каждого значения своя норма с бланка)."""
        unit = self.main_unit
        for p in reversed(self.points):
            r = p.result
            if (
                p.lab == TRUSTED_LAB
                and unit_key(r.unit) == unit
                and (r.ref_low is not None or r.ref_high is not None)
            ):
                return Reference(r.ref_low, r.ref_high, r.ref_text or "", TRUSTED_LAB)
        return None

    def flag_of(self, point: Point) -> str | None:
        """Отметка по основной норме; значение в другой единице — по норме своего бланка."""
        ref = self.main_ref
        if ref is None or unit_key(point.result.unit) != self.main_unit:
            return point.result.flag
        return values.flag(point.value, ref.low, ref.high)

    def ref_text_of(self, point: Point) -> str:
        ref = self.main_ref
        if ref is None or unit_key(point.result.unit) != self.main_unit:
            return point.result.ref_text or ""
        return ref.text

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
    """Ряды по показателям. Одно и то же значение за ту же дату (документ скачан дважды)
    учитывается один раз."""
    out: dict[int, Series] = {}
    seen: set[tuple] = set()
    for r in confirmed_results(session):
        key = (r.parameter_id, r.panel.taken_on, unit_key(r.unit), r.raw_value.strip())
        if key in seen:
            continue
        seen.add(key)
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


def _toward_edge(points: list[Point], low, high, flag) -> bool:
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
    flag = series.flag_of(latest)
    if flag:
        out.append("ниже нормы" if flag == "low" else "выше нормы")
        prev = series.points[-2] if len(series.points) > 1 else None
        if prev is not None and series.flag_of(prev) is None and prev.result.value is not None:
            out.append("новое отклонение")
    if series.parameter.watched:
        numeric = series.numeric
        if numeric and numeric[-1] is latest:
            ref = series.main_ref
            low = ref.low if ref else latest.result.ref_low
            high = ref.high if ref else latest.result.ref_high
            if _toward_edge(numeric, low, high, flag):
                out.append("3 измерения подряд к границе нормы")
            if len(numeric) >= 2 and numeric[-2].value:
                prev_v, last_v = numeric[-2].value, numeric[-1].value
                limit = series.parameter.change_threshold or DEFAULT_CHANGE
                change = abs(last_v - prev_v) / abs(prev_v) * 100
                if change > limit:
                    out.append(f"изменение на {change:.0f}% к прошлому")
    return out


def watched(session: Session) -> list[Series]:
    """Показатели под наблюдением — для отдельного блока на сводке, даже если всё в норме."""
    by_param = all_series(session)
    params = session.scalars(select(Parameter).where(Parameter.watched).order_by(Parameter.id))
    return [by_param.get(p.id, Series(p)) for p in params]


def out_of_range_since(session: Session, since: date) -> int:
    return sum(
        1
        for s in all_series(session).values()
        for p in s.points
        if p.taken_on and p.taken_on >= since and s.flag_of(p)
    )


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
