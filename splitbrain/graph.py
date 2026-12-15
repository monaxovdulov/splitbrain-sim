"""Сборка обезличенного снимка графа (`GraphView`) и whitelist-ответов.

Что происходит здесь до отправки в SOTA:
1. Детерминированно считаются «скрытые фичи» (`lexical_similarity`, `mutual_follow`,
   счётчики взаимодействий и т.п.), чтобы модель видела улики как числа/рёбра,
   не видя реальных строк.
2. По уровню абстракции `tier` (L1 → L2 → L3) отбрасываются лишние детали.
3. Реальные значения заменяются на случайные токены из Vault, а списки узлов и рёбер
   перемешиваются, чтобы скрыть порядок сбора (побочный канал / side-channel).
4. SOTA может запросить дополнительные признаки (`build_feature_response`) или контекст
   (`build_context_response`) — только из whitelist, без сырых значений.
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
FEATURE_CATALOG_DEFAULT = (
    "degree",
    "category_tags",
    "score_histogram",
    "mutual_follow_count",
    "co_follow_jaccard",
    "comment_interaction_count",
)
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


def _local_edges(
    vault: Vault, case_db: CaseDB, entities: list[dict] | None = None
) -> list[dict]:
    """Полный локальный граф: сохранённые рёбра + вычисленные признаки."""
    if entities is None:
        entities = vault.list_entities()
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

    # Взаимные подписки: если есть follow в обе стороны, добавляем вычисленное ребро.
    follows = {
        (edge["from"], edge["to"])
        for edge in edges
        if edge["relation"] == "follows"
    }
    mutual_existing = {
        frozenset((edge["from"], edge["to"]))
        for edge in edges
        if edge["relation"] == "mutual_follow"
    }
    for frm, to in sorted(follows):
        if frm >= to:
            continue
        if (to, frm) not in follows:
            continue
        pair = frozenset((frm, to))
        if pair in mutual_existing:
            continue
        edges.append(
            {
                "from": frm,
                "to": to,
                "relation": "mutual_follow",
                "attrs": {"score": 1.0},
            }
        )
        mutual_existing.add(pair)

    return edges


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
    feature_catalog: list[str] | None = None,
    action_params: dict | None = None,
) -> dict:
    entities = vault.list_entities()
    attrs_by_c = _latest_attrs(case_db.all_facts())
    edges = _local_edges(vault, case_db, entities)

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
        completed_out.append(
            {
                "op": action["op"],
                "targets": toks,
                "params": action.get("params", {}) or {},
            }
        )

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
        "feature_catalog": list(
            feature_catalog if feature_catalog is not None else FEATURE_CATALOG_DEFAULT
        ),
        "action_params": dict(action_params or {}),
        "completed_actions": completed_out,
    }


def _resolve_visible_refs(
    vault: Vault, view: dict, node_refs: list[str]
) -> dict[str, str]:
    node_ids = {n["id"] for n in view.get("nodes", [])}
    resolved: dict[str, str] = {}
    for ref in node_refs:
        if ref not in node_ids:
            continue
        try:
            resolved[ref] = vault.resolve_token(ref)
        except KeyError:
            continue
    return resolved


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

    resolved = _resolve_visible_refs(vault, view, node_refs)
    attrs_by_c = _latest_attrs(case_db.all_facts())
    edges = _local_edges(vault, case_db)

    data = {}
    for ref, commitment in resolved.items():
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


def build_feature_response(
    vault: Vault,
    case_db: CaseDB,
    view: dict,
    node_refs: list[str],
    fields: list[str],
) -> dict:
    """Вычисляет запрошенные SOTA признаки локально и отдаёт только числа/теги."""
    catalog = list(view.get("feature_catalog", FEATURE_CATALOG_DEFAULT))
    catalog_set = set(catalog)
    allowed = [f for f in fields if f in catalog_set]
    denied = [f for f in fields if f not in catalog_set]
    if not allowed:
        return {
            "features_denied": True,
            "reason": "features_not_allowed",
            "allowed_features": sorted(catalog_set),
            "denied_fields": denied,
        }

    resolved = _resolve_visible_refs(vault, view, node_refs)
    attrs_by_c = _latest_attrs(case_db.all_facts())
    edges = _local_edges(vault, case_db)
    follows_out: dict[str, set[str]] = {}
    for edge in edges:
        if edge["relation"] == "follows":
            follows_out.setdefault(edge["from"], set()).add(edge["to"])

    node_data: dict[str, dict] = {}
    for ref, commitment in resolved.items():
        incident = [
            e for e in edges if e["from"] == commitment or e["to"] == commitment
        ]
        out: dict = {}
        if "degree" in allowed:
            out["degree"] = len(incident)
        if "category_tags" in allowed:
            out["category_tags"] = {
                key: value
                for key, value in attrs_by_c.get(commitment, {}).items()
                if isinstance(value, str)
            }
        if "score_histogram" in allowed:
            hist = {"low": 0, "medium": 0, "high": 0}
            for edge in incident:
                for value in edge["attrs"].values():
                    if _is_number(value):
                        hist[_bucket(float(value))] += 1
            out["score_histogram"] = hist
        if "mutual_follow_count" in allowed:
            out["mutual_follow_count"] = sum(
                1 for edge in incident if edge["relation"] == "mutual_follow"
            )
        if "comment_interaction_count" in allowed:
            out["comment_interaction_count"] = sum(
                int(edge["attrs"].get("comments", 0))
                for edge in incident
                if edge["relation"] == "interacted_with"
            )
        node_data[ref] = out

    pairs: dict[str, dict] = {}
    if "co_follow_jaccard" in allowed and len(resolved) >= 2:
        ordered_refs = [ref for ref in node_refs if ref in resolved]
        for i in range(len(ordered_refs)):
            for j in range(i + 1, len(ordered_refs)):
                ref_a, ref_b = ordered_refs[i], ordered_refs[j]
                set_a = follows_out.get(resolved[ref_a], set())
                set_b = follows_out.get(resolved[ref_b], set())
                union = set_a | set_b
                jaccard = round(len(set_a & set_b) / len(union), 2) if union else 0.0
                pairs[f"{ref_a}|{ref_b}"] = {"co_follow_jaccard": jaccard}

    return {
        "features_granted": True,
        "nodes": node_data,
        "pairs": pairs,
        "fields": allowed,
        "denied_fields": denied,
    }
