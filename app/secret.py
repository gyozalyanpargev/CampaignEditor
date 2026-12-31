"""Ключ трекера лежит в базе зашифрованным, а ключ шифра в отдельном файле в папке пользователя."""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.errors import DomainError


def _key_file() -> Path:
    return Path(os.getenv("EDITOR_KEY_FILE") or Path.home() / ".campaigneditor" / "secret.key")


def _cipher() -> Fernet:
    path = _key_file()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(handle, "wb") as file:
                file.write(Fernet.generate_key())
    return Fernet(path.read_bytes().strip())


def lock(value: str) -> str:
    return _cipher().encrypt(value.encode()).decode()


def unlock(value: str) -> str:
    try:
        return _cipher().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise DomainError("Ключ не открывается: файл шифра заменён. Подключитесь ещё раз.", code="secret_lost") from exc
