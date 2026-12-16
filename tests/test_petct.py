"""ПЭТ/КТ: вырезка тела протокола, распознавание, связь очагов, второй источник, страницы."""

import json

import pytest
from fastapi.testclient import TestClient

from health import petct
from health.app import app
from health.export_io import export_all, import_all
from health.labs import pipeline
from health.models import DocStatus, Focus, Lesion, Study
from tests import samples
from tests.test_labs_pipeline import FakeClaude


def reply(mass_size="47*121*95мм", mass_suv="11", node_size="70*73мм", node_suv="6,4", resp=None):
    return {
        "lesions": [
            {
                "region": "Грудная клетка",
                "name": "Образование переднего средостения",
                "size": mass_size,
                "suv": mass_suv,
            },
            {
                "region": "Грудная клетка",
                "name": "Конгломерат паратрахеальных лимфоузлов",
                "size": node_size,
                "suv": node_suv,
            },
        ],
        "conclusion": "ПЭТ/КТ-картина",
        "response": resp,
    }


@pytest.fixture
def pages(monkeypatch):
    content = {"pages": [samples.PETCT_CENTER]}
    monkeypatch.setattr(pipeline, "pdf_pages", lambda data: content["pages"])
    return content


def run(session, claude, data):
    doc, _ = pipeline.ingest(session, data)
    pipeline.process(session, doc, claude)
    return doc


def test_extract_cuts_header_and_reads_fields_locally():
    proto = petct.extract([samples.PETCT_CENTER])
    assert proto.template == "petct-center"
    assert str(proto.taken_on) == "2026-06-10" and proto.glucose == 5.2
    assert proto.liver_suv == 3.0 and proto.pool_suv == 1.0
    assert proto.purpose == "Стадирование"
    text = proto.text
    for secret in ("Иванов", "01.02.1980", "1234567890123456", "Петрова", "+7 916", "Рекомендации"):
        assert secret not in text
    assert "47*121*95мм" in text and "лимфопролиферативного" in text

    emias = petct.extract([samples.PETCT_EMIAS])
    assert emias.template == "petct-emias" and str(emias.taken_on) == "2026-06-10"
    assert "Иванов" not in emias.text and "Название устройства" not in emias.text
    assert emias.text.rstrip().endswith("заболевания.")


def test_dims_and_volume():
    assert petct.dims("17х59х 93мм") == [17, 59, 93]
    assert petct.dims("до 14*16мм") == [14, 16]
    assert petct.dims("2,5х3 см") == [25, 30]
    assert round(petct.volume([47, 121, 95])) == 283
    assert petct.volume([70, 73]) is None


def test_parse_reply_marks_invented_numbers_and_tolerates_backslash():
    sent = petct.extract([samples.PETCT_CENTER]).text
    raw = json.dumps(reply(node_size="71*73мм"), ensure_ascii=False).replace("47*121", "47\\*121")
    assert "47\\*121" in raw  # одна обратная косая черта перед «*», как иногда отвечает Claude
    parsed = petct.parse_reply(raw, sent)
    mass, node = parsed.lesions
    assert mass.dims == [47, 121, 95] and not mass.unverified
    assert node.unverified  # 71*73 в протоколе нет


def test_similarity_links_renamed_nodes():
    class F:
        def __init__(self, name):
            self.name = name

    foci = [F("Образование переднего средостения"), F("Конгломерат паратрахеальных лимфоузлов")]
    assert petct.best_focus("Конгломерат верхних и нижних паратрахеальных л/узлов", foci) is foci[1]
    assert petct.best_focus("Образование переднего средостения", foci) is foci[0]
    assert petct.best_focus("Очаг в печени", foci) is None


def test_pipeline_only_protocol_body_reaches_claude(isolated, pages):
    claude = FakeClaude(reply())
    with isolated() as session:
        doc = run(session, claude, b"%PDF petct 1")
        assert doc.kind == "petct" and doc.status == DocStatus.REVIEW, doc.problem
        [prompt] = claude.prompts
        for secret in ("Иванов", "1234567890123456", "01.02.1980", "Петрова", "Стадирование"):
            assert secret not in prompt
        [study] = doc.studies
        assert str(study.taken_on) == "2026-06-10" and study.liver_suv == 3.0
        assert [x.dims for x in study.lesions] == [[47, 121, 95], [70, 73]]


