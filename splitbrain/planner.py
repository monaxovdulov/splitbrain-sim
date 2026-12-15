"""Локальный детерминированный планировщик (правила без LLM).

Используется в двух местах:
- внутри `FakeSota` на уровнях L2/L3 (чтобы демо работало офлайн без API-ключей);
- как резервный уровень L4 (local fallback), если внешняя SOTA отказала на L1–L3.
"""

from __future__ import annotations


def deterministic_plan(view: dict) -> dict:
    """Строит план проверок только по типам узлов, рёбрам и списку `available_checks`."""
    nodes = view.get("nodes", [])
    edges = view.get("edges", [])
    ops = {
        descriptor.split("(", 1)[0].strip()
        for descriptor in view.get("available_checks", [])
    }
    completed = {
        (a["op"], tuple(sorted(a.get("targets", []))))
        for a in view.get("completed_actions", [])
    }

    def is_done(op: str, targets: list[str]) -> bool:
        return (op, tuple(sorted(targets))) in completed

    relations = {e.get("relation") for e in edges}
    domains = [n for n in nodes if n.get("type") == "email_domain"]
    handles = [n for n in nodes if n.get("type") == "handle"]

    actions: list[dict] = []
    hypotheses: list[str] = []

    if domains and "whois_history" in ops and "registrant_email" not in relations:
        target = domains[0]["id"]
        if not is_done("whois_history", [target]):
            actions.append(
                {
                    "id": "a_whois",
                    "op": "whois_history",
                    "target": target,
                    "reason": "проверить связь регистранта для узла домена (email_domain)",
                }
            )

    if (
        len(handles) >= 2
        and "activity_heatmap_compare" in ops
        and "activity_overlap" not in relations
    ):
        targets = [handles[0]["id"], handles[1]["id"]]
        if not is_done("activity_heatmap_compare", targets):
            actions.append(
                {
                    "id": "a_activity",
                    "op": "activity_heatmap_compare",
                    "targets": targets,
                    "reason": "сравнить суточный ритм активности (activity heatmap) двух handle-узлов",
                }
            )

    if handles and "username_cross_platform" in ops:
        for handle in handles:
            if not is_done("username_cross_platform", [handle["id"]]):
                actions.append(
                    {
                        "id": f"a_platform_{handle['id'][:4]}",
                        "op": "username_cross_platform",
                        "target": handle["id"],
                        "reason": "проверить присутствие handle-узла на других платформах",
                    }
                )
                break

    if len(handles) >= 2:
        hypotheses.append(
            f"handle-узлы {handles[0]['id']} и {handles[1]['id']} вероятно принадлежат"
            " одному оператору (по признаку lexical_similarity)"
        )
    if domains:
        hypotheses.append(
            f"узел домена {domains[0]['id']} — главная точка проверки связи оператора"
        )
    if not hypotheses and nodes:
        hypotheses.append("структура графа проверена; дополнительных гипотез о связях нет")

    return {"hypotheses": hypotheses, "next_actions": actions}
