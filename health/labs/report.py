"""Отчёт «Для врача»: выбранные группы показателей за период — таблицы по датам и мини-графики.

В отчёте нет ФИО и других личных данных: только показатели, даты и нормы.
Отметки — по основной норме (см. series.Series.main_ref).
"""

from dataclasses import dataclass, field
from datetime import date

from markupsafe import Markup, escape
from sqlalchemy.orm import Session

from health.labs import series as labseries

# Столько дат в одной таблице: так числа помещаются на A4 (книжная ориентация) без переноса
DATES_PER_TABLE = 5


@dataclass
class Row:
    series: labseries.Series
    cells: dict[date, labseries.Point]

    def has_any(self, dates: list[date]) -> bool:
        return any(d in self.cells for d in dates)

    @property
    def flagged(self) -> bool:
        return any(self.series.flag_of(p) for p in self.cells.values())


@dataclass
class Group:
    name: str
    rows: list[Row]
    dates: list[date]

    def widths(self, dates: list[date]) -> tuple[float, float, float]:
        """Ширины «Ед.», «Норма» и одной даты в % листа — по самому длинному слову в колонке:
        числа — узко, «Отрицательно», «количество/мкл» — шире, остальное — названию."""

        def longest(texts) -> int:
            return max((len(w) for t in texts if t for w in t.split()), default=1)

        def pct(chars: int, low: float, high: float) -> float:
            return max(low, min(chars * 1.2 + 2.5, high))

        units = [r.series.latest.result.unit for r in self.rows]
        refs = [r.series.ref_text_of(r.series.latest) for r in self.rows]
        values = [r.cells[d].result.raw_value for r in self.rows for d in dates if d in r.cells]
        unit_w = pct(longest(units), 6, 18)
        ref_w = pct(longest(refs), 9, 18)
        # Названию показателя — не меньше 24 %: оно переносится по словам
        # Не уже 10 %: иначе не влезает заголовок даты «26.11.26»
        date_w = min(pct(max(longest(values), 8), 10, 18), (76 - unit_w - ref_w) / len(dates))
        return unit_w, ref_w, date_w

    def date_width(self, dates: list[date]) -> float:
        return self.widths(dates)[2]

    @property
    def date_chunks(self) -> list[list[date]]:
        return [
            self.dates[i : i + DATES_PER_TABLE] for i in range(0, len(self.dates), DATES_PER_TABLE)
        ]


@dataclass
class Report:
    start: date
    end: date
    groups: list[Group] = field(default_factory=list)
    charts: list[Row] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.groups


def available_groups(session: Session) -> list[str]:
    names = {s.parameter.group for s in labseries.all_series(session).values() if s.points}
    order = {g: i for i, g in enumerate(labseries.GROUP_ORDER)}
    return sorted(names, key=lambda g: (order.get(g, 99), g))


def build(
    session: Session,
    start: date,
    end: date,
    groups: list[str],
    only_flagged: bool = False,
    with_watched: bool = True,
) -> Report:
    report = Report(start, end)
    by_group: dict[str, list[Row]] = {}
    for s in sorted(labseries.all_series(session).values(), key=lambda s: s.parameter.id):
        # Галочка «под наблюдением» снята — такие показатели как все остальные
        watched = with_watched and s.parameter.watched
        if s.parameter.group not in groups and not watched:
            continue
        cells: dict[date, labseries.Point] = {}
        for p in s.points:
            if p.taken_on and start <= p.taken_on <= end:
                cells[p.taken_on] = p  # за день — последнее значение
        if not cells:
            continue
        row = Row(s, cells)
        if only_flagged and not row.flagged and not watched:
            continue
        by_group.setdefault(s.parameter.group, []).append(row)
        if watched:
            report.charts.append(row)
    order = {g: i for i, g in enumerate(labseries.GROUP_ORDER)}
    for name in sorted(by_group, key=lambda g: (order.get(g, 99), g)):
        rows = by_group[name]
        dates = sorted({d for r in rows for d in r.cells})  # хронологически: слева старые
        report.groups.append(Group(name, rows, dates))
    return report


def sparkline(row: Row, width: int = 260, height: int = 70) -> Markup:
    """Мини-график: линия значений и полоса основной нормы. SVG — печатается чётко, без JS."""
    s = row.series
    unit = s.main_unit
    points = [
        p
        for d, p in sorted(row.cells.items())
        if p.value is not None and labseries.unit_key(p.result.unit) == unit
    ]
    if len(points) < 2:
        return Markup("")
    ref = s.main_ref
    low = ref.low if ref else points[-1].result.ref_low
    high = ref.high if ref else points[-1].result.ref_high
    vals = [p.value for p in points]
    lo = min([*vals, *(v for v in (low, high) if v is not None)])
    hi = max([*vals, *(v for v in (low, high) if v is not None)])
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    pad = 6

    def x(i: int) -> float:
        return pad + i * (width - 2 * pad) / (len(points) - 1)

    def y(v: float) -> float:
        return pad + (hi - v) * (height - 2 * pad) / (hi - lo)

    parts = [
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'role="img" aria-label="{escape(s.parameter.name)}">'
    ]
    if low is not None or high is not None:
        top = y(high) if high is not None else pad
        bottom = y(low) if low is not None else height - pad
        parts.append(
            f'<rect class="band" x="{pad}" y="{top:.1f}" width="{width - 2 * pad}" '
            f'height="{max(bottom - top, 1):.1f}"/>'
        )
    path = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals))
    parts.append(f'<polyline class="line" points="{path}"/>')
    for i, p in enumerate(points):
        cls = "dot bad" if s.flag_of(p) else "dot"
        parts.append(f'<circle class="{cls}" cx="{x(i):.1f}" cy="{y(p.value):.1f}" r="3"/>')
    parts.append("</svg>")
    return Markup("".join(parts))
