"""Ежедневная резервная копия базы: снимок SQLite → шифрование age → папка backups → git.

Восстановление: расшифровать `age -d -i key.txt health-….db.age > health.db`
и положить файл на место базы (см. docs/operations.md).

В копию идёт только база: в ней нет ФИО и других личных данных (только показатели и
вырезанные таблицы). Временные оригиналы PDF и ключ их шифрования в копию не попадают.
"""

import json
import logging
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

import pyrage
from pyrage import x25519

from health.db import utcnow
from health.settings import Settings, get_settings

log = logging.getLogger(__name__)

PREFIX = "health-"
REPO_FILE = "health.db.age"


class BackupError(Exception):
    """Копия не сделана или не отправлена. Текст безопасно показывать."""


def snapshot(database: Path, target: Path) -> None:
    """Согласованная копия работающей базы (как `sqlite3 .backup`), без остановки сервиса."""
    with sqlite3.connect(database) as source, sqlite3.connect(target) as copy:
        source.backup(copy)


def recipient_problem(recipient: str | None) -> str | None:
    """Почему ключ age не подходит (или None). Проверяется сразу, а не ночью при копии."""
    if not recipient:
        return None
    key = recipient.strip()
    if key.startswith("age1pq"):
        return (
            "HEALTH_BACKUP_AGE_RECIPIENT — постквантовый ключ age (age1pq…), его не поддерживает "
            "библиотека шифрования. Нужен классический ключ age1… (62 символа)."
        )
    try:
        x25519.Recipient.from_str(key)
    except Exception:
        return "HEALTH_BACKUP_AGE_RECIPIENT: это не публичный ключ age (age1…, 62 символа)."
    return None


def encrypt(data: bytes, recipient: str) -> bytes:
    problem = recipient_problem(recipient)
    if problem:
        raise BackupError(problem)
    try:
        key = x25519.Recipient.from_str(recipient.strip())
    except Exception as e:  # pyrage бросает свои исключения на неверный ключ
        raise BackupError("HEALTH_BACKUP_AGE_RECIPIENT: это не публичный ключ age") from e
    return pyrage.encrypt(data, [key])


def prune(folder: Path, keep: int) -> None:
    """Оставить `keep` последних ежедневных копий (копии перед запуском не трогаем)."""
    copies = sorted(folder.glob(f"{PREFIX}*.db*"), reverse=True)
    for old in copies[keep:]:
        old.unlink()


def _git(repo: Path, *args: str, settings: Settings) -> None:
    env = dict(os.environ)
    if settings.backup_ssh_key:
        known_hosts = settings.backup_ssh_key.parent / "known_hosts"
        env["GIT_SSH_COMMAND"] = (
            f"ssh -i {settings.backup_ssh_key} -o IdentitiesOnly=yes "
            f"-o UserKnownHostsFile={known_hosts} -o StrictHostKeyChecking=accept-new"
        )
    result = subprocess.run(
        ["git", *args], cwd=repo, env=env, capture_output=True, text=True, timeout=120
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip().splitlines()[-1:] or ["?"]
        raise BackupError(f"git {args[0]}: {message[0]}")


def push_to_git(encrypted: Path, settings: Settings) -> bool:
    """Положить копию в приватный репозиторий. False — содержимое не изменилось."""
    repo = settings.backup_dir / "repo"
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "clone", settings.backup_git_remote, ".", settings=settings)
    shutil.copyfile(encrypted, repo / REPO_FILE)
    _git(repo, "add", REPO_FILE, settings=settings)
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True
    )
    if not status.stdout.strip():
        return False
    stamp = encrypted.name.removeprefix(PREFIX).split(".")[0]
    identity = ["-c", "user.name=perkd backup", "-c", "user.email=backup@perkd.invalid"]
    _git(repo, *identity, "commit", "-m", f"backup {stamp}", settings=settings)
    _git(repo, "push", "origin", "HEAD", settings=settings)
    return True


