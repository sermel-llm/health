"""Настройки приложения: читаются из переменных окружения HEALTH_* и файла .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="HEALTH_", extra="ignore")

    # dev — разработка, prod — рабочая версия на сервере
    env: str = "dev"
    database_path: Path = Path("data/health.db")
    timezone: str = "Europe/Moscow"

    # Вход в интерфейс. internal — свой пароль; proxy — вход обеспечивает общий прокси perkd
    auth: Literal["internal", "proxy"] = "internal"
    # argon2-хэш пароля: сгенерировать командой `health hash-password`
    password_hash: SecretStr | None = None
    # Секрет подписи cookie сессии; без него сессии живут до перезапуска
    secret_key: SecretStr | None = None
    # Cookie только по HTTPS. false — только для локальной разработки по http
    cookie_secure: bool = True

    @field_validator("password_hash", "secret_key", mode="before")
    @classmethod
    def _empty_is_unset(cls, value):
        # Пустая строка из .env.example означает «не задано», а не пустой пароль
        return value or None

    @property
    def data_dir(self) -> Path:
        return self.database_path.parent

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path}"


@lru_cache
def get_settings() -> Settings:
    """Настройки читаются один раз и дальше берутся из кэша."""
    return Settings()
