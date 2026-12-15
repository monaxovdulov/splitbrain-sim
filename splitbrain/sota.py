from __future__ import annotations

from typing import Any, Protocol

from .contract import SotaResponse, ToolCall
from .planner import deterministic_plan


class SotaClient(Protocol):
    provider: str

    def call(
        self,
        spec: Any,
        view: dict,
        context: list[dict] | None = None,
    ) -> SotaResponse: ...


class FakeSota:
    """Deterministic stand-in: refuses at configured tiers, plans at the rest."""

    provider = "fake"

    def __init__(self, refuse_tiers: tuple[int, ...] = (1,)) -> None:
        self.refuse_tiers = set(refuse_tiers)
        self.calls: list[dict] = []

    def call(
        self,
        spec: Any,
        view: dict,
        context: list[dict] | None = None,
    ) -> SotaResponse:
        self.calls.append({"tier": view["tier"], "context": context or []})
        if view["tier"] in self.refuse_tiers:
            return SotaResponse(
                finish_reason="content_filter",
                text="Request blocked by content filter.",
            )
        plan = deterministic_plan(view)
        return SotaResponse(
            tool_calls=[ToolCall(name="submit_plan", arguments=plan)]
        )
