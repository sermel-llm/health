"""Путь документа целиком: загрузка → вырезка → проверка → (подставной) Claude → проверка → данные.

PDF подменяется текстом выдуманных бланков (pdf_pages), Claude — подставным объектом,
который запоминает всё, что ему отправили.
"""

import json

import pytest
from fastapi.testclient import TestClient

from health import storage
from health.app import app
from health.labs import llm, pipeline
from health.models import DocStatus, Document, Parameter
from tests import samples

PDF = b"%PDF-1.4 fake emias cbc"

CBC_REPLY = {
    "sections": [
        {
            "n": 1,
            "rows": [
                {"name": "Гемоглобин общий", "value": "118", "unit": "г/л", "ref": "130 - 160"},
                {
                    "name": "Количество эритроцитов",
                    "value": "4,21",
                    "unit": "10^12/л",
                    "ref": "4 - 5",
                },
                {
                    "name": "Количество тромбоцитов",
                    "value": "301",
                    "unit": "10^9/л",
                    "ref": "180 - 320",
                    "note": "Выполнен на анализаторе",
                },
                {
                    "name": "Количество лейкоцитов",
                    "value": "2,70",
                    "unit": "10^9/л",
                    "ref": "4 - 9",
                },
                {
                    "name": "Общий объем тромбоцитов в крови (тромбокрит, PСT)",
                    "value": "0,251",
                    "unit": "%",
                    "ref": "0.1 - 0.5",
                },
                {
                    "name": "Абсолютное количество нейтрофилов",
                    "value": "1,10",
                    "unit": "10^9/л",
                    "ref": "2 - 7.5",
                },
            ],
        }
    ]
}


class FakeClaude:
    def __init__(self, reply=CBC_REPLY, error=None):
        self.reply, self.error, self.prompts = reply, error, []

    def ask(self, system, prompt):
        self.prompts.append(system + "\n" + prompt)
        if self.error:
            raise self.error
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply)


@pytest.fixture
def pages(monkeypatch):
    """Какой «PDF» загружен — такой текст и прочитается."""
    content = {"pages": [samples.EMIAS_CBC]}
    monkeypatch.setattr(pipeline, "pdf_pages", lambda data: content["pages"])
    return content


def ingest_and_process(session, backend, data=PDF):
    doc, created = pipeline.ingest(session, data)
    assert created
    pipeline.process(session, doc, backend)
    return doc


def test_emias_cbc_recognized_flags_and_dictionary(isolated, pages):
    claude = FakeClaude()
    with isolated() as session:
        doc = ingest_and_process(session, claude)
        assert doc.status == DocStatus.REVIEW and doc.problem is None
        assert doc.template == "emias" and doc.title.startswith("Клинический анализ крови")
        [panel] = doc.panels
        assert panel.lab == "ЕМИАС" and str(panel.taken_on) == "2026-03-05"
        rows = {r.parameter.code: r for r in panel.results}
        assert rows["HGB"].value == 118 and rows["HGB"].flag == "low"
        assert rows["RBC"].value == 4.21 and rows["RBC"].flag is None
        assert rows["WBC"].flag == "low"
        assert rows["PCT"].value == 0.251
        assert rows["PLT"].note == "Выполнен на анализаторе"


def test_nothing_personal_reaches_claude(isolated, pages):
    pages["pages"] = [samples.INTERMEDICUM_P1, samples.INTERMEDICUM_P2]
    claude = FakeClaude(
        {
            "sections": [
                {
                    "n": 1,
                    "rows": [
                        {
                            "name": "Гемоглобин (Hb)",
                            "value": "125.00",
                            "unit": "г/л",
                            "ref": "132.00-173.00",
                        }
                    ],
                }
            ]
        }
    )
    with isolated() as session:
        doc = ingest_and_process(session, claude)
        [prompt] = claude.prompts
        for value in samples.PERSONAL:
            assert value not in prompt, value
        assert doc.sent_text in prompt  # на экране проверки — ровно то, что ушло


