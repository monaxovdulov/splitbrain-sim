"""Аудитор целостности кейса (`verify_case`).

Проверяет все квитанции по 7 независимым инвариантам:
1. Канонический `hash` совпадает с содержимым квитанции и записью в БД.
2. HMAC-подпись (`sig`) валидна по ключу `Signer`.
3. Цепочка `prev_hash` не разорвана от самой первой квитанции (`GENESIS_PREV`).
4. Каждый `nonce` использован ровно один раз (защита от replay-атак / повторов).
5. Каждый сырой артефакт в `blobs/` существует и совпадает по SHA-256 и размеру.
6. `facts_hash` совпадает с фактами и рёбрами, записанными в `case.sqlite3`.
7. Все цели (`token` + `commitment`) открываются в Vault и совпадают с `args_hash`.
"""

from __future__ import annotations

import json
from pathlib import Path

from .blobs import BlobStore
from .canonical import canonical_json, sha256_hex
from .journal import CaseDB
from .receipts import GENESIS_PREV, facts_hash_for, receipt_hash
from .signer import Signer
from .vault import Vault


def verify_case(case_dir: Path | str) -> dict:
    """Проверяет хеш-цепочку квитанций, подписи, блобы, facts_hash и маппинг в Vault."""
    case_dir = Path(case_dir)
    errors: list[str] = []
    try:
        vault = Vault.open(case_dir, create=False)
        signer = Signer.open(case_dir, create=False)
        db = CaseDB.open(case_dir, create=False)
        blobs = BlobStore(case_dir)
    except (FileNotFoundError, OSError) as exc:
        return {"ok": False, "receipts": 0, "errors": [f"cannot open case: {exc}"]}

    last_hash: dict[str, str] = {}
    nonces_seen: set[str] = set()
    rows = db.receipts()
    try:
        for row in rows:
            rid = row["receipt_id"]
            try:
                payload = json.loads(row["payload_json"])
            except json.JSONDecodeError as exc:
                errors.append(f"{rid}: invalid payload json: {exc}")
                continue
            if payload.get("receipt_id") != rid:
                errors.append(f"{rid}: receipt_id mismatch")

            recomputed = receipt_hash(payload)
            if recomputed != payload.get("hash"):
                errors.append(f"{rid}: payload hash mismatch")
            if row["hash"] != payload.get("hash"):
                errors.append(f"{rid}: stored hash mismatch")

            sig = payload.get("sig")
            if not isinstance(sig, str) or not signer.verify(payload.get("hash", ""), sig):
                errors.append(f"{rid}: bad signature")

            case_id = payload.get("case_id", "")
            expected_prev = last_hash.get(case_id, GENESIS_PREV)
            if payload.get("prev_hash") != expected_prev:
                errors.append(f"{rid}: broken prev_hash chain")
            last_hash[case_id] = payload.get("hash", "")

            nonce = payload.get("nonce")
            if not isinstance(nonce, str) or not nonce:
                errors.append(f"{rid}: missing nonce")
            elif nonce in nonces_seen:
                errors.append(f"{rid}: duplicate nonce")
            else:
                nonces_seen.add(nonce)

            for artifact in payload.get("artifacts", []):
                digest = artifact.get("sha256", "")
                if not blobs.exists(digest):
                    errors.append(f"{rid}: missing blob {digest}")
                    continue
                data = blobs.get(digest)
                if sha256_hex(data) != digest:
                    errors.append(f"{rid}: blob hash mismatch {digest}")
                if len(data) != artifact.get("size"):
                    errors.append(f"{rid}: blob size mismatch {digest}")

            facts = db.facts_for_receipt(rid)
            edges = db.edges_for_receipt(rid)
            if facts_hash_for(facts, edges) != payload.get("facts_hash"):
                errors.append(f"{rid}: facts_hash mismatch")

            plan_hash = payload.get("plan_hash")
            plan_row = (
                db.get_plan(plan_hash) if isinstance(plan_hash, str) else None
            )
            if plan_row is None:
                errors.append(f"{rid}: plan {plan_hash} is not archived")
            elif sha256_hex(canonical_json(plan_row["plan"])) != plan_hash:
                errors.append(f"{rid}: archived plan hash mismatch")

            targets = payload.get("targets", [])
            try:
                values = []
                for target in targets:
                    commitment = target["commitment"]
                    token = target.get("token", "")
                    if not vault.token_belongs(token, commitment):
                        errors.append(f"{rid}: token does not belong to commitment")
                    values.append(vault.resolve_commitment(commitment)[1])
                if sha256_hex(canonical_json(values)) != payload.get("args_hash"):
                    errors.append(f"{rid}: args_hash mismatch")
            except (KeyError, TypeError) as exc:
                errors.append(f"{rid}: cannot open targets: {exc}")
    finally:
        vault.close()
        db.close()

    return {"ok": not errors, "receipts": len(rows), "errors": errors}
