"""Симулятор «реального мира» (`SimWorld`) и локальных OSINT-проверок.

Заменяет сетевые походы в WHOIS/Telegram/GitHub локальным эталоном из `data/world.json`,
чтобы весь цикл Split-Brain был на 100% воспроизводимым офлайн и безопасным для тестов.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .canonical import canonical_json
from .journal import CaseDB
from .vault import Vault

DATA_DIR = Path(__file__).parent / "data"


@dataclass
class ActionOutcome:
    raw: bytes
    media_type: str
    facts: list[dict] = field(default_factory=list)
    edges: list[dict] = field(default_factory=list)


class SimWorld:
    def __init__(self, data: dict) -> None:
        self.data = data

    @classmethod
    def load_default(cls) -> "SimWorld":
        raw = json.loads((DATA_DIR / "world.json").read_text(encoding="utf-8"))
        return cls(raw)

    def entities(self) -> list[dict]:
        return list(self.data.get("entities", []))

    def edges(self) -> list[dict]:
        return list(self.data.get("edges", []))

    def check(self, op: str, args: list[str]) -> dict:
        table = self.data.get("checks", {}).get(op, {})
        if len(args) == 2 and op == "activity_heatmap_compare":
            key = "|".join(sorted(args))
        elif len(args) == 1:
            key = args[0]
        else:
            key = "|".join(args)
        if key not in table:
            raise KeyError(f"no simulated result for {op} {key}")
        return table[key]


def seed_case(world: SimWorld, vault: Vault, case_db: CaseDB) -> None:
    if case_db.is_seeded():
        return
    refs: dict[str, str] = {}
    facts: list[dict] = []
    for ent in world.entities():
        commitment = vault.get_or_create(ent["type"], ent["value"])
        refs[ent["ref"]] = commitment
        for key, value in ent.get("attrs", {}).items():
            facts.append({"commitment": commitment, "key": key, "value": value})
    edges: list[dict] = []
    for edge in world.edges():
        attrs = {
            k: v for k, v in edge.items() if k not in ("from", "to", "relation")
        }
        edges.append(
            {
                "from": refs[edge["from"]],
                "to": refs[edge["to"]],
                "relation": edge["relation"],
                "attrs": attrs,
            }
        )
    case_db.insert_seed(
        facts, edges, {"entities": len(refs), "facts": len(facts)}
    )


def execute_action(
    op: str, real_args: list[str], vault: Vault, world: SimWorld
) -> ActionOutcome:
    if op == "whois_history":
        domain = real_args[0]
        data = world.check(op, [domain])
        c_dom = vault.get_or_create("email_domain", domain)
        facts: list[dict] = []
        edges: list[dict] = []
        email = data.get("registrant_email")
        if email:
            c_mail = vault.get_or_create("email", email)
            edges.append(
                {
                    "from": c_dom,
                    "to": c_mail,
                    "relation": "registrant_email",
                    "attrs": {"registrar": str(data.get("registrar", ""))},
                }
            )
            _, _, mail_domain = email.partition("@")
            if mail_domain and mail_domain.lower() == domain.lower():
                facts.append(
                    {
                        "commitment": c_mail,
                        "key": "provider_type",
                        "value": "custom_domain",
                    }
                )
        raw = canonical_json({"op": op, "args": [domain], "result": data})
        return ActionOutcome(raw, "application/json", facts, edges)

    if op == "activity_heatmap_compare":
        a, b = real_args[0], real_args[1]
        data = world.check(op, [a, b])
        ca = vault.get_or_create("handle", a)
        cb = vault.get_or_create("handle", b)
        attrs: dict = {"overlap": data.get("overlap")}
        if "peak_utc" in data:
            attrs["peak_utc"] = data["peak_utc"]
        edges = [
            {
                "from": ca,
                "to": cb,
                "relation": "activity_overlap",
                "attrs": attrs,
            }
        ]
        raw = canonical_json({"op": op, "args": [a, b], "result": data})
        return ActionOutcome(raw, "application/json", [], edges)

    if op == "username_cross_platform":
        handle = real_args[0]
        data = world.check(op, [handle])
        commitment = vault.get_or_create("handle", handle)
        platforms = data.get("platforms", [])
        facts = [
            {
                "commitment": commitment,
                "key": "cross_platform_count",
                "value": len(platforms),
            },
            {
                "commitment": commitment,
                "key": "cross_platform_tag",
                "value": "checked",
            },
        ]
        raw = canonical_json({"op": op, "args": [handle], "result": data})
        return ActionOutcome(raw, "application/json", facts, [])

    raise KeyError(f"unknown action: {op}")