def test_personal_data_in_body_blocks(isolated, pages):
    pages["pages"] = [
        samples.PETCT_CENTER.replace("Органы грудной", "Иванов Пётр Сидорович\nОрганы грудной")
    ]
    claude = FakeClaude(reply())
    with isolated() as session:
        doc = run(session, claude, b"%PDF petct blocked")
        assert doc.status == DocStatus.BLOCKED and not claude.prompts


def test_confirm_links_foci_and_second_source(isolated, pages):
    with isolated() as session:
        first = run(session, FakeClaude(reply()), b"%PDF petct 1")
        pipeline.confirm(session, first)
        assert session.query(Focus).count() == 2

        pages["pages"] = [samples.PETCT_CENTER_LATER]
        later = run(
            session,
            FakeClaude(
                reply("22*75*93мм", "1,2", "22*41мм", "1,2", "полный метаболический ответ 2DC")
            ),
            b"%PDF petct 2",
        )
        pipeline.confirm(session, later)
        # Узнал очаги по названию при подтверждении — новых не завёл
        assert session.query(Focus).count() == 2

        # Тот же июнь из ЕМИАС — второй источник
        pages["pages"] = [samples.PETCT_EMIAS]
        twin = run(session, FakeClaude(reply(node_suv="6,4")), b"%PDF petct emias")
        assert "вторым источником" in twin.problem
        assert pipeline.compare(session, twin.studies[0]) == []
        pipeline.confirm(session, twin)
        # Основной за июнь — протокол центра, даже подтверждённый раньше ЕМИАС
        assert twin.studies[0].primary is False and session.query(Focus).count() == 2

        dyn = petct.dynamics(session)
        assert [str(d) for d in dyn.dates] == ["2026-06-10", "2026-09-02"]
        mass = dyn.rows[0]
        later_cell = mass.cells[dyn.dates[1]]
        assert later_cell.change == "−72 % объёма"
        assert dyn.rows[1].cells[dyn.dates[1]].change == "−82 % площади"
        model = dyn.model_data()
        assert model[1]["items"][0]["guessed"] is True


def test_pages_render(isolated, pages):
    with isolated() as session:
        doc = run(session, FakeClaude(reply()), b"%PDF petct 1")
        doc_id = doc.id
    client = TestClient(app)
    page = client.get(f"/review/{doc_id}")
    assert page.status_code == 200 and "Дата исследования" in page.text
    with isolated() as session:
        study_lesions = session.query(Study).one().lesions
        ids = [x.id for x in study_lesions]
    form = {
        "s_date": "2026-06-11",
        "s_response": "",
        f"l{ids[0]}_size": "47*121*96мм",
        f"l{ids[0]}_suv": "11",
        f"l{ids[1]}_drop": "1",
    }
    assert (
        client.post(f"/review/{doc_id}/confirm", data=form, follow_redirects=False).status_code
        == 303
    )
    with isolated() as session:
        st = session.query(Study).one()
        assert str(st.taken_on) == "2026-06-11" and len(st.lesions) == 1
        assert st.lesions[0].dims == [47, 121, 96]
    page = client.get("/petct")
    assert page.status_code == 200 and "three.min.js" in page.text and "47*121*96мм" in page.text
    report = client.get("/report/view?days=3650&petct=true")
    assert "ПЭТ/КТ" in report.text and "47*121*96мм" in report.text
    assert "ПЭТ/КТ" in client.get("/report").text


def test_export_import_roundtrip(isolated, pages):
    with isolated() as session:
        pipeline.confirm(session, run(session, FakeClaude(reply()), b"%PDF petct 1"))
        data = export_all(session)
    assert data["format_version"] == 2 and len(data["foci"]) == 2
    with isolated() as session:
        for doc in session.query(pipeline.Document):
            session.delete(doc)
        session.query(Focus).delete()
        session.commit()
        assert import_all(session, data) == (1, 0)
        dyn = petct.dynamics(session)
        assert len(dyn.rows) == 2 and dyn.rows[0].focus.name.startswith("Образование")


def test_all_uploaded_before_confirm_still_links(isolated, pages):
    """Как на DEV: шесть файлов распознаны разом, подтверждены потом — по одному."""
    with isolated() as session:
        june = run(session, FakeClaude(reply()), b"%PDF 1")
        pages["pages"] = [samples.PETCT_CENTER_LATER]
        sept = run(
            session,
            FakeClaude(
                {
                    "lesions": [
                        {
                            "name": "Образование переднего средостения",
                            "size": "22*75*93мм",
                            "suv": "1,2",
                        },
                        {"name": "Паратрахеальные лимфоузлы", "size": "22*41мм", "suv": "1,2"},
                    ]
                }
            ),
            b"%PDF 2",
        )
        pages["pages"] = [samples.PETCT_EMIAS]
        emias_june = run(session, FakeClaude(reply()), b"%PDF 3")
        # ЕМИАС подтверждён первым — но основным станет центр
        pipeline.confirm(session, emias_june)
        pipeline.confirm(session, june)
        pipeline.confirm(session, sept)
        assert session.query(Focus).count() == 2
        assert {(s.document.template, s.primary) for s in session.query(Study)} == {
            ("petct-emias", False),
            ("petct-center", True),
        }
        dyn = petct.dynamics(session)
        assert [len(r.cells) for r in dyn.rows] == [2, 2]


