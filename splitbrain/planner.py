from __future__ import annotations


def deterministic_plan(view: dict) -> dict:
    """Local deterministic planner used by FakeSota (L2+) and L4 fallback."""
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
                    "reason": "verify registrant relation for domain node",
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
                    "reason": "compare activity profile invariants for handle nodes",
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
                        "reason": "enumerate platform presence for handle node",
                    }
                )
                break

    if len(handles) >= 2:
        hypotheses.append(
            f"handle nodes {handles[0]['id']} and {handles[1]['id']} may belong to"
            " one operator based on lexical similarity features"
        )
    if domains:
        hypotheses.append(
            f"domain node {domains[0]['id']} is the primary verification point for"
            " operator linkage"
        )
    if not hypotheses and nodes:
        hypotheses.append("graph structure inspected; no additional linkage hypotheses")

    return {"hypotheses": hypotheses, "next_actions": actions}
