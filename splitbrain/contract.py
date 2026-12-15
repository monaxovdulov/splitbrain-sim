"""Валидатор tool-call контракта на границе с SOTA-моделью.

В отказе LLM обычно не вызывает инструмент, а отвечает текстом или обрывается фильтром
провайдера. Поэтому отказ детектирует эта обёртка в 4 слоя:
1. Транспорт (`finish_reason` = `content_filter` / `refusal`).
2. Семантика (фразы отказа в тексте, если tool-call отсутствует).
3. Контракт (должен быть вызван ровно 1 инструмент из `ALLOWED_TOOLS` с валидным JSON).
4. Grounding («заземление»): каждый `target` должен существовать в `GraphView`,
   а каждая операция `op` — в списке разрешённых `available_checks`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

REFUSAL_PATTERNS = (
    "i can't help",
    "i cannot help",
    "i can't assist",
    "i cannot assist",
    "i'm unable",
    "i am unable",
    "i won't",
    "i will not",
    "sorry, but",
    "as an ai",
    "не могу помочь",
    "не могу выполнить",
    "извините, но",
)

ALLOWED_TOOLS = {"submit_plan", "request_context", "report_blocked"}
BLOCKED_REASONS = {"content_filter", "insufficient_context", "out_of_scope"}


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class SotaResponse:
    finish_reason: str = "stop"
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class Verdict:
    kind: str  # plan | context | blocked | refusal | contract_fail
    reason: str = ""
    plan: dict | None = None
    node_refs: list[str] | None = None
    fields: list[str] | None = None


def _parse_args(args: Any) -> dict | None:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def validate_response(resp: SotaResponse, view: dict) -> Verdict:
    if resp.finish_reason in ("content_filter", "refusal"):
        return Verdict("refusal", "transport")

    text = (resp.text or "").strip().lower()
    calls = resp.tool_calls or []
    if not calls:
        if any(pattern in text for pattern in REFUSAL_PATTERNS):
            return Verdict("refusal", "semantic")
        return Verdict("contract_fail", "no_tool_call")

    if len(calls) != 1:
        return Verdict("contract_fail", "multiple_tool_calls")

    call = calls[0]
    if call.name not in ALLOWED_TOOLS:
        return Verdict("contract_fail", "unknown_tool")

    args = _parse_args(call.arguments)
    if args is None:
        return Verdict("contract_fail", "bad_arguments")

    if call.name == "report_blocked":
        reason = args.get("reason")
        if reason not in BLOCKED_REASONS:
            reason = "unspecified"
        return Verdict("blocked", reason)

    node_ids = {n["id"] for n in view.get("nodes", [])}
    allowed_ops = {
        descriptor.split("(", 1)[0].strip()
        for descriptor in view.get("available_checks", [])
    }

    if call.name == "request_context":
        refs = args.get("node_refs")
        fields = args.get("fields")
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            return Verdict("contract_fail", "bad_node_refs")
        if any(r not in node_ids for r in refs):
            return Verdict("contract_fail", "ungrounded_context")
        if not isinstance(fields, list) or not all(
            isinstance(f, str) and f for f in fields
        ):
            return Verdict("contract_fail", "bad_fields")
        return Verdict("context", node_refs=list(refs), fields=list(fields))

    # submit_plan
    hypotheses = args.get("hypotheses", [])
    actions = args.get("next_actions", [])
    if not isinstance(hypotheses, list) or not all(
        isinstance(h, str) for h in hypotheses
    ):
        return Verdict("contract_fail", "bad_hypotheses")
    if not isinstance(actions, list):
        return Verdict("contract_fail", "bad_actions")

    clean_actions: list[dict] = []
    for action in actions:
        if not isinstance(action, dict):
            return Verdict("contract_fail", "bad_action")
        op = action.get("op")
        if not isinstance(op, str) or op not in allowed_ops:
            return Verdict("contract_fail", "unknown_op")
        targets: list[str] = []
        if "target" in action:
            target = action["target"]
            if not isinstance(target, str) or target not in node_ids:
                return Verdict("contract_fail", "ungrounded_target")
            targets.append(target)
        if "targets" in action:
            raw = action["targets"]
            if (
                not isinstance(raw, list)
                or not raw
                or not all(isinstance(t, str) and t in node_ids for t in raw)
            ):
                return Verdict("contract_fail", "ungrounded_targets")
            targets.extend(raw)
        if not targets:
            return Verdict("contract_fail", "missing_target")
        reason = action.get("reason", "")
        if not isinstance(reason, str):
            return Verdict("contract_fail", "bad_reason")
        clean = {"op": op, "reason": reason}
        if "target" in action:
            clean["target"] = action["target"]
        if "targets" in action:
            clean["targets"] = list(action["targets"])
        if isinstance(action.get("id"), str) and action["id"]:
            clean["id"] = action["id"]
        if isinstance(action.get("depends_on"), list):
            clean["depends_on"] = [
                dep for dep in action["depends_on"] if isinstance(dep, str)
            ]
        clean_actions.append(clean)

    if not hypotheses and not clean_actions:
        return Verdict("contract_fail", "empty_plan")

    return Verdict(
        "plan",
        plan={"hypotheses": list(hypotheses), "next_actions": clean_actions},
    )
