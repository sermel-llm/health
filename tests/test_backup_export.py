"""Резервные копии и экспорт/импорт: ничего не теряется, незашифрованное не уходит наружу."""

import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pyrage import x25519

from health import backup, export_io
from health.app import app
from health.models import DocStatus, Document, Parameter
from health.settings import get_settings
from tests.test_labs_series import add


def test_plain_backup_is_valid_sqlite(isolated):
    path = backup.run_backup()
    assert path.name.startswith("health-") and path.suffix == ".db"
    with sqlite3.connect(path) as db:
        assert db.execute("select count(*) from parameter").fetchone()[0] > 50


def test_encrypted_backup(isolated, monkeypatch):
    identity = x25519.Identity.generate()
    monkeypatch.setenv("HEALTH_BACKUP_AGE_RECIPIENT", str(identity.to_public()))
    get_settings.cache_clear()
    path = backup.run_backup()
    assert path.name.endswith(".db.age")
    import pyrage

    plain = pyrage.decrypt(path.read_bytes(), [identity])
    assert plain.startswith(b"SQLite format 3")


def test_git_without_encryption_refused(isolated, monkeypatch):
    monkeypatch.setenv("HEALTH_BACKUP_GIT_REMOTE", "git@example.com:me/health-data.git")
    get_settings.cache_clear()
    with pytest.raises(backup.BackupError, match="только с шифрованием"):
        backup.run_backup()
    assert backup.run_backup_logged() is None
    status = backup.read_status(get_settings())
    assert status["ok"] is False and "шифрованием" in status["error"]


def test_prune_keeps_last_copies(isolated, monkeypatch):
    monkeypatch.setenv("HEALTH_BACKUP_KEEP", "2")
    get_settings.cache_clear()
    from datetime import UTC, datetime

    for day in (1, 2, 3):
        backup.run_backup(now=datetime(2026, 1, day, tzinfo=UTC))
    names = sorted(p.name for p in get_settings().backup_dir.glob("health-*"))
    assert names == ["health-20260102-000000.db", "health-20260103-000000.db"]


def test_backup_now_button_and_status():
    client = TestClient(app)
    response = client.post("/settings/backup-now", follow_redirects=True)
    assert "Копия сделана" in response.text and "Резервные копии" in response.text


def test_export_import_roundtrip(isolated, tmp_path):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
        add(s, "WBC", date(2026, 2, 1), "3,0")
        hgb = s.query(Parameter).filter_by(code="HGB").one()
        hgb.watched, hgb.change_threshold = True, 30.0
        s.add(Parameter(code="AUTO_1", name="Редкий тест", group="Прочее", auto=True, synonyms=[]))
        s.add(Document(sha256="e" * 64, size=1, status=DocStatus.REVIEW))  # не подтверждён
        s.commit()
        data = export_io.export_all(s)
    assert data["format"] == "perkd-health-export"
    assert len(data["documents"]) == 2  # только подтверждённые
    text = json.dumps(data, ensure_ascii=False)

    # Новая пустая база: импорт восстанавливает всё
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.orm import sessionmaker

    from health.db import make_engine
    from health.labs.dictionary import sync_dictionary

    url = f"sqlite:///{tmp_path / 'new.db'}"
    cfg = Config("alembic.ini")
    import os

    os.environ["HEALTH_DATABASE_PATH"] = str(tmp_path / "new.db")
    get_settings.cache_clear()
    command.upgrade(cfg, "head")
    New = sessionmaker(bind=make_engine(url))
    with New() as s:
        sync_dictionary(s)
        assert export_io.import_all(s, json.loads(text)) == (2, 0)
        assert export_io.import_all(s, json.loads(text)) == (0, 2)  # повторно — пропуск
        hgb = s.query(Parameter).filter_by(code="HGB").one()
        assert hgb.watched and hgb.change_threshold == 30.0
        assert s.query(Parameter).filter_by(code="AUTO_1").one().auto
        docs = s.query(Document).all()
        values = sorted(r.value for d in docs for p in d.panels for r in p.results)
        assert values == [3.0, 5.0]
        assert all(r.parameter.code == "WBC" for d in docs for p in d.panels for r in p.results)


def test_import_rejects_foreign_file(isolated):
    with isolated() as s, pytest.raises(export_io.ImportError_):
        export_io.import_all(s, {"format": "something-else"})


def test_export_and_import_via_web(isolated):
    with isolated() as s:
        add(s, "WBC", date(2026, 1, 1), "5,0")
    client = TestClient(app)
    response = client.get("/settings/export")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert response.json()["documents"]
    result = client.post(
        "/settings/import",
        files={"file": ("export.json", response.content, "application/json")},
        follow_redirects=True,
    )
    assert "добавлено документов 0, уже были 1" in result.text
    bad = client.post(
        "/settings/import",
        files={"file": ("x.json", b"not json", "application/json")},
        follow_redirects=True,
    )
    assert "Импорт не выполнен" in bad.text


def test_age_key_problems_reported_early(isolated, monkeypatch):
    assert backup.recipient_problem(None) is None
    assert backup.recipient_problem(str(x25519.Identity.generate().to_public())) is None
    assert "постквантовый" in backup.recipient_problem("age1pq1" + "q" * 1900)
    assert "не публичный ключ" in backup.recipient_problem("ssh-ed25519 AAAA")
    monkeypatch.setenv("HEALTH_BACKUP_AGE_RECIPIENT", "age1pq1" + "q" * 1900)
    get_settings.cache_clear()
    assert "постквантовый" in TestClient(app).get("/settings").text
    with pytest.raises(backup.BackupError, match="постквантовый"):
        backup.run_backup()
