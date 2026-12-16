"""Таблицы базы данных.

lab-tracker: документ (загруженный PDF) → исследования (панели: ОАК, ОАМ…) → результаты.
Показатель — запись справочника, к которой привязываются результаты разных лабораторий.

В базе нет ФИО, даты рождения, полиса и других данных, по которым можно узнать человека:
из документа берётся только таблица результатов. Имя исходного файла тоже не хранится
(у частных лабораторий в нём бывает фамилия).
"""

import enum
from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, Enum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from health.db import Base, UtcDateTime, utcnow

__all__ = [
    "Base",
    "UtcDateTime",
    "utcnow",
    "DocStatus",
    "Document",
    "Panel",
    "Result",
    "Parameter",
    "LlmCall",
    "Study",
    "Lesion",
    "Focus",
]


def str_enum(enum_class: type[enum.StrEnum]) -> Enum:
    """Enum, который хранит в базе значения ('queued'), а не имена ('QUEUED')."""
    return Enum(
        enum_class,
        native_enum=False,
        length=20,
        values_callable=lambda members: [m.value for m in members],
    )


class DocStatus(enum.StrEnum):
    QUEUED = "queued"  # загружен, ждёт распознавания
    PROCESSING = "processing"  # распознаётся
    REVIEW = "review"  # распознан, ждёт проверки
    BLOCKED = "blocked"  # в таблице нашлись личные данные или таблица не найдена — не отправлен
    ERROR = "error"  # распознавание не удалось
    CONFIRMED = "confirmed"  # проверен, оригинал удалён


