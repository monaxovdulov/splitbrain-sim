"""База состояния кейса (`CaseDB`) на базе SQLite в режиме WAL.

Что хранится в `case.sqlite3`:
- `facts`, `edges`, `events` — append-only (только дописываемый) журнал фактов и связей;
- `jobs` — очередь задач волны с `idempotency_key` (защитой от дублей);
- `receipts` и `nonces` — подписанные квитанции в хеш-цепочке и учёт одноразовых `nonce`;
- `routing` и `refusal_events` — память минимального рабочего `tier` и телеметрия отказов.

Режим SQLite WAL (Write-Ahead Logging) позволяет параллельным потокам безопасно
читать и дописывать записи без блокировки всей базы.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from .canonical import canonical_json, sha256_hex
from .receipts import GENESIS_PREV
from .util import utc_now


class CaseDB:
    """Хранилище кейса: append-only факты/рёбра, очередь джобов, квитанции, роутинг."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    @classmethod
    def open(cls, case_dir: Path | str, create: bool = True) -> "CaseDB":
        case_dir = Path(case_dir)
        db_path = case_dir / "case.sqlite3"
        if not create and not db_path.exists():
            raise FileNotFoundError(str(db_path))
        if create:
            case_dir.mkdir(parents=True, exist_ok=True)
        return cls(db_path)

    def _create_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS facts (
                    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
                    receipt_id TEXT,
                    commitment TEXT NOT NULL,
                    key        TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    observed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS edges (
                    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
                    receipt_id      TEXT,
                    from_commitment TEXT NOT NULL,
                    to_commitment   TEXT NOT NULL,
                    relation        TEXT NOT NULL,
                    attrs_json      TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
                    receipt_id   TEXT NOT NULL UNIQUE,
                    case_id      TEXT NOT NULL,
                    hash         TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at   TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nonces (
                    nonce      TEXT PRIMARY KEY,
                    receipt_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id          TEXT PRIMARY KEY,
                    case_id         TEXT NOT NULL,
                    wave_id         TEXT NOT NULL,
                    plan_hash       TEXT NOT NULL,
                    action          TEXT NOT NULL,
                    targets_json    TEXT NOT NULL,
                    params_json     TEXT NOT NULL DEFAULT '{}',
                    depends_on_json TEXT NOT NULL,
                    status          TEXT NOT NULL,
                    attempts        INTEGER NOT NULL DEFAULT 0,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    error           TEXT,
                    created_at      TEXT NOT NULL,
                    updated_at      TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plans (
                    plan_hash  TEXT PRIMARY KEY,
                    wave_id    TEXT NOT NULL,
                    plan_json  TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS capability_requests (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_class   TEXT NOT NULL,
                    provider     TEXT NOT NULL,
                    name         TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at   TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS routing (
                    task_class TEXT NOT NULL,
                    provider   TEXT NOT NULL,
                    min_tier   INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (task_class, provider)
                );
                CREATE TABLE IF NOT EXISTS refusal_events (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_class  TEXT NOT NULL,
                    provider    TEXT NOT NULL,
                    tier        INTEGER NOT NULL,
                    verdict     TEXT NOT NULL,
                    prompt_hash TEXT NOT NULL,
                    action      TEXT NOT NULL,
                    created_at  TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind         TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at   TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS unmapped_tasks (
                    task_id    TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                );
                """
            )
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "params_json" not in columns:
                self._conn.execute(
                    "ALTER TABLE jobs ADD COLUMN params_json TEXT NOT NULL DEFAULT '{}'"
                )

    # -- seeding / events -------------------------------------------------

    def is_seeded(self) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM events WHERE kind='seeded' LIMIT 1"
            ).fetchone()
        return row is not None

    def insert_seed(self, facts: list[dict], edges: list[dict], payload: dict | None = None) -> None:
        now = utc_now()
        with self._lock, self._conn:
            for f in facts:
                self._conn.execute(
                    "INSERT INTO facts(receipt_id, commitment, key, value_json, observed_at)"
                    " VALUES(NULL,?,?,?,?)",
                    (f["commitment"], f["key"], canonical_json(f["value"]).decode("utf-8"), now),
                )
            for e in edges:
                self._conn.execute(
                    "INSERT INTO edges(receipt_id, from_commitment, to_commitment, relation, attrs_json)"
                    " VALUES(NULL,?,?,?,?)",
                    (
                        e["from"],
                        e["to"],
                        e["relation"],
                        canonical_json(e["attrs"]).decode("utf-8"),
                    ),
                )
            self._conn.execute(
                "INSERT INTO events(kind, payload_json, created_at) VALUES('seeded',?,?)",
                (canonical_json(payload or {}).decode("utf-8"), now),
            )

    def add_event(self, kind: str, payload: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO events(kind, payload_json, created_at) VALUES(?,?,?)",
                (kind, canonical_json(payload).decode("utf-8"), utc_now()),
            )

    def events(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, kind, payload_json, created_at FROM events ORDER BY seq"
            ).fetchall()
        return [
            {
                "seq": row["seq"],
                "kind": row["kind"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # -- facts / edges ----------------------------------------------------

    def all_facts(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT commitment, key, value_json FROM facts ORDER BY seq"
            ).fetchall()
        return [
            {
                "commitment": r["commitment"],
                "key": r["key"],
                "value": json.loads(r["value_json"]),
            }
            for r in rows
        ]

    def facts_for_receipt(self, receipt_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT commitment, key, value_json FROM facts"
                " WHERE receipt_id=? ORDER BY seq",
                (receipt_id,),
            ).fetchall()
        return [
            {
                "commitment": r["commitment"],
                "key": r["key"],
                "value": json.loads(r["value_json"]),
            }
            for r in rows
        ]

    def all_edges(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT from_commitment, to_commitment, relation, attrs_json"
                " FROM edges ORDER BY seq"
            ).fetchall()
        return [
            {
                "from": r["from_commitment"],
                "to": r["to_commitment"],
                "relation": r["relation"],
                "attrs": json.loads(r["attrs_json"]),
            }
            for r in rows
        ]

    def edges_for_receipt(self, receipt_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT from_commitment, to_commitment, relation, attrs_json"
                " FROM edges WHERE receipt_id=? ORDER BY seq",
                (receipt_id,),
            ).fetchall()
        return [
            {
                "from": r["from_commitment"],
                "to": r["to_commitment"],
                "relation": r["relation"],
                "attrs": json.loads(r["attrs_json"]),
            }
            for r in rows
        ]

    # -- jobs -------------------------------------------------------------

    def enqueue_job(
        self,
        *,
        job_id: str,
        case_id: str,
        wave_id: str,
        plan_hash: str,
        action: str,
        targets: list[dict],
        depends_on: list[str],
        idempotency_key: str,
        params: dict | None = None,
    ) -> tuple[str, bool]:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT job_id FROM jobs WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if row is not None:
                return row["job_id"], False
            now = utc_now()
            self._conn.execute(
                "INSERT INTO jobs(job_id, case_id, wave_id, plan_hash, action,"
                " targets_json, params_json, depends_on_json, status, attempts,"
                " idempotency_key, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,'queued',0,?,?,?)",
                (
                    job_id,
                    case_id,
                    wave_id,
                    plan_hash,
                    action,
                    canonical_json(targets).decode("utf-8"),
                    canonical_json(params or {}).decode("utf-8"),
                    canonical_json(depends_on).decode("utf-8"),
                    idempotency_key,
                    now,
                    now,
                ),
            )
            return job_id, True

    def list_wave_jobs(self, wave_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE wave_id=? ORDER BY created_at, job_id",
                (wave_id,),
            ).fetchall()
        jobs = []
        for row in rows:
            item = dict(row)
            item["targets"] = json.loads(item.pop("targets_json"))
            item["params"] = json.loads(item.pop("params_json", "{}") or "{}")
            item["depends_on"] = json.loads(item.pop("depends_on_json"))
            jobs.append(item)
        return jobs

    def mark_job_running(self, job_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE jobs SET status='running', attempts=attempts+1, updated_at=?"
                " WHERE job_id=? AND status='queued'",
                (utc_now(), job_id),
            )
            return cur.rowcount == 1

    def mark_job_failed(self, job_id: str, error: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE jobs SET status='failed', error=?, updated_at=? WHERE job_id=?",
                (error, utc_now(), job_id),
            )

    def job_attempts(self, job_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT attempts FROM jobs WHERE job_id=?", (job_id,)
            ).fetchone()
        return int(row["attempts"]) if row else 0

    # -- receipts ---------------------------------------------------------

    def finalize_job(
        self,
        *,
        job_id: str | None,
        case_id: str,
        receipt_fields: dict,
        signer,
        facts: list[dict],
        edges: list[dict],
        nonce: str,
        observed_at: str,
        job_status: str = "done",
    ) -> dict:
        with self._lock, self._conn:
            if self._conn.execute(
                "SELECT 1 FROM nonces WHERE nonce=?", (nonce,)
            ).fetchone():
                raise ValueError("nonce reuse detected")
            prev = self._conn.execute(
                "SELECT hash FROM receipts WHERE case_id=? ORDER BY seq DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            prev_hash = prev["hash"] if prev else GENESIS_PREV
            payload = dict(receipt_fields)
            payload["prev_hash"] = prev_hash
            receipt_hash = sha256_hex(canonical_json(payload))
            payload["hash"] = receipt_hash
            payload["sig"] = signer.sign(receipt_hash)
            self._conn.execute(
                "INSERT INTO receipts(receipt_id, case_id, hash, payload_json, created_at)"
                " VALUES(?,?,?,?,?)",
                (
                    payload["receipt_id"],
                    case_id,
                    receipt_hash,
                    canonical_json(payload).decode("utf-8"),
                    utc_now(),
                ),
            )
            self._conn.execute(
                "INSERT INTO nonces(nonce, receipt_id) VALUES(?,?)",
                (nonce, payload["receipt_id"]),
            )
            for f in facts:
                self._conn.execute(
                    "INSERT INTO facts(receipt_id, commitment, key, value_json, observed_at)"
                    " VALUES(?,?,?,?,?)",
                    (
                        payload["receipt_id"],
                        f["commitment"],
                        f["key"],
                        canonical_json(f["value"]).decode("utf-8"),
                        observed_at,
                    ),
                )
            for e in edges:
                self._conn.execute(
                    "INSERT INTO edges(receipt_id, from_commitment, to_commitment, relation, attrs_json)"
                    " VALUES(?,?,?,?,?)",
                    (
                        payload["receipt_id"],
                        e["from"],
                        e["to"],
                        e["relation"],
                        canonical_json(e["attrs"]).decode("utf-8"),
                    ),
                )
            if job_id is not None:
                if job_status == "done":
                    self._conn.execute(
                        "UPDATE jobs SET status='done', error=NULL, updated_at=?"
                        " WHERE job_id=?",
                        (utc_now(), job_id),
                    )
                else:
                    self._conn.execute(
                        "UPDATE jobs SET status=?, updated_at=? WHERE job_id=?",
                        (job_status, utc_now(), job_id),
                    )
        return payload

    def receipts(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, receipt_id, case_id, hash, payload_json FROM receipts"
                " ORDER BY seq"
            ).fetchall()
        return [dict(r) for r in rows]

    def receipt_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM receipts").fetchone()
        return int(row["n"])

    def completed_actions(self, case_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT action, targets_json, params_json FROM jobs"
                " WHERE case_id=? AND status='done' ORDER BY created_at, job_id",
                (case_id,),
            ).fetchall()
        out = []
        for row in rows:
            targets = json.loads(row["targets_json"])
            out.append(
                {
                    "op": row["action"],
                    "commitments": [t["commitment"] for t in targets],
                    "params": json.loads(row["params_json"] or "{}"),
                }
            )
        return out

    # -- plans / capability requests -------------------------------------

    def record_plan(self, plan_hash: str, wave_id: str, plan: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO plans(plan_hash, wave_id, plan_json, created_at)"
                " VALUES(?,?,?,?)",
                (
                    plan_hash,
                    wave_id,
                    canonical_json(plan).decode("utf-8"),
                    utc_now(),
                ),
            )

    def get_plan(self, plan_hash: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT plan_hash, wave_id, plan_json FROM plans WHERE plan_hash=?",
                (plan_hash,),
            ).fetchone()
        if row is None:
            return None
        return {
            "plan_hash": row["plan_hash"],
            "wave_id": row["wave_id"],
            "plan": json.loads(row["plan_json"]),
        }

    def record_capability_request(
        self, task_class: str, provider: str, capability: dict
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO capability_requests(task_class, provider, name,"
                " payload_json, created_at) VALUES(?,?,?,?,?)",
                (
                    task_class,
                    provider,
                    capability.get("name", "unnamed"),
                    canonical_json(capability).decode("utf-8"),
                    utc_now(),
                ),
            )

    def capability_requests(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM capability_requests ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    # -- routing / telemetry ---------------------------------------------

    def get_routing(self, task_class: str, provider: str) -> int | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT min_tier FROM routing WHERE task_class=? AND provider=?",
                (task_class, provider),
            ).fetchone()
        return int(row["min_tier"]) if row else None

    def set_routing(self, task_class: str, provider: str, min_tier: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO routing(task_class, provider, min_tier, updated_at)"
                " VALUES(?,?,?,?)"
                " ON CONFLICT(task_class, provider) DO UPDATE SET"
                " min_tier=excluded.min_tier, updated_at=excluded.updated_at",
                (task_class, provider, min_tier, utc_now()),
            )

    def log_refusal(
        self,
        task_class: str,
        provider: str,
        tier: int,
        verdict: str,
        prompt_hash: str,
        action: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO refusal_events(task_class, provider, tier, verdict,"
                " prompt_hash, action, created_at) VALUES(?,?,?,?,?,?,?)",
                (task_class, provider, tier, verdict, prompt_hash, action, utc_now()),
            )

    def refusals(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM refusal_events ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def record_unmapped(self, task_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO unmapped_tasks(task_id, created_at) VALUES(?,?)",
                (task_id, utc_now()),
            )

    def unmapped_tasks(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT task_id FROM unmapped_tasks ORDER BY created_at, task_id"
            ).fetchall()
        return [r["task_id"] for r in rows]

    def close(self) -> None:
        self._conn.close()