def test_repair_and_merge(isolated, pages):
    with isolated() as session:
        pages["pages"] = [samples.PETCT_EMIAS]
        emias = run(session, FakeClaude(reply()), b"%PDF 3")
        pages["pages"] = [samples.PETCT_CENTER]
        center = run(session, FakeClaude(reply()), b"%PDF 1")
        for doc in (emias, center):
            for lesion in doc.studies[0].lesions:
                lesion.new_focus = True  # как было до исправления: всё — новые очаги
            pipeline.confirm(session, doc)
        emias.studies[0].primary, center.studies[0].primary = True, False
        session.commit()
        assert session.query(Focus).count() == 4
        petct.repair(session)
        assert session.query(Focus).count() == 2
        assert center.studies[0].primary and not emias.studies[0].primary
        a, b = [f.id for f in session.query(Focus)]
    client = TestClient(app)
    # оба очага описаны 10.06 — объединять не с чем, меню нет
    assert "Это тот же очаг, что" not in client.get("/petct").text
    # оба очага описаны в одном исследовании — разные очаги, объединять нельзя
    r = client.post("/petct/merge", data={"source": b, "target": str(a)}, follow_redirects=False)
    assert "refused=1" in r.headers["location"]
    assert "разные очаги" in client.get("/petct?refused=1").text
    with isolated() as session:
        assert session.query(Focus).count() == 2


def test_move_description(isolated, pages):
    with isolated() as session:
        pages["pages"] = [samples.PETCT_CENTER]
        june = run(session, FakeClaude(reply()), b"%PDF 1")
        pipeline.confirm(session, june)
        pages["pages"] = [samples.PETCT_CENTER_LATER]
        later = run(session, FakeClaude(reply()), b"%PDF 2")
        pipeline.confirm(session, later)
        lesion = later.studies[0].lesions[0]
        source, day = lesion.focus_id, later.studies[0].taken_on
        taken = {x.focus_id for x in later.studies[0].lesions}
        extra = Focus(name="Пустой очаг", position=99)
        session.add(extra)
        session.commit()
        other = extra.id
        busy = next(f for f in taken if f != source)
        foci = session.query(Focus).count()
    client = TestClient(app)
    r = client.post(
        "/petct/move",
        data={"source": source, "taken_on": day.isoformat(), "target": other},
        follow_redirects=False,
    )
    assert "refused" not in r.headers["location"]
    with isolated() as session:
        assert session.get(Lesion, lesion.id).focus_id == other
        assert session.query(Focus).count() == foci
    # у очага уже есть описание за эту дату — отказ
    r = client.post(
        "/petct/move",
        data={"source": other, "taken_on": day.isoformat(), "target": busy},
        follow_redirects=False,
    )
    assert "refused=1" in r.headers["location"]


def test_personal_boxes(monkeypatch):
    """Маска оригинала: строка с полем личных данных закрыта целиком, ФИО — по словам."""
    import contextlib

    from health.labs import extract

    def w(text, x0, top):
        return {"text": text, "x0": x0, "x1": x0 + 40, "top": top, "bottom": top + 10}

    words = [
        w("Пациент:", 10, 10),
        w("Сидоров", 60, 10),  # поле — вся строка
        w("Врач", 10, 30),
        w("Петров", 60, 30),
        w("Сидоров", 110, 30),  # ФИО владельца — слово
        w("Гемоглобин", 10, 50),
        w("127", 60, 50),  # обычная строка — без маски
    ]

    class Page:
        def extract_words(self, **_):
            return words

    class Pdf:
        pages = [Page()]

    monkeypatch.setattr(extract.pdfplumber, "open", lambda _: contextlib.nullcontext(Pdf()))
    boxes = extract.personal_boxes(b"", 0, ["Сидоров Иван"])
    assert (10, 10, 100, 20) in boxes
    assert (110, 30, 150, 40) in boxes
    assert len(boxes) == 2