def test_owner_name_inside_table_blocks_document(isolated, pages):
    pages["pages"] = [samples.EMIAS_CBC.replace("Гемоглобин общий", "Гемоглобин Иванов")]
    claude = FakeClaude()
    with isolated() as session:
        doc = ingest_and_process(session, claude)
        assert doc.status == DocStatus.BLOCKED
        assert "ФИО" in doc.problem
        assert claude.prompts == []  # ничего не отправлено
        assert doc.sent_text is None  # и сам текст не сохранён
        assert "Иванов" not in doc.problem


def test_scan_and_unknown_form_blocked_without_sending(isolated, pages):
    claude = FakeClaude()
    with isolated() as session:
        pages["pages"] = [""]
        scan = ingest_and_process(session, claude, b"%PDF scan")
        pages["pages"] = ["Письмо без таблицы"]
        letter = ingest_and_process(session, claude, b"%PDF letter")
        assert scan.status == letter.status == DocStatus.BLOCKED
        assert "Скан" in scan.problem and "не найдена" in letter.problem
        assert claude.prompts == []


def test_claude_inventions_are_marked(isolated, pages):
    reply = json.loads(json.dumps(CBC_REPLY))
    reply["sections"][0]["rows"].append({"name": "Прокальцитонин", "value": "9.99"})
    with isolated() as session:
        doc = ingest_and_process(session, FakeClaude(reply))
        assert doc.status == DocStatus.REVIEW
        assert "нет на бланке дословно: 1" in doc.problem


@pytest.mark.parametrize("reply", ["не JSON", '{"sections": "нет"}', '{"sections": []}'])
def test_bad_reply_is_error(isolated, pages, reply):
    with isolated() as session:
        doc = ingest_and_process(session, FakeClaude(reply))
        assert doc.status == DocStatus.ERROR and doc.problem


def test_auth_error_pauses_queue_instead_of_failing(isolated, pages):
    error = llm.LlmAuthError("Claude не может войти на сервере")
    with isolated() as session:
        doc = ingest_and_process(session, FakeClaude(error=error))
        assert doc.status == DocStatus.QUEUED and "войти" in doc.problem
        assert pipeline.run_queue(isolated, lambda: FakeClaude()) == 0  # на паузе
        assert pipeline.resume(session) == 1
    assert pipeline.run_queue(isolated, lambda: FakeClaude()) == 1
    with isolated() as session:
        assert session.get(Document, doc.id).status == DocStatus.REVIEW


def test_daily_limit_keeps_document_queued(isolated, pages, monkeypatch):
    monkeypatch.setenv("HEALTH_LLM_DAILY_LIMIT", "0")
    from health.settings import get_settings

    get_settings.cache_clear()
    claude = FakeClaude()
    with isolated() as session:
        doc = ingest_and_process(session, claude)
        assert doc.status == DocStatus.QUEUED and "лимит" in doc.problem
        assert claude.prompts == []


def test_storage_is_encrypted_and_original_deleted_on_confirm(isolated, pages):
    with isolated() as session:
        doc = ingest_and_process(session, FakeClaude())
        on_disk = next((storage._files_dir()).glob("*.enc")).read_bytes()
        assert PDF not in on_disk and b"fake emias" not in on_disk
        assert storage.load(doc.sha256) == PDF
        pipeline.confirm(session, doc)
        assert doc.status == DocStatus.CONFIRMED and not doc.has_file
        assert not storage.exists(doc.sha256)
        # Повторная загрузка того же файла узнаётся и после удаления оригинала
        again, created = pipeline.ingest(session, PDF)
        assert again.id == doc.id and not created


def test_confirm_adds_unknown_parameter_to_dictionary(isolated, pages):
    reply = {
        "sections": [
            {
                "n": 1,
                "rows": [
                    {"name": "Гемоглобин общий", "value": "118", "unit": "г/л", "ref": "130 - 160"}
                ],
            }
        ]
    }
    with isolated() as session:
        doc = ingest_and_process(session, FakeClaude(reply))
        result = doc.panels[0].results[0]
        result.parameter = None
        result.raw_name = "Новый показатель лаборатории"
        pipeline.confirm(session, doc)
        param = session.query(Parameter).filter_by(name="Новый показатель лаборатории").one()
        assert param.auto and param.group == "Прочее"


