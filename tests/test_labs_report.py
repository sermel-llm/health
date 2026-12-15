"""Отчёт «Для врача»: период, группы, отклонения, мини-графики, печать."""

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from health.app import app
from health.labs import report
from health.models import Parameter
from tests.test_labs_series import add


def watch(session, code):
    session.scalar(select(Parameter).where(Parameter.code == code)).watched = True
    session.commit()


def test_period_and_groups(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "WBC", date(2026, 2, 1), "3,0")
        add(s, "U_LEU", date(2026, 2, 1), "12", ref="0 - 8", unit="количество/мкл")
        rep = report.build(s, date(2026, 1, 15), date(2026, 2, 28), ["ОАК"], with_watched=False)
        [group] = rep.groups
        assert group.name == "ОАК" and group.dates == [date(2026, 2, 1)]
        assert report.available_groups(s) == ["ОАК", "ОАМ"]


def test_only_flagged_keeps_watched(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 2, 1), "3,0")
        add(s, "HGB", date(2026, 2, 1), "140", ref="130 - 160", unit="г/л")
        add(s, "PLT", date(2026, 2, 1), "250", ref="180 - 320")
        watch(s, "PLT")
        rep = report.build(s, date(2026, 1, 1), date(2026, 3, 1), ["ОАК"], only_flagged=True)
        names = [r.series.parameter.code for r in rep.groups[0].rows]
        assert names == ["PLT", "WBC"] or sorted(names) == ["PLT", "WBC"]
        assert [r.series.parameter.code for r in rep.charts] == ["PLT"]


def test_watched_added_from_other_group(isolated):
    with isolated() as s:
        add(s, "CRP", date(2026, 2, 1), "12", ref="0 - 5", unit="мг/л")
        watch(s, "CRP")
        rep = report.build(s, date(2026, 1, 1), date(2026, 3, 1), ["ОАК"], with_watched=True)
        assert [g.name for g in rep.groups] == ["Биохимия"]
        rep = report.build(s, date(2026, 1, 1), date(2026, 3, 1), ["ОАК"], with_watched=False)
        assert rep.empty


def test_dates_split_for_a4(isolated):
    with isolated() as s:
        for i in range(10):
            add(s, "WBC", date(2026, 1, 1) + timedelta(days=i), "5,0")
        rep = report.build(s, date(2026, 1, 1), date(2026, 2, 1), ["ОАК"])
        assert [len(c) for c in rep.groups[0].date_chunks] == [5, 5]


def test_sparkline_svg_with_band_and_bad_points(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "WBC", date(2026, 2, 1), "3,0")
        watch(s, "WBC")
        rep = report.build(s, date(2026, 1, 1), date(2026, 3, 1), ["ОАК"])
        svg = str(report.sparkline(rep.charts[0]))
        assert svg.startswith("<svg") and 'class="band"' in svg and 'class="dot bad"' in svg
        add(s, "PLT", date(2026, 1, 1), "250", ref="180 - 320")
        watch(s, "PLT")
        rep = report.build(s, date(2026, 1, 1), date(2026, 3, 1), ["ОАК"])
        plt = next(r for r in rep.charts if r.series.parameter.code == "PLT")
        assert str(report.sparkline(plt)) == ""  # одно значение — график не нужен


def test_report_pages(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 10), "5,0")
        add(s, "WBC", date(2026, 2, 1), "3,0")
        watch(s, "WBC")
    client = TestClient(app)
    form = client.get("/report")
    assert form.status_code == 200 and 'value="ОАК"' in form.text
    page = client.get(
        "/report/view",
        params={"start": "2026-01-01", "end": "2026-03-01", "groups": "ОАК", "watched": "true"},
    )
    assert page.status_code == 200
    assert "01.01.2026 — 01.03.2026" in page.text
    assert "3,0↓" in page.text and "<svg" in page.text
    assert "window.print()" in page.text and "/static/report.css" in page.text
    assert "Иванов" not in page.text  # в отчёте нет ФИО: данных о пациенте в базе нет вовсе
    # Перепутанные даты и мусор в параметрах не ломают страницу
    swapped = client.get("/report/view", params={"start": "2026-03-01", "end": "2026-01-01"})
    assert swapped.status_code == 200 and "01.01.2026 — 01.03.2026" in swapped.text
    assert client.get("/report/view", params={"start": "abc", "days": "x"}).status_code == 200
    assert client.get("/static/report.css").status_code == 200


def test_unchecked_watched_means_no_special_treatment(isolated):
    with isolated() as s:
        add(s, "PLT", date(2026, 1, 1), "250", ref="180 - 320")
        add(s, "PLT", date(2026, 2, 1), "260", ref="180 - 320")
        add(s, "WBC", date(2026, 2, 1), "3,0")
        watch(s, "PLT")
        rep = report.build(
            s, date(2026, 1, 1), date(2026, 3, 1), ["ОАК"], only_flagged=True, with_watched=False
        )
        assert rep.charts == []  # без мини-графиков
        assert [r.series.parameter.code for r in rep.groups[0].rows] == ["WBC"]  # PLT в норме
    page = TestClient(app).get(
        "/report/view", params={"start": "2026-01-01", "end": "2026-03-01", "groups": "ОАК"}
    )
    assert "Динамика показателей под наблюдением" not in page.text


def test_date_width_follows_longest_value(isolated):
    with isolated() as s:
        add(s, "U_NIT", date(2026, 1, 1), "Отрицательно", ref="Отрицательно", unit=None)
        add(s, "U_PH", date(2026, 1, 1), "6,0", ref="5 - 7", unit=None)
        add(s, "WBC", date(2026, 1, 1), "5,0")
        rep = report.build(s, date(2026, 1, 1), date(2026, 1, 2), ["ОАК", "ОАМ"])
        oak, oam = rep.groups
        assert oak.date_width(oak.dates) == 12.1  # числа — узко, но дата в заголовке влезает
        assert oam.date_width(oam.dates) >= 14  # «Отрицательно» — шире
        unit_w, ref_w, _ = oam.widths(oam.dates)
        assert ref_w >= 14  # норма «Отрицательно» целиком
