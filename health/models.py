"""Таблицы базы данных.

0.1.0 — только каркас: таблиц предметной области ещё нет. Анализы появятся в 0.2.0.
"""

from health.db import Base, UtcDateTime, utcnow

__all__ = ["Base", "UtcDateTime", "utcnow"]