def test_rejects_non_pdf(isolated):
    with isolated() as session, pytest.raises(pipeline.UploadError):
        pipeline.ingest(session, b"<html>not a pdf</html>")


# --- через веб-страницы ---


def test_upload_review_confirm_via_web(isolated, pages):
    client = TestClient(app)
    response = client.post(
        "/upload",
        files=[
            ("files", ("Иванов_анализ.pdf", PDF, "application/pdf")),
            ("files", ("копия.pdf", PDF, "application/pdf")),
            ("files", ("письмо.txt", b"hello", "text/plain")),
        ],
    )
    assert response.status_code == 200
    assert "в очереди на распознавание" in response.text
    assert "уже загружали" in response.text and "это не PDF" in response.text
    with isolated() as session:
        doc = session.query(Document).one()
        assert "Иванов" not in json.dumps([doc.title, doc.sent_text, doc.problem])
        pipeline.process(session, doc, FakeClaude())
        doc_id = doc.id
        hgb = next(r for r in doc.panels[0].results if r.parameter.code == "HGB")
        drop = next(r for r in doc.panels[0].results if r.parameter.code == "PCT")
        hgb_id, drop_id = hgb.id, drop.id

    assert "Проверка" in client.get("/").text
    page = client.get(f"/review/{doc_id}")
    assert page.status_code == 200 and "Что ушло в Claude" in page.text
    original = client.get(f"/review/{doc_id}/file")
    assert original.status_code == 200 and original.content == PDF
    assert original.headers["cache-control"] == "no-store"

    response = client.post(
        f"/review/{doc_id}/confirm",
        data={
            f"r{hgb_id}_name": "Гемоглобин общий",
            f"r{hgb_id}_value": "128",
            f"r{hgb_id}_unit": "г/л",
            f"r{hgb_id}_ref": "130 - 160",
            f"r{drop_id}_drop": "1",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    with isolated() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == DocStatus.CONFIRMED and not doc.has_file
        results = {r.parameter.code: r for r in doc.panels[0].results}
        assert results["HGB"].value == 128 and "PCT" not in results
    assert client.get(f"/review/{doc_id}/file").status_code == 404


def test_discard_removes_document_and_file(isolated, pages):
    with isolated() as session:
        doc = ingest_and_process(session, FakeClaude())
        doc_id, digest = doc.id, doc.sha256
    assert TestClient(app).post(f"/review/{doc_id}/discard").status_code == 200
    with isolated() as session:
        assert session.get(Document, doc_id) is None
    assert not storage.exists(digest)


def test_settings_show_privacy_state():
    page = TestClient(app).get("/settings")
    assert "Распознавание и приватность" in page.text
    assert "заданы" in page.text  # HEALTH_OWNER_NAMES в тестах задан


def test_original_pages_render_as_images(isolated, pages):
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    pdf.new_page(595, 842)
    pdf.new_page(595, 842)
    buf = io.BytesIO()
    pdf.save(buf)
    with isolated() as session:
        doc = ingest_and_process(session, FakeClaude(), buf.getvalue())
        doc_id = doc.id
    client = TestClient(app)
    page = client.get(f"/review/{doc_id}")
    assert f"/review/{doc_id}/page/2.png" in page.text
    image = client.get(f"/review/{doc_id}/page/1.png")
    assert image.status_code == 200 and image.content.startswith(b"\x89PNG")
    assert image.headers["cache-control"] == "no-store"
    assert client.get(f"/review/{doc_id}/page/3.png").status_code == 404


def test_redownloaded_document_is_flagged_as_duplicate(isolated, pages):
    with isolated() as session:
        first = ingest_and_process(session, FakeClaude())
        pipeline.confirm(session, first)
        # Тот же анализ, но файл скачан ещё раз — байты другие
        second = ingest_and_process(session, FakeClaude(), PDF + b" second download")
        assert second.status == DocStatus.REVIEW
        assert f"подтверждённый документ №{first.id}" in second.problem
