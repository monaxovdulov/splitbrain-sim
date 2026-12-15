"""Детерминированная сериализация и базовые криптофункции.

Зачем нужно:
- canonical JSON (канонический JSON, идея RFC 8785) гарантирует, что один и тот же
  словарь всегда даёт одинаковые байты — иначе хеши и подписи будут ломаться от пробелов
  или порядка ключей.
- SHA-256 — криптографический «отпечаток» байтов (поменял 1 бит — отпечаток другой).
- HMAC-SHA256 — отпечаток с секретным ключом: без ключа его нельзя подделать.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any


def canonical_json(obj: Any) -> bytes:
    """Канонический JSON: UTF-8, сортировка ключей, без лишних пробелов."""
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    """Возвращает SHA-256 хеш (64 hex-символа) от байтов или UTF-8 строки."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def hmac_hex(key: bytes, data: bytes | str) -> str:
    """Возвращает HMAC-SHA256 — хеш, завязанный на секретный ключ `key`."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hmac.new(key, data, hashlib.sha256).hexdigest()
