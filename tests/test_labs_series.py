"""Динамика и «Требует внимания»: только по норме с бланка и прошлым значениям."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from health.app import app
from health.labs import series
from health.labs.pipeline import _fill
from health.models import DocStatus, Document, Panel, Parameter, Result

_n = iter(range(10_000))


def add(session, code, day, value, ref="4 - 9", unit="10^9/л", lab="ЕМИАС", status=None):
    """Подтверждённый анализ с одним показателем."""
    param = session.scalar(select(Parameter).where(Parameter.code == code))
    doc = Document(
        sha256=f"{next(_n):064d}", size=1, status=status or DocStatus.CONFIRMED, has_file=False
    )
    panel = Panel(title="Анализ", taken_on=day, lab=lab)
    result = Result(parameter=param)
    _fill(result, param.name, value, unit, ref, None)
    panel.results.append(result)
    doc.panels.append(panel)
    session.add(doc)
    session.commit()
    return result


@pytest.mark.parametrize(
    "a, b",
    [("10⁹/л", "10^9/л"), ("мМоль/л", "ммоль/л"), ("мм/час", "мм/ч"), ("10*9/л", "10^9/л")],
)
def test_unit_key_same(a, b):
    assert series.unit_key(a) == series.unit_key(b)


def reasons_of(session, code):
    param = session.scalar(select(Parameter).where(Parameter.code == code))
    return series.reasons(series.series_for(session, param))


def test_out_of_range_and_new_deviation(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "WBC", date(2026, 2, 1), "3,1")
        assert reasons_of(s, "WBC") == ["ниже нормы", "новое отклонение"]
        add(s, "WBC", date(2026, 3, 1), "2,9")
        assert reasons_of(s, "WBC") == ["ниже нормы"]  # уже не новое


def test_back_to_normal_clears_alert(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "3,0")
        add(s, "WBC", date(2026, 2, 1), "5,0")
        assert reasons_of(s, "WBC") == []


def test_steady_shift_and_sharp_change_only_for_watched(isolated):
    with isolated() as s:
        for day, v in [(1, "128"), (2, "121"), (3, "115")]:
            add(s, "HGB", date(2026, 1, day), v, ref="110 - 160", unit="г/л")
        assert reasons_of(s, "HGB") == []  # в норме и не под наблюдением
        s.scalar(select(Parameter).where(Parameter.code == "HGB")).watched = True
        s.commit()
        assert reasons_of(s, "HGB") == ["3 измерения подряд к границе нормы"]


def test_sharp_change_threshold(isolated):
    with isolated() as s:
        param = s.scalar(select(Parameter).where(Parameter.code == "ESR"))
        param.watched = True
        s.commit()
        add(s, "ESR", date(2026, 1, 1), "6", ref="0 - 15", unit="мм/ч")
        add(s, "ESR", date(2026, 2, 1), "12", ref="0 - 15", unit="мм/ч")
        assert reasons_of(s, "ESR") == ["изменение на 100% к прошлому"]
        param.change_threshold = 150
        s.commit()
        assert reasons_of(s, "ESR") == []


def test_unconfirmed_documents_are_ignored(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "2,0", status=DocStatus.REVIEW)
        assert reasons_of(s, "WBC") == []
        assert series.attention(s) == []


def test_chart_uses_main_unit_only(isolated):
    with isolated() as s:
        add(s, "PLT", date(2026, 1, 1), "200", ref="180 - 320", unit="10^9/л")
        add(s, "PLT", date(2026, 2, 1), "210", ref="187-381", unit="10⁹/л", lab="Интермедикум")
        add(s, "PLT", date(2026, 3, 1), "220", ref="150 - 400", unit="тыс/мкл")
        add(s, "PLT", date(2026, 4, 1), "21", ref="15 - 40", unit="10^10/л")
        param = s.scalar(select(Parameter).where(Parameter.code == "PLT"))
        sr = series.series_for(s, param)
        assert [p.value for p in sr.numeric] == [200, 210, 220]


def test_matrix_groups_and_dates(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "HGB", date(2026, 1, 1), "130", ref="130 - 160", unit="г/л")
        add(s, "U_LEU", date(2026, 1, 2), "12", ref="0 - 8", unit="количество/мкл")
        m = series.matrix(s)
        assert m.dates == [date(2026, 1, 2), date(2026, 1, 1)]
        assert [g for g, _ in m.groups] == ["ОАК", "ОАМ"]
        assert series.matrix(s, since=date(2026, 1, 2)).dates == [date(2026, 1, 2)]


# --- страницы ---


def test_home_shows_attention(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "WBC", date(2026, 2, 1), "2,9")
    page = TestClient(app).get("/")
    assert "Лейкоциты" in page.text and "новое отклонение" in page.text


def test_labs_matrix_and_parameter_page(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "WBC", date(2026, 2, 1), "2,9")
    client = TestClient(app)
    page = client.get("/labs?period=all")
    assert page.status_code == 200 and "/labs/WBC" in page.text and "2,9↓" in page.text
    assert client.get("/labs?period=bogus").status_code == 200
    detail = client.get("/labs/WBC")
    assert detail.status_code == 200
    assert "chart.umd.min.js" in detail.text and '"values": [5.0, 2.9]' in detail.text
    assert client.get("/labs/NOPE").status_code == 404


def test_watch_toggle_and_threshold(isolated):
    client = TestClient(app)
    client.post("/labs/HGB/watch")
    client.post("/labs/HGB/threshold", data={"threshold": "30,5"})
    client.post("/labs/HGB/threshold", data={"threshold": "abc"})  # не число — без изменений
    with isolated() as s:
        param = s.scalar(select(Parameter).where(Parameter.code == "HGB"))
        assert param.watched and param.change_threshold == 30.5
    client.post("/labs/HGB/threshold", data={"threshold": ""})
    client.post("/labs/HGB/watch")
    with isolated() as s:
        param = s.scalar(select(Parameter).where(Parameter.code == "HGB"))
        assert not param.watched and param.change_threshold is None


def test_same_value_same_day_counted_once(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "WBC", date(2026, 2, 1), "3,0")
        add(s, "WBC", date(2026, 2, 1), "3,0")  # тот же анализ скачан дважды
        param = s.scalar(select(Parameter).where(Parameter.code == "WBC"))
        sr = series.series_for(s, param)
        assert [p.value for p in sr.points] == [5.0, 3.0]
        assert reasons_of(s, "WBC") == ["ниже нормы", "новое отклонение"]


def test_emias_reference_is_main(isolated):
    with isolated() as s:
        # Интермедикум: норма 4.30-5.70 → 4.08 «ниже»; ЕМИАС: норма 4 - 5 → в норме
        add(s, "RBC", date(2026, 1, 1), "4,10", ref="4 - 5", unit="10^12/л", lab="ЕМИАС")
        add(s, "RBC", date(2026, 2, 1), "4.08", ref="4.30-5.70", unit="10¹²/л", lab="Интермедикум")
        param = s.scalar(select(Parameter).where(Parameter.code == "RBC"))
        sr = series.series_for(s, param)
        assert sr.main_ref.text == "4 - 5" and sr.main_ref.source == "ЕМИАС"
        assert sr.points[-1].result.flag == "low"  # на бланке — ниже
        assert sr.flag_of(sr.points[-1]) is None  # по норме ЕМИАС — в норме
        assert reasons_of(s, "RBC") == []


def test_without_emias_each_form_reference(isolated):
    with isolated() as s:
        add(s, "RBC", date(2026, 2, 1), "4.08", ref="4.30-5.70", unit="10¹²/л", lab="Интермедикум")
        assert reasons_of(s, "RBC") == ["ниже нормы"]


def test_watched_block_on_home_even_when_normal(isolated):
    with isolated() as s:
        add(s, "HGB", date(2026, 1, 1), "140", ref="130 - 160", unit="г/л")
        s.scalar(select(Parameter).where(Parameter.code == "HGB")).watched = True
        s.scalar(select(Parameter).where(Parameter.code == "PLT")).watched = True
        s.commit()
        assert series.attention(s) == []
    page = TestClient(app).get("/")
    assert "Под наблюдением" in page.text and "Гемоглобин" in page.text
    assert "значений пока нет" in page.text  # тромбоциты отмечены, но анализов нет
