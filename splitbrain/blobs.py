from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path


class BlobStore:
    """Content-addressed immutable artifact store: blobs/<sha[:2]>/<sha>."""

    def __init__(self, case_dir: Path | str) -> None:
        self.root = Path(case_dir) / "blobs"

    def put(self, data: bytes) -> dict:
        digest = hashlib.sha256(data).hexdigest()
        dest = self.path(digest)
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(f".tmp-{secrets.token_hex(4)}")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        return {"sha256": digest, "size": len(data)}

    def path(self, digest: str) -> Path:
        return self.root / digest[:2] / digest

    def exists(self, digest: str) -> bool:
        return self.path(digest).is_file()

    def get(self, digest: str) -> bytes:
        return self.path(digest).read_bytes()
