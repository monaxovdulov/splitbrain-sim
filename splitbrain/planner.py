"""Локальный детерминированный планировщик (правила без LLM).

Используется в двух местах:
- внутри `FakeSota` на уровнях L2/L3 (чтобы демо работало офлайн без API-ключей);
- как резервный уровень L4 (local fallback), если внешняя SOTA отказала на L1–L3.

Планировщик видит только обезличенный `GraphView`: типы узлов, рёбра, `available_checks`,
`action_params` и уже выполненные действия (`completed_actions`). Он не знает реальных
значений и не может выйти за пределы каталога операций.
"""

from __future__ import annotations

from .canonical import canonical_json


def deterministic_plan(view: dict) -> dict:
    """Строит план проверок по токенам, рёбрам и каталогу разрешённых операций."""
    nodes = view.get("nodes", [])
    edges = view.get("edges", [])
    ops = {
        descriptor.split("(", 1)[0].strip()
        for descriptor in view.get("available_checks", [])
    }
    completed: set[tuple[str, tuple[str, ...], str]] = set()
    for action in view.get("completed_actions", []):
        completed.add(
            (
                action["op"],
                tuple(sorted(action.get("targets", []))),
                canonical_json(action.get("params", {}) or {}).decode("utf-8"),
            )
        )

    def is_done(op: str, targets: list[str], params: dict | None = None) -> bool:
        return (
            op,
            tuple(sorted(targets)),
            canonical_json(params or {}).decode("utf-8"),
        ) in completed

    domains = [
        node for node in nodes if node.get("type") in ("domain", "email_domain")
    ]
    handles = [node for node in nodes if node.get("type") == "handle"]

    actions: list[dict] = []
    hypotheses: list[str] = []

    def add_action(
        action_id: str,
        op: str,
        targets: list[str],
        reason: str,
        params: dict | None = None,
    ) -> None:
        if not targets or op not in ops:
            return
        if len(targets) == 1:
            item: dict = {
                "id": action_id,
                "op": op,
                "target": targets[0],
                "reason": reason,
            }
        else:
            item = {
                "id": action_id,
                "op": op,
                "targets": list(targets),
                "reason": reason,
            }
        if params:
            item["params"] = params
        actions.append(item)

    # 1. WHOIS по домену, как только домен появился в графе (например, из profile_link).
    for domain in domains:
        if "whois_history" not in ops:
            break
        if not is_done("whois_history", [domain["id"]]):
            add_action(
                f"a_whois_{domain['id'][:4]}",
                "whois_history",
                [domain["id"]],
                "проверить связь регистранта для узла домена",
            )
            break

    # 2. Профиль/подписки/комменты — по одному действию каждого типа за волну.
    if "profile_snapshot" in ops:
        for handle in handles:
            if not is_done("profile_snapshot", [handle["id"]]):
                add_action(
                    f"a_profile_{handle['id'][:4]}",
                    "profile_snapshot",
                    [handle["id"]],
                    "собрать публичные атрибуты профиля для handle-узла",
                )
                break

    social_params = {"edge_types": ["following", "followers"]}
    if "social_edges" in ops:
        for handle in handles:
            if not is_done("social_edges", [handle["id"]], social_params):
                add_action(
                    f"a_social_{handle['id'][:4]}",
                    "social_edges",
                    [handle["id"]],
                    "перечислить подписки и подписчиков для handle-узла",
                    social_params,
                )
                break

    comments_params = {"window": "recent"}
    if "post_comments" in ops:
        for handle in handles:
            if not is_done("post_comments", [handle["id"]], comments_params):
                add_action(
                    f"a_comments_{handle['id'][:4]}",
                    "post_comments",
                    [handle["id"]],
                    "извлечь взаимодействия и категории интересов из комментариев",
                    comments_params,
                )
                break

    if "username_cross_platform" in ops:
        for handle in handles:
            if not is_done("username_cross_platform", [handle["id"]]):
                add_action(
                    f"a_platform_{handle['id'][:4]}",
                    "username_cross_platform",
                    [handle["id"]],
                    "проверить присутствие handle-узла на других платформах",
                )
                break

    # 3. Сравнение активности, когда в графе появилось два handle-узла.
    if len(handles) >= 2 and "activity_heatmap_compare" in ops:
        for i in range(len(handles)):
            for j in range(i + 1, len(handles)):
                targets = [handles[i]["id"], handles[j]["id"]]
                if not is_done("activity_heatmap_compare", targets):
                    add_action(
                        f"a_activity_{handles[i]['id'][:4]}",
                        "activity_heatmap_compare",
                        targets,
                        "сравнить суточный ритм активности (activity heatmap) двух handle-узлов",
                    )
                    break
            else:
                continue
            break

    # 4. Подтверждение взаимных подписок и расширение окружения вокруг найденной пары.
    mutual_pairs: list[tuple[str, str]] = []
    for edge in edges:
        if edge.get("relation") != "mutual_follow":
            continue
        pair = tuple(sorted((edge["from"], edge["to"])))
        if pair not in mutual_pairs:
            mutual_pairs.append(pair)

    if mutual_pairs and "mutual_follow_check" in ops:
        for a, b in mutual_pairs:
            if not is_done("mutual_follow_check", [a, b]):
                add_action(
                    f"a_mutual_{a[:4]}",
                    "mutual_follow_check",
                    [a, b],
                    "подтвердить взаимную подписку для пары handle-узлов",
                )
                break

    expand_params = {
        "hops": 1,
        "edge_types": ["followers"],
        "max_nodes": 25,
    }
    if mutual_pairs and "social_neighborhood_expand" in ops:
        anchor = next(
            (node for node in handles if node["id"] == mutual_pairs[0][0]),
            None,
        )
        if anchor is not None and not is_done(
            "social_neighborhood_expand", [anchor["id"]], expand_params
        ):
            add_action(
                f"a_expand_{anchor['id'][:4]}",
                "social_neighborhood_expand",
                [anchor["id"]],
                "расширить социальное окружение вокруг взаимной подписки (с бюджетом)",
                expand_params,
            )

    # 5. Гипотезы в токенах — без реальных значений.
    if len(handles) >= 2:
        hypotheses.append(
            f"handle-узлы {handles[0]['id']} и {handles[1]['id']} связаны подписками;"
            " взаимность может указывать на личное знакомство"
        )
    if mutual_pairs:
        hypotheses.append(
            f"пара handle-узлов {mutual_pairs[0][0]} и {mutual_pairs[0][1]} имеет"
            " взаимную подписку (mutual_follow)"
        )
    if domains:
        hypotheses.append(
            f"узел домена {domains[0]['id']} — точка проверки регистранта и контакта"
        )
    if not hypotheses and nodes:
        hypotheses.append(
            "структура графа проверена; дополнительных гипотез о связях нет"
        )

    return {"hypotheses": hypotheses, "next_actions": actions}
