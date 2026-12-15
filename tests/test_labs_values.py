import pytest

from health.labs import dictionary, values
from health.models import Parameter


@pytest.mark.parametrize(
    "text, expected",
    [
        ("264,80", 264.8),
        ("1.031", 1.031),
        ("3.10 ▼", 3.1),
        ("0", 0.0),
        ("<0.5", None),
        ("0-1", None),
        ("Отрицательно", None),
        ("Следы", None),
        (None, None),
    ],
)
def test_number(text, expected):
    assert values.number(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("208.3 - 428.4", (208.3, 428.4)),
        ("4.50-11.00", (4.5, 11.0)),
        ("<0.14", (None, 0.14)),
        ("> 5", (5.0, None)),
        ("0", (None, 0.0)),
        ("дети: 1.002-1.030; взрослые: 1.010-1.025", (1.01, 1.025)),
        ("Отрицательно", (None, None)),
        ("0-3 в поле зрения", (None, None)),
        (None, (None, None)),
    ],
)
def test_reference(text, expected):
    assert values.reference(text) == expected


def test_flag_against_form_reference_only():
    assert values.flag(2.7, 4, 9) == "low"
    assert values.flag(12, 0, 8) == "high"
    assert values.flag(5, 4, 9) is None
    assert values.flag(None, 4, 9) is None
    assert values.flag(0.2, None, 0.0) == "high"  # норма «0»


@pytest.mark.parametrize(
    "raw, panel, code",
    [
        ("Количество лейкоцитов", "Клинический анализ крови", "WBC"),
        ("Общее количество лейкоцитов (WBC)", "ОБЩИЙ АНАЛИЗ КРОВИ", "WBC"),
        ("Гемоглобин общий", "Клинический анализ крови", "HGB"),
        ("Гемоглобин (Hb)", "ОБЩИЙ АНАЛИЗ КРОВИ", "HGB"),
        ("Средняя концентрация гемоглобина в эритроцитах (MCHC)", "ОАК", "MCHC"),
        ("Общий объем тромбоцитов в крови (тромбокрит, PСT)", "ОАК", "PCT"),  # русская «С»
        ("Абсолютное содержание нейтрофилов", "ОАК", "NEU_A"),
        ("Лимфоциты", "ОБЩИЙ АНАЛИЗ КРОВИ", "LYM_P"),
        ("Лейкоциты", "Клинический анализ мочи", "U_LEU"),  # в моче — мочевой показатель
        ("Глюкоза", "ОБЩИЙ АНАЛИЗ МОЧИ", "U_GLU"),
        ("Глюкоза", "Биохимия", "GLU"),
        ("Скорость оседания эритроцитов (СОЭ)", "ОАК", "ESR"),
        ("Железо (Fe)", "БИОХИМИЧЕСКИЕ ИССЛЕДОВАНИЯ", "FE"),
        ("Ферритин (Ferritin)", "БИОХИМИЧЕСКИЕ ИССЛЕДОВАНИЯ", "FERR"),
    ],
)
def test_dictionary_match(isolated, raw, panel, code):
    with isolated() as session:
        param = dictionary.match(session, raw, panel)
        assert param is not None and param.code == code, (raw, param and param.code)


def test_dictionary_unknown_name(isolated):
    with isolated() as session:
        assert dictionary.match(session, "Прокальцитонин", "Биохимия") is None


def test_sync_keeps_user_changes(isolated):
    with isolated() as session:
        hgb = session.query(Parameter).filter_by(code="HGB").one()
        hgb.name, hgb.watched = "Мой гемоглобин", True
        session.commit()
        dictionary.sync_dictionary(session)
        hgb = session.query(Parameter).filter_by(code="HGB").one()
        assert hgb.name == "Мой гемоглобин" and hgb.watched


@pytest.mark.parametrize(
    "title, urine",
    [
        ("Клинический анализ мочи", True),
        ("ОБЩИЙ АНАЛИЗ МОЧИ", True),
        ("Белок в моче", True),
        ("Мочевая кислота", False),
        ("Мочевина", False),
        ("Клинический анализ крови", False),
    ],
)
def test_is_urine(title, urine):
    assert dictionary.is_urine(title) is urine


@pytest.mark.parametrize(
    "raw, panel, code",
    [
        ("Мочевая кислота", "Мочевая кислота", "URIC"),
        ("Мочевина", "Мочевина", "UREA"),
        ("С-реактивный белок (CRP), ультрачувствительный метод", "БИОХИМИЯ", "CRP"),
        ("Определение белков острой фазы С-реактивный белок", "СРБ", "CRP"),
        ("Концентрация фибриногена", "Коагулограмма", "FIB"),
        ("Кальций общий", "Кальций общий", "CA"),
        ("Сперматозоиды", "Клинический анализ мочи", "U_SPERM"),
    ],
)
def test_dictionary_new_synonyms(isolated, raw, panel, code):
    with isolated() as session:
        assert dictionary.match(session, raw, panel).code == code


def test_rematch_auto_moves_results_and_drops_empty(isolated):
    from datetime import date

    from health.models import DocStatus, Document, Panel, Result

    with isolated() as session:
        wrong = Parameter(
            code="AUTO_X",
            name="Мочевая кислота",
            group="ОАМ",
            auto=True,
            synonyms=["мочевая кислота"],
        )
        odd = Parameter(
            code="AUTO_Y", name="Анизоцитоз", group="ОАМ", auto=True, synonyms=["анизоцитоз"]
        )
        doc = Document(sha256="f" * 64, size=1, status=DocStatus.CONFIRMED, has_file=False)
        panel = Panel(title="Мочевая кислота", taken_on=date(2026, 1, 1))
        panel.results += [
            Result(raw_name="Мочевая кислота", raw_value="264,8", parameter=wrong),
            Result(raw_name="Анизоцитоз", raw_value="есть", parameter=odd),
        ]
        doc.panels.append(panel)
        session.add(doc)
        session.commit()
        assert dictionary.rematch_auto(session) == 1
        codes = [r.parameter.code for r in panel.results]
        assert codes == ["URIC", "AUTO_Y"]
        assert session.query(Parameter).filter_by(code="AUTO_X").first() is None
        assert session.query(Parameter).filter_by(code="AUTO_Y").one().group == "Прочее"
