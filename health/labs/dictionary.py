"""Справочник показателей и сопоставление названий с бланков.

У разных лабораторий один показатель называется по-разному: «Количество лейкоцитов» (ЕМИАС)
и «Общее количество лейкоцитов (WBC)» (Интермедикум). Справочник сводит их к одному коду,
чтобы динамика строилась по всем лабораториям сразу.

Мочевые показатели ищутся только в исследованиях мочи: «Лейкоциты» в ОАМ — это не
лейкоциты крови.
"""

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from health.models import Parameter

URINE_GROUP = "ОАМ"


@dataclass(frozen=True)
class Seed:
    code: str
    name: str
    short: str | None
    group: str
    unit: str | None
    synonyms: tuple[str, ...] = field(default=())


def _s(code, name, short, group, unit, *synonyms) -> Seed:
    return Seed(code, name, short, group, unit, (name, *synonyms))


SEEDS: tuple[Seed, ...] = (
    # --- Общий анализ крови ---
    _s("HGB", "Гемоглобин", "HGB", "ОАК", "г/л", "Гемоглобин общий", "Гемоглобин (Hb)"),
    _s(
        "RBC",
        "Эритроциты",
        "RBC",
        "ОАК",
        "10^12/л",
        "Количество эритроцитов",
        "Общее количество эритроцитов (RBC)",
    ),
    _s("HCT", "Гематокрит", "HCT", "ОАК", "%", "Гематокрит (Ht)"),
    _s("MCV", "Средний объём эритроцита", "MCV", "ОАК", "фл", "Средний объем эритроцита"),
    _s("MCH", "Среднее содержание гемоглобина в эритроците", "MCH", "ОАК", "пг"),
    _s(
        "MCHC",
        "Средняя концентрация гемоглобина в эритроците",
        "MCHC",
        "ОАК",
        "г/л",
        "Средняя концентрация гемоглобина в эритроцитах",
    ),
    _s(
        "RDW",
        "Ширина распределения эритроцитов",
        "RDW",
        "ОАК",
        "%",
        "Ширина распределения эритроцитов по объему",
        "Распределение эритроцитов по объему",
        "RDW CV",
    ),
    _s("PLT", "Тромбоциты", "PLT", "ОАК", "10^9/л", "Количество тромбоцитов"),
    _s("MPV", "Средний объём тромбоцитов", "MPV", "ОАК", "фл", "Средний объем тромбоцитов в крови"),
    _s(
        "PDW",
        "Ширина распределения тромбоцитов",
        "PDW",
        "ОАК",
        "%",
        "Ширина распределения тромбоцитов по объему",
    ),
    _s("PCT", "Тромбокрит", "PCT", "ОАК", "%", "Общий объем тромбоцитов в крови (тромбокрит, PCT)"),
    _s(
        "WBC",
        "Лейкоциты",
        "WBC",
        "ОАК",
        "10^9/л",
        "Количество лейкоцитов",
        "Общее количество лейкоцитов",
    ),
    _s("NEU_P", "Нейтрофилы, %", "NEU%", "ОАК", "%", "Относительное количество нейтрофилов"),
    _s("BAND_P", "Палочкоядерные нейтрофилы, %", None, "ОАК", "%", "Палочкоядерные нейтрофилы"),
    _s("SEG_P", "Сегментоядерные нейтрофилы, %", None, "ОАК", "%", "Сегментоядерные нейтрофилы"),
    _s(
        "LYM_P",
        "Лимфоциты, %",
        "LYM%",
        "ОАК",
        "%",
        "Относительное количество лимфоцитов",
        "Лимфоциты",
    ),
    _s(
        "MON_P", "Моноциты, %", "MON%", "ОАК", "%", "Относительное количество моноцитов", "Моноциты"
    ),
    _s(
        "EOS_P",
        "Эозинофилы, %",
        "EOS%",
        "ОАК",
        "%",
        "Относительное количество эозинофилов",
        "Эозинофилы",
    ),
    _s(
        "BAS_P", "Базофилы, %", "BAS%", "ОАК", "%", "Относительное количество базофилов", "Базофилы"
    ),
    _s(
        "NEU_A",
        "Нейтрофилы, абс.",
        "NEU#",
        "ОАК",
        "10^9/л",
        "Абсолютное количество нейтрофилов",
        "Абсолютное содержание нейтрофилов",
    ),
    _s(
        "LYM_A",
        "Лимфоциты, абс.",
        "LYM#",
        "ОАК",
        "10^9/л",
        "Абсолютное количество лимфоцитов",
        "Абсолютное содержание лимфоцитов",
    ),
    _s(
        "MON_A",
        "Моноциты, абс.",
        "MON#",
        "ОАК",
        "10^9/л",
        "Абсолютное количество моноцитов",
        "Абсолютное содержание моноцитов",
    ),
    _s(
        "EOS_A",
        "Эозинофилы, абс.",
        "EOS#",
        "ОАК",
        "10^9/л",
        "Абсолютное количество эозинофилов",
        "Абсолютное содержание эозинофилов",
    ),
    _s(
        "BAS_A",
        "Базофилы, абс.",
        "BAS#",
        "ОАК",
        "10^9/л",
        "Абсолютное количество базофилов",
        "Абсолютное содержание базофилов",
    ),
    _s("ESR", "СОЭ", "ESR", "ОАК", "мм/ч", "Скорость оседания эритроцитов"),
    # --- Биохимия ---
    _s("ALT", "АЛТ", "ALT", "Биохимия", "Ед/л", "Аланинаминотрансфераза"),
    _s("AST", "АСТ", "AST", "Биохимия", "Ед/л", "Аспартатаминотрансфераза"),
    _s("BIL_T", "Билирубин общий", None, "Биохимия", "мкмоль/л"),
    _s("BIL_D", "Билирубин прямой", None, "Биохимия", "мкмоль/л"),
    _s("CREA", "Креатинин", None, "Биохимия", "мкмоль/л"),
    _s("UREA", "Мочевина", None, "Биохимия", "ммоль/л"),
    _s("URIC", "Мочевая кислота", None, "Биохимия", "мкмоль/л"),
    _s("GLU", "Глюкоза", None, "Биохимия", "ммоль/л"),
    _s("K", "Калий", "K", "Биохимия", "ммоль/л", "Калий общий"),
    _s("NA", "Натрий", "Na", "Биохимия", "ммоль/л", "Натрий общий"),
    _s("LDH", "ЛДГ", "LDH", "Биохимия", "Ед/л", "Лактатдегидрогеназа"),
    _s(
        "CRP",
        "С-реактивный белок",
        "СРБ",
        "Биохимия",
        "мг/л",
        "СРБ",
        "CRP",
        "Определение белков острой фазы С-реактивный белок",
        "С-реактивный белок, ультрачувствительный метод",
    ),
    _s("CA", "Кальций общий", "Ca", "Биохимия", "ммоль/л", "Кальций"),
    _s("PROT", "Общий белок", None, "Биохимия", "г/л", "Белок общий"),
    _s("ALB", "Альбумин", None, "Биохимия", "г/л"),
    _s("ALP", "Щелочная фосфатаза", "ALP", "Биохимия", "Ед/л"),
    _s("GGT", "ГГТ", "GGT", "Биохимия", "Ед/л", "Гамма-глутамилтрансфераза"),
    _s("FE", "Железо", "Fe", "Биохимия", "мкмоль/л", "Железо сывороточное"),
    _s("FERR", "Ферритин", None, "Биохимия", "мкг/л"),
    # --- Коагулограмма ---
    _s("APTT", "АЧТВ", "APTT", "Коагулограмма", "с"),
    _s("PT", "Протромбиновое время", "PT", "Коагулограмма", "с"),
    _s("INR", "МНО", "INR", "Коагулограмма", None),
    _s("PTI", "Протромбиновый индекс", "ПТИ", "Коагулограмма", "%"),
    _s("QUICK", "Протромбин по Квику", None, "Коагулограмма", "%"),
    _s("FIB", "Фибриноген", None, "Коагулограмма", "г/л", "Концентрация фибриногена"),
    _s("TT", "Тромбиновое время", "TT", "Коагулограмма", "с"),
    # --- Общий анализ мочи ---
    _s("U_COLOR", "Цвет", None, URINE_GROUP, None),
    _s("U_CLARITY", "Прозрачность", None, URINE_GROUP, None),
    _s("U_SG", "Удельный вес", None, URINE_GROUP, None, "Относительная плотность"),
    _s("U_PH", "pH", None, URINE_GROUP, None),
    _s("U_PRO", "Белок", None, URINE_GROUP, "г/л", "Белок полуколичественно"),
    _s("U_GLU", "Глюкоза", None, URINE_GROUP, "ммоль/л", "Глюкоза полуколичественно"),
    _s("U_KET", "Кетоновые тела", None, URINE_GROUP, "ммоль/л", "Кетоновые тела качественно"),
    _s("U_BIL", "Билирубин", None, URINE_GROUP, None, "Билирубин полуколичественно"),
    _s("U_UBG", "Уробилиноген", None, URINE_GROUP, "мкмоль/л", "Уробилиноген количественно"),
    _s("U_NIT", "Нитриты", None, URINE_GROUP, None),
    _s("U_BLD", "Кровь", None, URINE_GROUP, None, "Кровь качественно", "Реакция на кровь"),
    _s(
        "U_LEU_EST",
        "Лейкоцитарная эстераза",
        None,
        URINE_GROUP,
        None,
        "Лейкоциты полуколичественно",
    ),
    _s("U_RBC", "Эритроциты", None, URINE_GROUP, None, "Эритроциты неизмененные"),
    _s("U_RBC_CH", "Эритроциты изменённые", None, URINE_GROUP, None, "Эритроциты измененные"),
    _s("U_LEU", "Лейкоциты", None, URINE_GROUP, None),
    _s(
        "U_EPI_SQ",
        "Плоский эпителий",
        None,
        URINE_GROUP,
        None,
        "Эпителий плоский",
        "Клетки плоского эпителия",
    ),
    _s(
        "U_EPI_TR",
        "Переходный эпителий",
        None,
        URINE_GROUP,
        None,
        "Эпителий переходной",
        "Клетки переходного эпителия",
    ),
    _s("U_EPI_REN", "Почечный эпителий", None, URINE_GROUP, None, "Клетки почечного эпителия"),
    _s("U_CAST", "Цилиндры", None, URINE_GROUP, None),
    _s("U_CAST_PATH", "Цилиндры патологические", None, URINE_GROUP, None),
    _s("U_BACT", "Бактерии", None, URINE_GROUP, None),
    _s("U_YEAST", "Дрожжевые клетки", None, URINE_GROUP, None, "Почкующиеся дрожжевые клетки"),
    _s("U_MUC", "Слизь", None, URINE_GROUP, None),
    _s("U_CRYST", "Кристаллы", None, URINE_GROUP, None, "Соли"),
    _s("U_SPERM", "Сперматозоиды", None, URINE_GROUP, None),
)

