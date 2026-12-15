"""Локальный сейф сущностей (Vault) на базе SQLite.

Главный принцип: реальные значения (ФИО, ники, домены, почты) НИКОГДА не уходят в SOTA.
Внутри Vault у каждой сущности два разных идентификатора:
- `commitment` = HMAC(secret, [kind, canonical_value]) — постоянный ключ на весь кейс;
  на него ссылаются квитанции и журнал фактов.
- `token` — случайная 10-символьная hex-строка, живущая в рамках `epoch` (эпохи).
  Токен не выдаёт ни тип, ни длину, ни порядок создания; его можно ротировать, не ломая пруфы.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
import unicodedata
from pathlib import Path

from .canonical import canonical_json, hmac_hex
from .util import load_or_create_key, utc_now


def canonical_value(value: str) -> str:
    """Нормализует строку (Unicode NFKC, trim, нижний регистр) перед хешированием."""
    return unicodedata.normalize("NFKC", value).strip().casefold()


class Vault:
    """Детерминированный сейф сущностей: реальные значения не покидают этот слой."""

    def __init__(self, db_path: Path, secret: bytes) -> None:
        self.db_path = Path(db_path)
        self._secret = secret
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    @classmethod
    def open(cls, case_dir: Path | str, create: bool = True) -> "Vault":
        case_dir = Path(case_dir)
        key_path = case_dir / "vault.key"
        db_path = case_dir / "vault.sqlite3"
        if not create and (not key_path.exists() or not db_path.exists()):
            raise FileNotFoundError(str(case_dir))
        if create:
            case_dir.mkdir(parents=True, exist_ok=True)
        secret = load_or_create_key(key_path, create=create)
        return cls(db_path, secret)

    def _create_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS epochs (
                    epoch     INTEGER PRIMARY KEY,
                    salt      BLOB NOT NULL,
                    opened_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS entities (
                    commitment TEXT PRIMARY KEY,
                    kind       TEXT NOT NULL,
                    real_value TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tokens (
                    epoch      INTEGER NOT NULL,
                    token      TEXT NOT NULL,
                    commitment TEXT NOT NULL,
                    PRIMARY KEY (epoch, token),
                    UNIQUE (epoch, commitment)
                );
                """
            )
            row = self._conn.execute("SELECT MAX(epoch) AS m FROM epochs").fetchone()
            if row["m"] is None:
                self._conn.execute(
                    "INSERT INTO epochs(epoch, salt, opened_at) VALUES(?,?,?)",
                    (1, secrets.token_bytes(16), utc_now()),
                )

    def commitment_for(self, kind: str, value: str) -> str:
        return hmac_hex(
            self._secret, canonical_json([kind, canonical_value(value)])
        )

    def get_or_create(self, kind: str, value: str) -> str:
        commitment = self.commitment_for(kind, value)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO entities(commitment, kind, real_value, created_at)"
                " VALUES(?,?,?,?)",
                (commitment, kind, value.strip(), utc_now()),
            )
        return commitment

    def resolve_commitment(self, commitment: str) -> tuple[str, str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT kind, real_value FROM entities WHERE commitment=?",
                (commitment,),
            ).fetchone()
        if row is None:
            raise KeyError(f"unknown commitment: {commitment}")
        return row["kind"], row["real_value"]

    def list_entities(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT commitment, kind, real_value FROM entities ORDER BY commitment"
            ).fetchall()
        return [dict(row) for row in rows]

    def current_epoch(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT MAX(epoch) AS m FROM epochs").fetchone()
        return int(row["m"])

    def rotate_epoch(self) -> int:
        with self._lock:
            epoch = self.current_epoch() + 1
            with self._conn:
                self._conn.execute(
                    "INSERT INTO epochs(epoch, salt, opened_at) VALUES(?,?,?)",
                    (epoch, secrets.token_bytes(16), utc_now()),
                )
            return epoch

    def token_for(self, commitment: str, epoch: int | None = None) -> str:
        if epoch is None:
            epoch = self.current_epoch()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT token FROM tokens WHERE epoch=? AND commitment=?",
                (epoch, commitment),
            ).fetchone()
            if row is not None:
                return row["token"]
            for _ in range(100):
                token = secrets.token_hex(5)
                try:
                    self._conn.execute(
                        "INSERT INTO tokens(epoch, token, commitment) VALUES(?,?,?)",
                        (epoch, token, commitment),
                    )
                    return token
                except sqlite3.IntegrityError:
                    continue
            raise RuntimeError("failed to allocate a unique token")

    def resolve_token(self, token: str, epoch: int | None = None) -> str:
        if epoch is None:
            epoch = self.current_epoch()
        with self._lock:
            row = self._conn.execute(
                "SELECT commitment FROM tokens WHERE epoch=? AND token=?",
                (epoch, token),
            ).fetchone()
        if row is None:
            raise KeyError(f"unknown token in epoch {epoch}: {token}")
        return row["commitment"]

    def token_belongs(self, token: str, commitment: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM tokens WHERE token=? AND commitment=? LIMIT 1",
                (token, commitment),
            ).fetchone()
        return row is not None

    def close(self) -> None:
        self._conn.close()
