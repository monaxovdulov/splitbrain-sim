from __future__ import annotations

import hmac as _hmac
from pathlib import Path

from .canonical import hmac_hex
from .util import load_or_create_key


class Signer:
    """HMAC signer for receipts. Kept separate from the Vault secret."""

    def __init__(self, key: bytes) -> None:
        self._key = key

    @classmethod
    def open(cls, case_dir: Path | str, create: bool = True) -> "Signer":
        key = load_or_create_key(Path(case_dir) / "signing.key", create=create)
        return cls(key)

    def sign(self, data: bytes | str) -> str:
        return hmac_hex(self._key, data)

    def verify(self, data: bytes | str, signature: str) -> bool:
        return _hmac.compare_digest(self.sign(data), signature)
