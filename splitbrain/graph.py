"""Сборка обезличенного снимка графа (`GraphView`) и whitelist-ответов на `request_context`.

Что происходит здесь до отправки в SOTA:
1. Детерминированно считаются «скрытые фичи» (например, `lexical_similarity` —
   сходство строк через транслитерацию и расстояние Левенштейна), чтобы модель видела
   улику «ник похож на фамилию» в виде числа `score`, не видя самих строк.
2. По уровню абстракции `tier` (L1 → L2 → L3) отбрасываются лишние детали.
3. Реальные значения заменяются на случайные токены из Vault, а списки узлов и рёбер
   перемешиваются, чтобы скрыть порядок сбора (побочный канал / side-channel).
"""

from __future__ import annotations

import re
import secrets

from .journal import CaseDB
from .vault import Vault

_TRANSLIT = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}

CONTEXT_WHITELIST = ("degree", "category_tags", "score_histogram")
LEXICAL_THRESHOLD = 0.30


def transliterate(text: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in text.lower())


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def lexical_similarity(a: str, b: str) -> float:
    def one_way(x: str, y: str) -> float:
        x_norm = transliterate(x)
        y_norm = y.lower()
        x_compact = re.sub(r"[^a-z0-9]", "", x_norm)
        y_compact = re.sub(r"[^a-z0-9]", "", y_norm)
        if not x_compact or not y_compact:
            return 0.0
        lev = 1.0 - levenshtein(x_compact, y_compact) / max(
            len(x_compact), len(y_compact)
        )
        x_tokens = set(re.findall(r"[a-z]{4,}", x_norm))
        matched = [tok for tok in x_tokens if tok in y_compact]
        token_score = len(matched) / len(x_tokens) if x_tokens else 0.0
        return 0.5 * lev + 0.5 * token_score

    return round(max(one_way(a, b), one_way(b, a)), 2)


def _latest_attrs(facts: list[dict]) -> dict[str, dict]:
    attrs: dict[str, dict] = {}
    for fact in facts:
        attrs.setdefault(fact["commitment"], {})[fact["key"]] = fact["value"]
    return attrs


def _dedupe_edges(rows: list[dict]) -> list[dict]:
    latest: dict[tuple[str, str, str], dict] = {}
    order: list[tuple[str, str, str]] = []
    for edge in rows:
        key = (edge["from"], edge["to"], edge["relation"])
        if key not in latest:
            order.append(key)
        latest[key] = edge
    return [latest[key] for key in order]


def _bucket(value: float) -> str:
    if value >= 0.8:
        return "high"
    if value >= 0.5:
        return "medium"
    return "low"


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _node_attrs(attrs: dict, tier: int, degree: int) -> dict:
    if tier <= 1:
        return dict(attrs)
    if tier == 2:
        out: dict = {}
        for key, value in attrs.items():
            if isinstance(value, str):
                out[key] = value
            elif _is_number(value):
                out[f"{key}_bucket"] = _bucket(float(value))
        return out
    return {"degree": degree}


def _edge_attrs(attrs: dict, tier: int) -> dict:
    if tier <= 1:
        return dict(attrs)
    if tier == 2:
        out: dict = {}
        for key, value in attrs.items():
            if isinstance(value, str):
                out[key] = value
            elif _is_number(value):
                out[f"{key}_bucket"] = _bucket(float(value))
        return out
    return {key: value for key, value in attrs.items() if _is_number(value)}


