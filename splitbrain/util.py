"""Вспомогательные утилиты: текущее время в UTC и загрузка/генерация 256-битных ключей."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timezone
from pathlib import Path


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_or_create_key(path: Path, create: bool = True) -> bytes:
    path = Path(path)
    if path.exists():
        return path.read_bytes()
    if not create:
        raise FileNotFoundError(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    path.write_bytes(key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key
