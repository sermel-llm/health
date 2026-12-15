from fastapi.testclient import TestClient

from health import __version__
from health.app import app


def test_health_returns_ok_and_version():
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_pages_render_in_perkd_style():
    client = TestClient(app)

    home = client.get("/")
    assert home.status_code == 200
    assert "perkd" in home.text and "/static/perkd.css" in home.text
    assert "не медицинское изделие" in home.text

    settings = client.get("/settings")
    assert settings.status_code == 200
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    assert head in settings.text  # применены все миграции


def test_static_assets_are_served():
    client = TestClient(app)
    for path in (
        "/favicon.ico",
        "/static/favicon.svg",
        "/static/icons.svg",
        "/static/fonts/Geist-Variable.woff2",
    ):
        assert client.get(path).status_code == 200, path
