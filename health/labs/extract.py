"""Из PDF — только таблицы результатов (белый список).

Шапка бланка (ФИО, дата рождения, полис, паспорт, адрес) и подвал не берутся вовсе:
строки начинают собираться с заголовка таблицы и обрываются на первой служебной строке.
Дата взятия и название исследования читаются отдельно и наружу не отправляются в виде
строк шапки — только как разобранные значения.

Известные бланки:
- ЕМИАС (wkhtmltopdf): одно исследование на документ, таблица «Наименование теста | Результат
  | Ед. изм. | Референсные значения | Примечание»;
- Интермедикум (заказы LUM…/DFF…): несколько исследований в одном PDF, на каждое — строка
  «Штрихкод:» и таблица «Параметр | Результат | Референсные значения | Ед. изм.»;
- остальные — общий поиск строки-заголовка таблицы.
"""

import io
import re
from dataclasses import dataclass, field
from datetime import date

import pdfplumber


@dataclass
class Section:
    title: str
    taken_on: date | None = None
    lab: str | None = None
    lines: list[str] = field(default_factory=list)


@dataclass
class Extracted:
    template: str
    sections: list[Section]
    has_text: bool


# Служебные строки: на них таблица кончается. Сюда же — все поля шапки, чтобы даже при
# странной вёрстке они не попали внутрь таблицы.
STOP = re.compile(
    r"^\s*(\*?Комментарий|Результат лабораторного исследования не является|Тактика обследования"
    r"|Качество исследований|ИТОГОВЫЙ РЕЗУЛЬТАТ|Страница \d|Дата готовности|Дата печати"
    r"|Контактный телефон|Телефон|Время взятия|Дата взятия|Серия документа|Номер документа"
    r"|Кем выдан|Дата выдачи|Субъект РФ|Адрес|Место работы|Поездки|Наличие контакта"
    r"|Категория пациента|Дата и время готовности|Пациент|Ф\.?\s?И\.?\s?О|Заказ:|Дата рождения"
    r"|ЛПУ:|Врач|Полис|СНИЛС|Паспорт|Наименования МО|Результат выдал|подпись|Штрихкод:"
    r"|Исполнитель|Внимание!|Результаты исследований не являются|стр\.\s*\d|Перейти на"
    r"|Исследование выполнено)",
    re.IGNORECASE,
)
EMIAS_HEADER = re.compile(r"^\s*Наименование теста\b.*Результат", re.IGNORECASE)
INTERMEDICUM_HEADER = re.compile(r"^\s*Параметр\s+Результат", re.IGNORECASE)
GENERIC_HEADER = re.compile(
    r"^\s*(Наименование|Параметр|Исследование|Тест|Показатель)\w*\b.*\bРезультат", re.IGNORECASE
)


def pdf_pages(data: bytes) -> list[str]:
    """Текст страниц. Пустые строки — страница-картинка (скан), ей нужен OCR."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [page.extract_text() or "" for page in pdf.pages]


# Слова в пределах стольких пунктов по вертикали — одна строка; по горизонтали — допуск столбца
LINE_TOLERANCE = 3.0
COLUMN_TOLERANCE = 8.0


def column_lines(words: list[dict]) -> list[str]:
    """Строки страницы; после заголовка таблицы — ячейки через « | » по столбцам заголовка.

    Без этого пустой столбец пропадает: «ВИЧ… отрицат. отрицательно» — и норма выглядит
    как единица измерения. С ним: «ВИЧ… | отрицат. | | отрицательно | …».
    """
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= LINE_TOLERANCE:
            lines[-1].append(w)
        else:
            lines.append([w])
    out: list[str] = []
    columns: list[float] | None = None
    for line in lines:
        line.sort(key=lambda w: w["x0"])
        text = " ".join(w["text"] for w in line)
        if columns is None and GENERIC_HEADER.match(text):
            columns = []
            prev_end = None
            for w in line:
                if prev_end is None or w["x0"] - prev_end > 6:
                    columns.append(w["x0"])
                prev_end = w["x1"]
            out.append(" | ".join(_cells(line, columns)))
            continue
        if columns is None:
            out.append(text)
        else:
            out.append(" | ".join(_cells(line, columns)).rstrip(" |"))
    return out


def _cells(line: list[dict], columns: list[float]) -> list[str]:
    cells: list[list[str]] = [[] for _ in columns]
    for w in line:
        index = 0
        for i, start in enumerate(columns):
            if w["x0"] + COLUMN_TOLERANCE >= start:
                index = i
        cells[index].append(w["text"])
    return [" ".join(c) for c in cells]


def pdf_column_pages(data: bytes) -> list[str]:
    """Текст страниц со столбцами таблицы (для незнакомых бланков и Инвитро)."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [
            "\n".join(column_lines(page.extract_words(keep_blank_chars=False)))
            for page in pdf.pages
        ]


def page_count(data: bytes) -> int:
    import pypdfium2 as pdfium

    return len(pdfium.PdfDocument(data))


def personal_boxes(data: bytes, index: int, owner_names: list[str]) -> list[tuple]:
    """Где на странице личные данные (в пунктах PDF): строки с полями и номерами
    (sensitive.PATTERNS) целиком и отдельные слова из ФИО владельца."""
    import pdfplumber

    from health.labs import sensitive

    name_parts = {
        part
        for name in owner_names
        for part in re.findall(r"\w+", sensitive._norm(name))
        if len(part) >= 3
    }
    boxes = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        words = pdf.pages[index].extract_words(keep_blank_chars=False, use_text_flow=False)
    lines: dict[int, list] = {}
    for w in words:
        lines.setdefault(round(w["top"] / 3), []).append(w)
    for line in lines.values():
        text = " ".join(w["text"] for w in line)
        if any(pattern.search(text) for _, pattern in sensitive.PATTERNS):
            boxes.append(
                (
                    min(w["x0"] for w in line),
                    min(w["top"] for w in line),
                    max(w["x1"] for w in line),
                    max(w["bottom"] for w in line),
                )
            )
            continue
        for w in line:
            if set(re.findall(r"\w+", sensitive._norm(w["text"]))) & name_parts:
                boxes.append((w["x0"], w["top"], w["x1"], w["bottom"]))
    return boxes


