"""Зашифрованное хранилище файлов (Fernet: AES-128-CBC + HMAC-SHA256).

lab-tracker держит здесь оригинал PDF, пока анализ не подтверждён; visit-tracker будет
хранить сканы бланков постоянно. Файл называется по sha256 содержимого — имя исходного
файла (в нём бывает фамилия) нигде не сохраняется.

Ключ: HEALTH_FILES_KEY из .env, а если не задан — файл files.key рядом с базой (права 600).
Ключ лежит на том же сервере, поэтому шифрование защищает копии диска и бэкапы,
но не взломанный работающий сервер.
"""

import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet

from health.settings import get_settings


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _files_dir() -> Path:
    return get_settings().data_dir / "files"


def _key() -> bytes:
    settings = get_settings()
    if settings.files_key is not None:
        return settings.files_key.get_secret_value().encode()
    path = settings.data_dir / "files.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    return path.read_bytes().strip()


def _path(digest: str) -> Path:
    if len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest):
        raise ValueError("неверная контрольная сумма")
    return _files_dir() / f"{digest}.enc"


def save(data: bytes) -> str:
    """Зашифровать и сохранить; вернуть sha256 открытого содержимого."""
    digest = sha256(data)
    path = _path(digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(Fernet(_key()).encrypt(data))
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return digest


def load(digest: str) -> bytes:
    return Fernet(_key()).decrypt(_path(digest).read_bytes())


def exists(digest: str) -> bool:
    return _path(digest).exists()


def delete(digest: str) -> None:
    _path(digest).unlink(missing_ok=True)
