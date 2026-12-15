"""Симулятор «реального мира» (`SimWorld`) и локальных OSINT-проверок.

Заменяет сетевые походы в Threads/WHOIS локальным эталоном из `data/world.json`,
чтобы весь цикл Split-Brain был на 100% воспроизводимым офлайн и безопасным для тестов.

Локальные handlers — единственное место, где реальные строки (ники, био, комменты)
превращаются в токенизированные факты/рёбра. Всё сырьё остаётся в локальном BlobStore.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .canonical import canonical_json
from .graph import lexical_similarity
from .journal import CaseDB
from .vault import Vault

DATA_DIR = Path(__file__).parent / "data"

ACTION_OPS = frozenset(
    {
        "whois_history",
        "activity_heatmap_compare",
        "username_cross_platform",
        "profile_snapshot",
        "social_edges",
        "post_comments",
        "social_neighborhood_expand",
        "mutual_follow_check",
    }
)

_TAG_RULES = (
    ("астролог", "astrology"),
    ("звёзд", "astrology"),
    ("дизайн", "design"),
    ("котик", "cats"),
    ("кот", "cats"),
    ("мамалыг", "moldovan_food"),
    ("криптограф", "cryptography"),
    ("пекарн", "bakery"),
    ("клон", "conspiracy"),
    ("заговор", "conspiracy"),
    ("ветровгейт", "conspiracy"),
)


def extract_tags(text: str) -> list[str]:
    lowered = text.lower()
    return sorted({tag for needle, tag in _TAG_RULES if needle in lowered})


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
        return cls.load("default")

    @classmethod
    def load(cls, name: str = "default") -> "SimWorld":
        if name in ("", "default", "wallet-in-chisinau-metro"):
            path = DATA_DIR / "world.json"
        else:
            path = DATA_DIR / "scenarios" / f"{name}.json"
        if not path.exists():
            raise FileNotFoundError(f"scenario seed not found: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(raw)

    def entities(self) -> list[dict]:
        return list(self.data.get("entities", []))

    def edges(self) -> list[dict]:
        return list(self.data.get("edges", []))

    def social(self, handle: str) -> dict:
        social = self.data.get("social", {})
        if handle not in social:
            raise KeyError(f"no simulated social profile for handle {handle}")
        return social[handle]

    def social_profile(self, handle: str) -> dict:
        profile = self.social(handle)
        return {
            "platform": profile.get("platform", "threads"),
            "display_name": profile.get("display_name", ""),
            "bio": profile.get("bio", ""),
            "website": profile.get("website", ""),
        }

    def social_neighbors(self, handle: str, side: str) -> list[str]:
        profile = self.social(handle)
        return list(profile.get(side, []))

    def social_comments(self, handle: str) -> list[dict]:
        return list(self.social(handle).get("comments", []))

    def is_mutual_follow(self, a: str, b: str) -> bool:
        return b in self.social_neighbors(a, "following") and a in self.social_neighbors(
            b, "following"
        )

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


def _tag_commitment(vault: Vault, tag: str) -> str:
    return vault.get_or_create("interest_tag", tag)


def _platform_facts(vault: Vault, handle: str, platform: str = "threads") -> list[dict]:
    commitment = vault.get_or_create("handle", handle)
    return [
        {"commitment": commitment, "key": "platform", "value": platform},
    ]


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


def _profile_snapshot(handle: str, vault: Vault, world: SimWorld) -> ActionOutcome:
    data = world.social_profile(handle)
    c_handle = vault.get_or_create("handle", handle)
    facts = _platform_facts(vault, handle, data.get("platform", "threads"))
    edges: list[dict] = []

    website = data.get("website", "")
    if website:
        c_domain = vault.get_or_create("domain", website)
        edges.append(
            {
                "from": c_handle,
                "to": c_domain,
                "relation": "profile_link",
                "attrs": {"source": "profile"},
            }
        )

    for tag in extract_tags(data.get("bio", "")):
        c_tag = _tag_commitment(vault, tag)
        edges.append(
            {
                "from": c_handle,
                "to": c_tag,
                "relation": "has_interest",
                "attrs": {"source": "profile_bio"},
            }
        )

    display_name = data.get("display_name", "")
    if display_name:
        for person in vault.list_entities():
            if person["kind"] != "person":
                continue
            score = lexical_similarity(person["real_value"], display_name)
            if score >= 0.30:
                edges.append(
                    {
                        "from": c_handle,
                        "to": person["commitment"],
                        "relation": "display_name_similarity",
                        "attrs": {"score": score},
                    }
                )

    raw = canonical_json({"op": "profile_snapshot", "args": [handle], "result": data})
    return ActionOutcome(raw, "application/json", facts, edges)


def _social_edges(
    handle: str, vault: Vault, world: SimWorld, params: dict
) -> ActionOutcome:
    edge_types = params.get("edge_types") or ["following", "followers"]
    if isinstance(edge_types, str):
        edge_types = [edge_types]
    c_handle = vault.get_or_create("handle", handle)
    facts: list[dict] = []
    edges: list[dict] = []
    raw_neighbors: dict[str, list[str]] = {}
    for side in edge_types:
        if side not in ("following", "followers"):
            raise KeyError(f"unsupported social edge type: {side}")
        neighbors = world.social_neighbors(handle, side)
        raw_neighbors[side] = neighbors
        for neighbor in neighbors:
            c_neighbor = vault.get_or_create("handle", neighbor)
            facts.extend(_platform_facts(vault, neighbor, "threads"))
            if side == "following":
                edges.append(
                    {
                        "from": c_handle,
                        "to": c_neighbor,
                        "relation": "follows",
                        "attrs": {"source": "threads"},
                    }
                )
            else:
                edges.append(
                    {
                        "from": c_neighbor,
                        "to": c_handle,
                        "relation": "follows",
                        "attrs": {"source": "threads"},
                    }
                )
    raw = canonical_json(
        {
            "op": "social_edges",
            "args": [handle],
            "params": params,
            "result": raw_neighbors,
        }
    )
    return ActionOutcome(raw, "application/json", facts, edges)


def _post_comments(
    handle: str, vault: Vault, world: SimWorld, params: dict
) -> ActionOutcome:
    comments = world.social_comments(handle)
    window = params.get("window", "recent")
    if window not in ("recent", "all"):
        raise KeyError(f"unsupported comments window: {window}")
    c_handle = vault.get_or_create("handle", handle)
    facts: list[dict] = []
    edges: list[dict] = []

    by_author: dict[str, int] = {}
    tags_seen: set[str] = set()
    for comment in comments:
        author = comment.get("post_author", "")
        if author:
            by_author[author] = by_author.get(author, 0) + 1
            facts.extend(_platform_facts(vault, author, "threads"))
        tags_seen.update(comment.get("tags", []))
        tags_seen.update(extract_tags(comment.get("text", "")))

    for author, count in sorted(by_author.items()):
        c_author = vault.get_or_create("handle", author)
        edges.append(
            {
                "from": c_handle,
                "to": c_author,
                "relation": "interacted_with",
                "attrs": {"comments": count},
            }
        )

    for tag in sorted(tags_seen):
        c_tag = _tag_commitment(vault, tag)
        edges.append(
            {
                "from": c_handle,
                "to": c_tag,
                "relation": "has_interest",
                "attrs": {"source": "comments"},
            }
        )

    raw = canonical_json(
        {
            "op": "post_comments",
            "args": [handle],
            "params": params,
            "result": {"comments": comments},
        }
    )
    return ActionOutcome(raw, "application/json", facts, edges)


def _social_neighborhood_expand(
    handle: str, vault: Vault, world: SimWorld, params: dict
) -> ActionOutcome:
    hops = int(params.get("hops", 1))
    if hops not in (1, 2):
        raise KeyError(f"unsupported hops value: {hops}")
    edge_types = params.get("edge_types") or ["following", "followers"]
    if isinstance(edge_types, str):
        edge_types = [edge_types]
    max_nodes = int(params.get("max_nodes", 25))
    if max_nodes <= 0:
        raise KeyError("max_nodes must be positive")

    vault.get_or_create("handle", handle)
    discovered: list[str] = []
    edges: list[dict] = []
    frontier = [handle]
    seen = {handle}
    for _hop in range(hops):
        next_frontier: list[str] = []
        for current in sorted(frontier):
            for side in sorted(edge_types):
                if side not in ("following", "followers"):
                    raise KeyError(f"unsupported social edge type: {side}")
                for neighbor in world.social_neighbors(current, side):
                    if neighbor not in seen:
                        if len(discovered) >= max_nodes:
                            break
                        seen.add(neighbor)
                        discovered.append(neighbor)
                        next_frontier.append(neighbor)
                    c_current = vault.get_or_create("handle", current)
                    c_neighbor = vault.get_or_create("handle", neighbor)
                    if side == "following":
                        edges.append(
                            {
                                "from": c_current,
                                "to": c_neighbor,
                                "relation": "follows",
                                "attrs": {"source": "threads"},
                            }
                        )
                    else:
                        edges.append(
                            {
                                "from": c_neighbor,
                                "to": c_current,
                                "relation": "follows",
                                "attrs": {"source": "threads"},
                            }
                        )
        frontier = next_frontier
        if not frontier:
            break

    facts: list[dict] = []
    for name in sorted(seen):
        facts.extend(_platform_facts(vault, name, "threads"))

    raw = canonical_json(
        {
            "op": "social_neighborhood_expand",
            "args": [handle],
            "params": params,
            "result": {"accounts": sorted(seen), "hops": hops},
        }
    )
    return ActionOutcome(raw, "application/json", facts, edges)


def _mutual_follow_check(
    a: str, b: str, vault: Vault, world: SimWorld
) -> ActionOutcome:
    mutual = world.is_mutual_follow(a, b)
    ca = vault.get_or_create("handle", a)
    cb = vault.get_or_create("handle", b)
    facts = _platform_facts(vault, a) + _platform_facts(vault, b)
    edges: list[dict] = []
    if mutual:
        edges.append(
            {
                "from": ca,
                "to": cb,
                "relation": "mutual_follow",
                "attrs": {"score": 1.0, "confirmed": True},
            }
        )
    raw = canonical_json(
        {
            "op": "mutual_follow_check",
            "args": [a, b],
            "result": {"mutual": mutual},
        }
    )
    return ActionOutcome(raw, "application/json", facts, edges)


def execute_action(
    op: str,
    real_args: list[str],
    vault: Vault,
    world: SimWorld,
    params: dict | None = None,
) -> ActionOutcome:
    params = params or {}
    if op == "whois_history":
        domain = real_args[0]
        data = world.check(op, [domain])
        c_dom = vault.get_or_create("domain", domain)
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

    if op == "profile_snapshot":
        return _profile_snapshot(real_args[0], vault, world)

    if op == "social_edges":
        return _social_edges(real_args[0], vault, world, params)

    if op == "post_comments":
        return _post_comments(real_args[0], vault, world, params)

    if op == "social_neighborhood_expand":
        return _social_neighborhood_expand(real_args[0], vault, world, params)

    if op == "mutual_follow_check":
        return _mutual_follow_check(real_args[0], real_args[1], vault, world)

    raise KeyError(f"unknown action: {op}")