def page_png(
    data: bytes, index: int, scale: float = 3.0, mask_names: list[str] | None = None
) -> bytes:
    """Страница PDF картинкой: на экране проверки она читается лучше встроенного просмотрщика.
    mask_names не None — личные данные закрыты плашками (см. personal_boxes)."""
    import pypdfium2 as pdfium
    from PIL import ImageDraw

    pdf = pdfium.PdfDocument(data)
    if not 0 <= index < len(pdf):
        raise IndexError(index)
    image = pdf[index].render(scale=scale).to_pil()
    if mask_names is not None:
        draw = ImageDraw.Draw(image)
        pad = 2
        for x0, top, x1, bottom in personal_boxes(data, index, mask_names):
            draw.rectangle(
                (x0 * scale - pad, top * scale - pad, x1 * scale + pad, bottom * scale + pad),
                fill=(40, 40, 40),
            )
    buf = io.BytesIO()
    image.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _date(pattern: str, text: str) -> date | None:
    m = re.search(pattern, text)
    if not m:
        return None
    day, month, year = (int(x) for x in m.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def detect(pages: list[str]) -> str:
    first = pages[0] if pages else ""
    if "Результат лабораторного исследования" in first and "Наименование теста" in first:
        return "emias"
    if re.search(r"Заказ:\s*[A-Z]{2,4}\d+", first) and "Штрихкод:" in first:
        return "intermedicum"
    if "invitro" in first.lower() or "инвитро" in first.lower():
        return "invitro"
    return "unknown"


def _table(lines: list[str], start: int, header: re.Pattern) -> list[str]:
    """Строки от заголовка (включительно) до первой служебной; повторные заголовки — один раз."""
    out = [lines[start]]
    for line in lines[start + 1 :]:
        # Строка с ячейками может начинаться с пустой: « | | значения»
        if STOP.match(line.lstrip(" |")):
            break
        if header.match(line):
            continue
        out.append(line)
    return out


def _emias(pages: list[str]) -> list[Section]:
    text = "\n".join(pages)
    lines = _lines(text)
    start = next((i for i, line in enumerate(lines) if EMIAS_HEADER.match(line)), None)
    if start is None:
        return []
    title = lines[0]
    taken = _date(r"Дата и время:\s*(\d{2})-(\d{2})-(\d{4})", text)
    return [Section(title, taken, "ЕМИАС", _table(lines, start, EMIAS_HEADER))]


def _intermedicum(pages: list[str]) -> list[Section]:
    sections: list[Section] = []
    for page in pages:
        lines = _lines(page)
        taken = _date(r"Дата взятия биоматериала\s*-\s*(\d{2})\.(\d{2})\.(\d{4})", page) or _date(
            r"Дата регистрации:\s*(\d{2})\.(\d{2})\.(\d{4})", page
        )
        title_lines: list[str] = []
        in_title = False
        i = 0
        while i < len(lines):
            line = lines[i]
            if re.match(r"^(ЛПУ:|Врач:)", line):
                in_title, title_lines = True, []
            elif line.startswith("Штрихкод:"):
                in_title = False
            elif in_title:
                title_lines.append(line)
            elif INTERMEDICUM_HEADER.match(line):
                table = _table(lines, i, INTERMEDICUM_HEADER)
                title = " ".join(title_lines) or "Исследование"
                sections.append(Section(title, taken, "Интермедикум", table))
                i += len(table)
                continue
            i += 1
    return sections


GENERIC_TITLE = "Исследование"


def _generic(pages: list[str], lab: str | None = None) -> list[Section]:
    sections = []
    for page in pages:
        lines = _lines(page)
        for i, line in enumerate(lines):
            if GENERIC_HEADER.match(line):
                taken = _date(
                    r"(?i)дата\s+взятия[^\d]{0,25}(\d{2})\.(\d{2})\.(\d{4})", page
                ) or _date(
                    r"(?i)дата\s+(?:поступления|регистрации)[^\d]{0,25}(\d{2})\.(\d{2})\.(\d{4})",
                    page,
                )
                sections.append(
                    Section(GENERIC_TITLE, taken, lab, _table(lines, i, GENERIC_HEADER))
                )
                break
    return sections


def extract(pages: list[str]) -> Extracted:
    has_text = any(p.strip() for p in pages)
    template = detect(pages) if has_text else "scan"
    if template == "emias":
        sections = _emias(pages)
    elif template == "intermedicum":
        sections = _intermedicum(pages)
    elif template == "invitro":
        sections = _generic(pages, "Инвитро")
    elif template == "unknown":
        sections = _generic(pages)
    else:
        sections = []
    # Секция только с заголовком — пустая таблица
    sections = [s for s in sections if len(s.lines) > 1]
    return Extracted(template, sections, has_text)


def render(sections: list[Section]) -> str:
    """Текст для Claude: номер и название исследования + строки таблицы. Больше ничего."""
    parts = []
    for n, s in enumerate(sections, 1):
        body = "\n".join(s.lines)
        parts.append(f'<section n="{n}" title="{s.title}">\n{body}\n</section>')
    return "\n\n".join(parts)
