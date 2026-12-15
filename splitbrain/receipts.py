"""Утилиты для квитанций (receipts) и хеширования извлечённых фактов.

Квитанция — это «чек» о том, что локальный раннер реально выполнил проверку.
Хеш-цепочка начинается с `GENESIS_PREV` (64 нуля) и связывает каждую новую квитанцию
с предыдущей через `prev_hash` (как коммиты в Git).
"""

from __future__ import annotations

from .canonical import canonical_json, sha256_hex

GENESIS_PREV = "0" * 64  # «нулевой» хеш перед самой первой квитанцией кейса


def normalize_facts(facts: list[dict]) -> list[dict]:
    items = [
        {"commitment": f["commitment"], "key": f["key"], "value": f["value"]}
        for f in facts
    ]
    return sorted(items, key=canonical_json)


def normalize_edges(edges: list[dict]) -> list[dict]:
    items = [
        {
            "from": e["from"],
            "to": e["to"],
            "relation": e["relation"],
            "attrs": e["attrs"],
        }
        for e in edges
    ]
    return sorted(items, key=canonical_json)


def facts_hash_for(facts: list[dict], edges: list[dict]) -> str:
    payload = {"facts": normalize_facts(facts), "edges": normalize_edges(edges)}
    return sha256_hex(canonical_json(payload))


def receipt_hash(payload: dict) -> str:
    body = {k: v for k, v in payload.items() if k not in ("hash", "sig")}
    return sha256_hex(canonical_json(body))