class Document(Base):
    __tablename__ = "document"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Контрольная сумма файла: повторная загрузка того же PDF узнаётся и после удаления оригинала
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[DocStatus] = mapped_column(str_enum(DocStatus), default=DocStatus.QUEUED)
    # labs — анализы; petct — протокол ПЭТ/КТ
    kind: Mapped[str] = mapped_column(String(10), default="labs", server_default="labs")
    # emias / intermedicum / unknown — по виду бланка
    template: Mapped[str | None] = mapped_column(String(30))
    # Название для списка: первое исследование документа («Клинический анализ крови»)
    title: Mapped[str | None] = mapped_column(String(200))
    size: Mapped[int] = mapped_column(Integer)
    uploaded_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # Зашифрованный оригинал есть, пока документ не подтверждён
    has_file: Mapped[bool] = mapped_column(Boolean, default=True)
    # Ровно то, что ушло (или ушло бы) в Claude: только таблицы результатов
    sent_text: Mapped[str | None] = mapped_column(Text)
    # Почему заблокирован или не распознан — для пользователя
    problem: Mapped[str | None] = mapped_column(Text)

    panels: Mapped[list["Panel"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", order_by="Panel.position"
    )
    studies: Mapped[list["Study"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class Panel(Base):
    """Одно исследование в документе: ОАК, ОАМ, мочевая кислота…"""

    __tablename__ = "panel"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(200))
    # Дата взятия биоматериала (или регистрации заказа, если взятия на бланке нет)
    taken_on: Mapped[date | None] = mapped_column(Date)
    lab: Mapped[str | None] = mapped_column(String(100))

    document: Mapped[Document] = relationship(back_populates="panels")
    results: Mapped[list["Result"]] = relationship(
        back_populates="panel", cascade="all, delete-orphan", order_by="Result.position"
    )


class Result(Base):
    __tablename__ = "result"

    id: Mapped[int] = mapped_column(primary_key=True)
    panel_id: Mapped[int] = mapped_column(ForeignKey("panel.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    parameter_id: Mapped[int | None] = mapped_column(ForeignKey("parameter.id"))
    # Как на бланке
    raw_name: Mapped[str] = mapped_column(String(300))
    raw_value: Mapped[str] = mapped_column(String(100))
    unit: Mapped[str | None] = mapped_column(String(50))
    ref_text: Mapped[str | None] = mapped_column(String(200))
    note: Mapped[str | None] = mapped_column(String(300))
    # Разобранное: число (если значение числовое) и границы референса
    value: Mapped[float | None] = mapped_column(Float)
    ref_low: Mapped[float | None] = mapped_column(Float)
    ref_high: Mapped[float | None] = mapped_column(Float)
    # "low" / "high" / None — относительно референса с того же бланка
    flag: Mapped[str | None] = mapped_column(String(10))

    panel: Mapped[Panel] = relationship(back_populates="results")
    parameter: Mapped["Parameter | None"] = relationship()


class Parameter(Base):
    """Показатель справочника: «Гемоглобин» (HGB), группа ОАК, единица г/л."""

    __tablename__ = "parameter"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    short: Mapped[str | None] = mapped_column(String(30))
    group: Mapped[str] = mapped_column(String(50), default="Прочее")
    unit: Mapped[str | None] = mapped_column(String(50))
    # Названия на бланках разных лабораторий (в нормализованном виде)
    synonyms: Mapped[list[str]] = mapped_column(JSON, default=list)
    watched: Mapped[bool] = mapped_column(Boolean, default=False)
    # Порог «резкого изменения» к прошлому значению, %; None — общий (50 %)
    change_threshold: Mapped[float | None] = mapped_column(Float)
    # Добавлен автоматически при подтверждении (нет в стартовом справочнике)
    auto: Mapped[bool] = mapped_column(Boolean, default=False)


class LlmCall(Base):
    """Каждый вызов Claude: для дневного лимита и диагностики. Текста здесь нет."""

    __tablename__ = "llm_call"

    id: Mapped[int] = mapped_column(primary_key=True)
    called_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    document_id: Mapped[int | None] = mapped_column(Integer)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    seconds: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(String(300))


class Focus(Base):
    """Один и тот же очаг в разных исследованиях: «Образование переднего средостения»."""

    __tablename__ = "focus"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)


class Study(Base):
    """Исследование ПЭТ/КТ из одного документа. Одна дата может прийти из двух источников
    (центр и ЕМИАС): основное — подтверждённое первым, остальные — для сверки."""

    __tablename__ = "study"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"))
    taken_on: Mapped[date | None] = mapped_column(Date)
    primary: Mapped[bool] = mapped_column(Boolean, default=True)
    purpose: Mapped[str | None] = mapped_column(String(120))
    glucose: Mapped[float | None] = mapped_column(Float)
    liver_suv: Mapped[float | None] = mapped_column(Float)
    pool_suv: Mapped[float | None] = mapped_column(Float)
    conclusion: Mapped[str | None] = mapped_column(Text)
    # Оценка ответа, как в протоколе: «полный метаболический ответ 2DC», «Deauville 2»
    response: Mapped[str | None] = mapped_column(String(200))

    document: Mapped[Document] = relationship(back_populates="studies")
    lesions: Mapped[list["Lesion"]] = relationship(
        back_populates="study", cascade="all, delete-orphan", order_by="Lesion.position"
    )


class Lesion(Base):
    """Очаг в одном исследовании: размеры и SUVmax как в протоколе."""

    __tablename__ = "lesion"

    id: Mapped[int] = mapped_column(primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("study.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    focus_id: Mapped[int | None] = mapped_column(ForeignKey("focus.id"))
    region: Mapped[str | None] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(300))
    raw_size: Mapped[str | None] = mapped_column(String(60))
    # Размеры в мм в порядке протокола (2 или 3 числа)
    dims: Mapped[list[float]] = mapped_column(JSON, default=list)
    raw_suv: Mapped[str | None] = mapped_column(String(30))
    suv: Mapped[float | None] = mapped_column(Float)
    unverified: Mapped[bool] = mapped_column(Boolean, default=False)

    study: Mapped[Study] = relationship(back_populates="lesions")
    focus: Mapped[Focus | None] = relationship()