def _status_file(settings: Settings) -> Path:
    return settings.backup_dir / "backup-status.json"


def write_status(settings: Settings, ok: bool, name: str | None = None, error: str | None = None):
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    data = {"ok": ok, "at": utcnow().isoformat(), "file": name, "error": error}
    _status_file(settings).write_text(json.dumps(data, ensure_ascii=False))


def read_status(settings: Settings) -> dict | None:
    try:
        data = json.loads(_status_file(settings).read_text())
    except (OSError, ValueError):
        return None
    data["at"] = datetime.fromisoformat(data["at"])
    return data


def run_backup_logged(settings: Settings | None = None) -> Path | None:
    """Для расписания и кнопки: копия + итог в backup-status.json. Ошибку не пробрасывает."""
    settings = settings or get_settings()
    try:
        path = run_backup(settings)
    except Exception as e:
        log.exception("резервная копия не сделана")
        write_status(settings, ok=False, error=str(e)[:300])
        return None
    write_status(settings, ok=True, name=path.name)
    return path


def run_backup(settings: Settings | None = None, now: datetime | None = None) -> Path:
    """Сделать копию; вернуть путь к файлу. Ошибки — BackupError."""
    settings = settings or get_settings()
    if not settings.database_path.exists():
        raise BackupError(f"нет базы {settings.database_path}")
    if settings.backup_git_remote and not settings.backup_age_recipient:
        # Незашифрованную базу за пределы сервера не отправляем никогда
        raise BackupError("отправка в git только с шифрованием: задайте BACKUP_AGE_RECIPIENT")

    folder = settings.backup_dir
    folder.mkdir(parents=True, exist_ok=True)
    stamp = (now or utcnow()).strftime("%Y%m%d-%H%M%S")
    plain = folder / f"{PREFIX}{stamp}.db"
    snapshot(settings.database_path, plain)

    result = plain
    if settings.backup_age_recipient:
        result = plain.with_name(plain.name + ".age")
        result.write_bytes(encrypt(plain.read_bytes(), settings.backup_age_recipient))
        plain.unlink()
    prune(folder, settings.backup_keep)
    log.info("резервная копия: %s", result.name)

    if settings.backup_git_remote:
        try:
            pushed = push_to_git(result, settings)
        except Exception as e:
            write_git_status(settings, ok=False, error=str(e))
            raise
        write_git_status(settings, ok=True)
        log.info("копия %s в git", "отправлена" if pushed else "не изменилась —")
    return result


def _git_status_file(settings: Settings) -> Path:
    return settings.backup_dir / "git-status.json"


def write_git_status(settings: Settings, ok: bool, error: str | None = None) -> None:
    """Итог последней отправки копии в git — для страницы настроек."""
    data = {"ok": ok, "at": utcnow().isoformat(), "error": error}
    if not ok:
        previous = read_git_status(settings)
        last_ok = previous.get("last_ok_at") if previous else None
        data["last_ok_at"] = last_ok.isoformat() if last_ok else None
    else:
        data["last_ok_at"] = data["at"]
    _git_status_file(settings).write_text(json.dumps(data, ensure_ascii=False))


def read_git_status(settings: Settings) -> dict | None:
    """Как write_git_status, но время — datetime (для шаблона), а не строка."""
    try:
        data = json.loads(_git_status_file(settings).read_text())
    except (OSError, ValueError):
        return None
    for name in ("at", "last_ok_at"):
        if data.get(name):
            data[name] = datetime.fromisoformat(data[name])
    return data


def key_fingerprint(key: Path | None) -> str | None:
    """Отпечаток SSH-ключа (SHA256:…) — чтобы узнать ключ в настройках GitHub."""
    if not key or not key.exists():
        return None
    try:
        result = subprocess.run(
            ["ssh-keygen", "-lf", str(key)], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    parts = result.stdout.split()
    return parts[1] if result.returncode == 0 and len(parts) > 1 else None