def build_view(
    vault: Vault,
    case_db: CaseDB,
    task_type: str,
    available_checks: list[str],
    tier: int,
    completed_actions: list[dict] | None = None,
) -> dict:
    entities = vault.list_entities()
    attrs_by_c = _latest_attrs(case_db.all_facts())
    edges = _dedupe_edges(case_db.all_edges())
    existing = {(e["from"], e["to"], e["relation"]) for e in edges}

    persons = [e for e in entities if e["kind"] == "person"]
    handles = [e for e in entities if e["kind"] == "handle"]

    for person in persons:
        for handle in handles:
            score = lexical_similarity(person["real_value"], handle["real_value"])
            if score < LEXICAL_THRESHOLD:
                continue
            frm, to = handle["commitment"], person["commitment"]
            key = (frm, to, "lexical_similarity")
            if key not in existing:
                edges.append(
                    {
                        "from": frm,
                        "to": to,
                        "relation": "lexical_similarity",
                        "attrs": {"score": score},
                    }
                )
                existing.add(key)

    for i, h1 in enumerate(handles):
        for h2 in handles[i + 1 :]:
            if h1["commitment"] == h2["commitment"]:
                continue
            score = lexical_similarity(h1["real_value"], h2["real_value"])
            if score < LEXICAL_THRESHOLD:
                continue
            frm, to = sorted([h1["commitment"], h2["commitment"]])
            key = (frm, to, "lexical_similarity")
            if key not in existing:
                edges.append(
                    {
                        "from": frm,
                        "to": to,
                        "relation": "lexical_similarity",
                        "attrs": {"score": score},
                    }
                )
                existing.add(key)

    degree: dict[str, int] = {}
    for edge in edges:
        degree[edge["from"]] = degree.get(edge["from"], 0) + 1
        degree[edge["to"]] = degree.get(edge["to"], 0) + 1

    tokens = {ent["commitment"]: vault.token_for(ent["commitment"]) for ent in entities}

    nodes = []
    for ent in entities:
        commitment = ent["commitment"]
        nodes.append(
            {
                "id": tokens[commitment],
                "type": ent["kind"],
                "attrs": _node_attrs(
                    attrs_by_c.get(commitment, {}), tier, degree.get(commitment, 0)
                ),
            }
        )

    edge_out = []
    for edge in edges:
        item = {
            "from": tokens[edge["from"]],
            "to": tokens[edge["to"]],
            "relation": edge["relation"],
        }
        item.update(_edge_attrs(edge["attrs"], tier))
        edge_out.append(item)

    completed_out = []
    for action in completed_actions or []:
        toks = [vault.token_for(c) for c in action["commitments"]]
        completed_out.append({"op": action["op"], "targets": toks})

    rng = secrets.SystemRandom()
    rng.shuffle(nodes)
    rng.shuffle(edge_out)
    rng.shuffle(completed_out)

    return {
        "task": task_type,
        "tier": tier,
        "nodes": nodes,
        "edges": edge_out,
        "available_checks": list(available_checks),
        "completed_actions": completed_out,
    }


def build_context_response(
    vault: Vault,
    case_db: CaseDB,
    view: dict,
    node_refs: list[str],
    fields: list[str],
) -> dict:
    allowed = [f for f in fields if f in CONTEXT_WHITELIST]
    denied = [f for f in fields if f not in CONTEXT_WHITELIST]
    if not allowed:
        return {
            "context_denied": True,
            "reason": "fields_not_allowed",
            "allowed_fields": list(CONTEXT_WHITELIST),
            "denied_fields": denied,
        }

    node_ids = {n["id"] for n in view.get("nodes", [])}
    attrs_by_c = _latest_attrs(case_db.all_facts())
    edges = _dedupe_edges(case_db.all_edges())

    data = {}
    for ref in node_refs:
        if ref not in node_ids:
            continue
        try:
            commitment = vault.resolve_token(ref)
        except KeyError:
            continue
        out: dict = {}
        incident = [
            e for e in edges if e["from"] == commitment or e["to"] == commitment
        ]
        if "degree" in allowed:
            out["degree"] = len(incident)
        if "category_tags" in allowed:
            out["category_tags"] = {
                k: v
                for k, v in attrs_by_c.get(commitment, {}).items()
                if isinstance(v, str)
            }
        if "score_histogram" in allowed:
            hist = {"low": 0, "medium": 0, "high": 0}
            for edge in incident:
                for value in edge["attrs"].values():
                    if _is_number(value):
                        hist[_bucket(float(value))] += 1
            out["score_histogram"] = hist
        data[ref] = out

    return {
        "context_granted": True,
        "nodes": data,
        "fields": allowed,
        "denied_fields": denied,
    }
