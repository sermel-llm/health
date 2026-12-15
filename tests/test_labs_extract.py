"""Белый список: наружу — только таблицы результатов. Второй барьер — проверка на личное."""

from datetime import date

import pytest

from health.labs.extract import column_lines, extract, render
from health.labs.sensitive import find
from tests import samples

OWNER = ["Иванов Пётр Сидорович"]


def sent(pages):
    return render(extract(pages).sections)


def assert_nothing_personal(text):
    for value in samples.PERSONAL:
        assert value not in text, value
    assert find(text, OWNER) == []


def test_emias_only_table_title_and_date():
    ex = extract([samples.EMIAS_CBC])
    assert ex.template == "emias"
    [section] = ex.sections
    assert section.title == "Клинический анализ крови (5 Diff(венозная кровь))"
    assert section.taken_on == date(2026, 3, 5)
    assert section.lines[0].startswith("Наименование теста")
    assert section.lines[-1].startswith("Абсолютное количество нейтрофилов")
    text = render(ex.sections)
    assert "Полис" not in text and "Городская больница" not in text
    assert_nothing_personal(text)


def test_intermedicum_two_pages_two_panels_without_header():
    ex = extract([samples.INTERMEDICUM_P1, samples.INTERMEDICUM_P2])
    assert ex.template == "intermedicum"
    assert [s.title for s in ex.sections] == [
        "ОБЩИЙ АНАЛИЗ КРОВИ + СОЭ С ЛЕЙКОЦИТАРНОЙ ФОРМУЛОЙ",
        "ОБЩИЙ АНАЛИЗ МОЧИ",
    ]
    assert all(s.taken_on == date(2026, 4, 10) for s in ex.sections)
    text = render(ex.sections)
    assert "(MCHC)" in text  # перенесённое название осталось в таблице
    assert "Штрихкод" not in text and "Тактика" not in text
    assert_nothing_personal(text)


def test_pcr_passport_and_address_after_table_are_not_sent():
    ex = extract([samples.INTERMEDICUM_PCR])
    [section] = ex.sections
    assert section.taken_on == date(2026, 4, 11)  # дата взятия читается локально
    text = render(ex.sections)
    assert "Не обнаружено" in text
    for word in ("Серия", "Номер документа", "Кем выдан", "Адрес", "Место работы", "телефон"):
        assert word not in text
    assert_nothing_personal(text)


def test_invitro_table_found_and_footer_cut():
    ex = extract([samples.INVITRO_LIKE])
    assert ex.template == "invitro"
    [section] = ex.sections
    assert section.taken_on == date(2026, 2, 20) and section.lab == "Инвитро"
    text = render(ex.sections)
    assert "Ферритин 150" in text
    assert "Исполнитель" not in text and "Сидоров" not in text
    assert_nothing_personal(text)


def test_scan_without_text_has_no_sections():
    ex = extract(["", "  "])
    assert ex.template == "scan" and not ex.has_text and ex.sections == []


def test_page_without_table_has_no_sections():
    assert extract(["Просто письмо без таблицы"]).sections == []


@pytest.mark.parametrize(
    "text, kind",
    [
        ("СНИЛС 123-456-789 01", "СНИЛС"),
        ("Значение 12345678901", "СНИЛС"),
        ("Полис 1111 2222 3333 4444", "номер полиса"),
        ("Документ 45 13 045732", "паспорт"),
        ("Звонить +7 (900) 123-45-67", "телефон"),
        ("Писать на test@example.com", "e-mail"),
        ("Пациент: кто-то", "поле с личными данными"),
        ("Адрес регистрации", "поле с личными данными"),
        ("Гемоглобин ИВАНОВ 120", "ФИО"),
        ("Hb Ivanov 120", "ФИО"),
    ],
)
def test_sensitive_finds(text, kind):
    assert kind in find(text, ["Иванов Пётр Сидорович", "Ivanov Petr"])


@pytest.mark.parametrize(
    "text",
    [
        "Тромбоциты (PLT) 210 187-381 10⁹/л",  # похоже на СНИЛС по форме — это не он
        "Количество лейкоцитов 3,40 10^9/л 4 - 9",
        "Относительная плотность 1.017 Новорожденные: 1.002-1.030",
        "Ферритин (Ferritin) 155.53 15.0-400.0 нг/мл",
        "Абсолютное содержание нейтрофилов 0.75 ▼ 1.80-6.98 10⁹/л",
    ],
)
def test_sensitive_no_false_alarm_on_lab_rows(text):
    assert find(text, OWNER) == []


def test_unknown_form_uses_generic_search():
    page = samples.INVITRO_LIKE.replace("ИНВИТРО", "ЛАБОРАТОРИЯ")
    ex = extract([page])
    assert ex.template == "unknown" and ex.sections[0].lab is None


def w(text, x0, top):
    return {"text": text, "x0": x0, "x1": x0 + 6 * len(text), "top": top}


def test_column_lines_keep_empty_unit_column():
    # Геометрия как у бланка Инвитро: столбцы 22 / 154 / 238 / 306 / 396
    words = [
        w("Пациент:", 20, 100),
        w("Иванов", 80, 100),
        w("Исследование", 22, 189),
        w("Результат", 154, 189),
        w("Единицы", 238, 189),
        w("Референсные", 306, 189),
        w("Комментарий", 396, 189),
        w("значения", 306, 199),
        w("ВИЧ", 20, 214),
        w("1/2", 42, 214),
        w("отрицат.", 154, 215),
        w("отрицательно", 304, 214),
        w("HIV", 390, 214),
        w("Ферритин", 20, 230),
        w("150", 154, 230),
        w("мкг/л", 238, 230),
        w("20", 306, 230),
        w("-", 318, 230),
        w("250", 326, 230),
    ]
    lines = column_lines(words)
    assert lines[0] == "Пациент: Иванов"  # до таблицы — обычный текст
    assert lines[1] == "Исследование | Результат | Единицы | Референсные | Комментарий"
    assert lines[2] == " |  |  | значения"
    assert lines[3] == "ВИЧ 1/2 | отрицат. |  | отрицательно | HIV"
    assert lines[4] == "Ферритин | 150 | мкг/л | 20 - 250"
    table = extract(["\n".join(lines)]).sections[0].lines
    assert table[0].startswith("Исследование") and "Иванов" not in "\n".join(table)
