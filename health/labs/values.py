"""Разбор значений и референсов с бланков, отметка «вне нормы».

Отметку считаем сами: в ЕМИАС стрелок нет, а у частных лабораторий они в разном виде.
Сравниваем только с референсом с того же бланка — никаких своих норм.
"""

import re

_NUM = r"[-+]?\d+(?:[.,]\d+)?"


def number(text: str | None) -> float | None:
    """«264,80» → 264.8, «1.031» → 1.031; «<0.5», «0-1», «Отрицательно» → None."""
    if text is None:
        return None
    cleaned = re.sub(r"[▲▼↑↓*\s]", "", text).replace("−", "-")
    if re.fullmatch(_NUM, cleaned):
        return float(cleaned.replace(",", "."))
    return None


def reference(text: str | None) -> tuple[float | None, float | None]:
    """Границы нормы: «208.3 - 428.4», «4.50-11.00», «<0.14», «> 5», «0»; иначе (None, None).

    Если указаны нормы для детей и взрослых — берём взрослую.
    """
    if not text:
        return None, None
    t = text.replace("−", "-").replace("–", "-").replace("—", "-")
    adult = re.search(r"взросл\w*\s*:?\s*([^;]+)", t, re.IGNORECASE)
    if adult:
        t = adult.group(1)
    t = t.strip().rstrip(";")
    m = re.fullmatch(rf"({_NUM})\s*-\s*({_NUM})", t)
    if m:
        return number(m.group(1)), number(m.group(2))
    m = re.fullmatch(rf"(<|<=|≤|до)\s*({_NUM})", t)
    if m:
        return None, number(m.group(2))
    m = re.fullmatch(rf"(>|>=|≥|от)\s*({_NUM})", t)
    if m:
        return number(m.group(2)), None
    single = number(t)
    if single is not None:
        return None, single  # «0»: норма — не больше этого числа
    return None, None


def flag(value: float | None, low: float | None, high: float | None) -> str | None:
    if value is None:
        return None
    if low is not None and value < low:
        return "low"
    if high is not None and value > high:
        return "high"
    return None
