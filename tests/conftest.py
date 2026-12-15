import os

import pytest

from health.settings import get_settings

# Читается при импорте приложения (настройка cookie), поэтому задаём до импорта тестов:
# TestClient ходит по http, а Secure-cookie по http не возвращаются
os.environ["HEALTH_COOKIE_SECURE"] = "false"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Каждый тест — со своей базой после миграций: настоящая data/health.db тестам недоступна."""
    from alembic import command
    from alembic.config import Config
    from fastapi import Request
    from sqlalchemy.orm import sessionmaker

    from health.app import app, get_session
    from health.db import make_engine

    path = tmp_path / "health.db"
    monkeypatch.setenv("HEALTH_DATABASE_PATH", str(path))
    # Вход выключен по умолчанию (dev без пароля); тесты входа включают его сами
    monkeypatch.setenv("HEALTH_ENV", "dev")
    monkeypatch.setenv("HEALTH_AUTH", "internal")
    # Пустые значения, а не delenv: иначе настройки прочитают .env разработчика
    monkeypatch.setenv("HEALTH_PASSWORD_HASH", "")
    monkeypatch.setenv("HEALTH_SECRET_KEY", "")
    # Настоящий Claude и фоновая очередь в тестах не работают; ФИО для проверки — выдуманные
    monkeypatch.setenv("HEALTH_LLM", "off")
    monkeypatch.setenv("HEALTH_WORKER_ENABLED", "false")
    monkeypatch.setenv("HEALTH_SCHEDULER_ENABLED", "false")
    for name in ("BACKUP_AGE_RECIPIENT", "BACKUP_GIT_REMOTE", "BACKUP_SSH_KEY"):
        monkeypatch.setenv(f"HEALTH_{name}", "")
    monkeypatch.setenv("HEALTH_OWNER_NAMES", "Иванов Пётр Сидорович, Ivanov Petr")
    monkeypatch.setenv("HEALTH_FILES_KEY", "")
    get_settings.cache_clear()

    command.upgrade(Config("alembic.ini"), "head")
    TestSession = sessionmaker(bind=make_engine(f"sqlite:///{path}"), expire_on_commit=False)

    from health.labs.dictionary import sync_dictionary

    with TestSession() as session:
        sync_dictionary(session)

    def override(request: Request):
        with TestSession() as session:
            request.state.db = session
            yield session

    app.dependency_overrides[get_session] = override
    yield TestSession
    app.dependency_overrides.clear()
    get_settings.cache_clear()
