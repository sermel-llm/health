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
    from sqlalchemy.orm import sessionmaker

    from health.app import app, get_session
    from health.db import make_engine

    path = tmp_path / "health.db"
    monkeypatch.setenv("HEALTH_DATABASE_PATH", str(path))
    # Вход выключен по умолчанию (dev без пароля); тесты входа включают его сами
    monkeypatch.setenv("HEALTH_ENV", "dev")
    monkeypatch.setenv("HEALTH_AUTH", "internal")
    monkeypatch.delenv("HEALTH_PASSWORD_HASH", raising=False)
    get_settings.cache_clear()

    command.upgrade(Config("alembic.ini"), "head")
    TestSession = sessionmaker(bind=make_engine(f"sqlite:///{path}"), expire_on_commit=False)

    def override():
        with TestSession() as session:
            yield session

    app.dependency_overrides[get_session] = override
    yield
    app.dependency_overrides.clear()
    get_settings.cache_clear()
