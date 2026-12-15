"""Второй барьер: проверка текста перед отправкой наружу.

Если в вырезанной таблице нашлось хоть что-то похожее на личные данные, документ блокируется
целиком: текст не «чистится» и никуда не уходит. Возвращаются только виды находок —
сами значения не сохраняются и не показываются.
"""

import re

PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    # 123-456-789 01 или 11 цифр подряд. «210 187-381 10⁹/л» (тромбоциты и норма) — не СНИЛС
    ("СНИЛС", re.compile(r"(?<![\d.,])(\d{3}-\d{3}-\d{3}[ -]\d{2}|\d{11})(?![\d.,])")),
    ("номер полиса", re.compile(r"(?<!\d)\d{4}\s?\d{4}\s?\d{4}\s?\d{4}(?!\d)")),
    ("паспорт", re.compile(r"(?<![\d.,])\d{2}\s?\d{2}\s?№?\s?\d{6}(?![\d.,])")),
    (
        "телефон",
        re.compile(r"(?:\+7|(?<!\d)8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)"),
    ),
    ("e-mail", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")),
    (
        "поле с личными данными",
        re.compile(
            r"(?i)(пациент|ф\.\s?и\.\s?о|\bфио\b|дата рождения|\bд\.\s?р\.|\bг\.\s?р\.|снилс"
            r"|полис|паспорт|серия документа|номер документа|кем выдан|адрес|место работы"
            r"|телефон|e-?mail)"
        ),
    ),
)


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def find(text: str, owner_names: list[str]) -> list[str]:
    """Виды найденных личных данных (без самих значений). Пусто — можно отправлять."""
    kinds = [kind for kind, pattern in PATTERNS if pattern.search(text)]
    words = set(re.findall(r"\w+", _norm(text)))
    for name in owner_names:
        for part in re.findall(r"\w+", _norm(name)):
            if len(part) >= 3 and part in words:
                kinds.append("ФИО")
                break
        if "ФИО" in kinds:
            break
    return kinds