# Латинские буквы, похожие на кириллические (в бланках встречается «PСT» с русской «С»)
_LOOKALIKE = str.maketrans("асеорхукмнтв", "aceopxykmhtb")


def normalize(name: str) -> str:
    """«Гемоглобин (Hb)» → «гемоглобин hb»: регистр, ё, знаки и лишние пробелы не важны."""
    text = name.lower().replace("ё", "е")
    text = re.sub(r"[^\w%#]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _without_brackets(name: str) -> str:
    return normalize(re.sub(r"\([^)]*\)", " ", name))


def _bracket_codes(name: str) -> list[str]:
    """Сокращения в скобках: «(WBC)», «(RDW CV)», «(тромбокрит, PСT)» → wbc, rdw cv, pct…"""
    codes = []
    for inside in re.findall(r"\(([^)]*)\)", name):
        for part in inside.split(","):
            part = normalize(part)
            if part:
                codes.append(part)
                codes.append(part.translate(_LOOKALIKE))
    return codes


def is_urine(panel_title: str) -> bool:
    """Исследование мочи: «Клинический анализ мочи», «ОБЩИЙ АНАЛИЗ МОЧИ», «белок в моче».
    Не «Мочевая кислота» и не «Мочевина» — это биохимия крови."""
    return bool(re.search(r"\bмоч(а|и|у|ой|е)\b", panel_title.lower()))


def sync_dictionary(session: Session) -> None:
    """Стартовый справочник в базе: добавляет новые показатели и синонимы, правки не трогает."""
    existing = {p.code: p for p in session.scalars(select(Parameter))}
    for seed in SEEDS:
        synonyms = sorted({normalize(s) for s in seed.synonyms})
        param = existing.get(seed.code)
        if param is None:
            session.add(
                Parameter(
                    code=seed.code,
                    name=seed.name,
                    short=seed.short,
                    group=seed.group,
                    unit=seed.unit,
                    synonyms=synonyms,
                )
            )
        else:
            missing = [s for s in synonyms if s not in (param.synonyms or [])]
            if missing:
                param.synonyms = sorted({*(param.synonyms or []), *missing})
    session.commit()


def match(
    session: Session, raw_name: str, panel_title: str, include_auto: bool = True
) -> Parameter | None:
    """Показатель справочника для названия с бланка или None, если такого нет."""
    urine = is_urine(panel_title)
    candidates = [
        p
        for p in session.scalars(select(Parameter))
        if (include_auto or not p.auto)
        and ((p.group == URINE_GROUP) == urine or (p.auto and p.group == "Прочее"))
    ]
    full, bare = normalize(raw_name), _without_brackets(raw_name)
    for key in (full, bare):
        for p in candidates:
            if key in (p.synonyms or []):
                return p
    codes = _bracket_codes(raw_name)
    for p in candidates:
        short = normalize(p.short or "")
        if short and (short in codes or short.translate(_LOOKALIKE) in codes):
            return p
        if any(normalize(s) in codes for s in (p.synonyms or [])):
            return p
    return None


def rematch_auto(session: Session) -> int:
    """Перепривязать результаты автоматически добавленных показателей, если справочник
    теперь их знает (или если группа была определена неверно). Возвращает число перепривязок."""
    from health.models import Result

    moved = 0
    autos = session.scalars(select(Parameter).where(Parameter.auto)).all()
    for param in autos:
        results = session.scalars(select(Result).where(Result.parameter_id == param.id)).all()
        for result in results:
            title = result.panel.title
            known = match(session, result.raw_name, title, include_auto=False)
            if known is not None:
                result.parameter = known
                moved += 1
        remaining = [r for r in results if r.parameter_id == param.id and r.parameter is param]
        if not remaining:
            session.delete(param)
            continue
        urine = any(is_urine(r.panel.title) for r in remaining)
        group = URINE_GROUP if urine else "Прочее"
        if param.group != group:
            param.group = group
    session.commit()
    return moved
