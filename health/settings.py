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

    # Ночной бэкап базы и другие задачи по расписанию (в тестах выключено)
    scheduler_enabled: bool = True
    # Бэкап: публичный ключ age (age1...) — копии шифруются; без него — не шифруются
    # и никуда не отправляются
    backup_age_recipient: str | None = None
    # Приватный git-репозиторий для зашифрованных копий и SSH-ключ с правом записи
    backup_git_remote: str | None = None
    backup_ssh_key: Path | None = None
    backup_keep: int = 14
    backup_time: str = "03:30"

    # Ключ шифрования файлов (health files-key). Не задан — создаётся data/files.key
    files_key: SecretStr | None = None
    # Ваши ФИО через запятую (все варианты написания, латиницей тоже): если такое слово
    # найдётся в таблице результатов, документ не отправляется в Claude
    owner_names: str = ""

    # Распознавание таблиц через Claude: claude-cli — `claude -p` под вашим аккаунтом
    # (вход: claude setup-token → CLAUDE_CODE_OAUTH_TOKEN); off — не использовать
    llm: Literal["off", "claude-cli"] = "claude-cli"
    llm_command: str = "claude"
    llm_model: str = "haiku"
    # Сколько вызовов Claude в сутки (один документ — один вызов)
    llm_daily_limit: int = 300
    # Распознавать загруженное сразу в фоне (в тестах выключено)
    worker_enabled: bool = True

    @field_validator(
        "password_hash",
        "secret_key",
        "files_key",
        "backup_age_recipient",
        "backup_git_remote",
        "backup_ssh_key",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value):
        # Пустая строка из .env.example означает «не задано», а не пустой пароль
        return value or None

    @property
    def owner_name_list(self) -> list[str]:
        return [n.strip() for n in self.owner_names.split(",") if n.strip()]

    @property
    def data_dir(self) -> Path:
        return self.database_path.parent

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path}"


@lru_cache
def get_settings() -> Settings:
    """Настройки читаются один раз и дальше берутся из кэша."""
    return Settings()
