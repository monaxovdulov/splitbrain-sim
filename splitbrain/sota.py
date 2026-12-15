"""Интерфейс внешней сильной модели (`SotaClient`) и локальная заглушка `FakeSota`.

`FakeSota` имитирует поведение реальной SOTA-модели с фильтрами безопасности:
на заданных уровнях (по умолчанию L1) она возвращает `content_filter`, а на L2+
успешно вызывает `submit_plan`. Реальный API-клиент подключается через `SotaClient`.
"""

from __future__ import annotations

from typing import Any, Protocol

from .contract import SotaResponse, ToolCall
from .planner import deterministic_plan


class SotaClient(Protocol):
    """Протокол клиента SOTA: принимает `TaskSpec` + обезличенный `GraphView`."""
    provider: str

    def call(
        self,
        spec: Any,
        view: dict,
        context: list[dict] | None = None,
    ) -> SotaResponse: ...


class FakeSota:
    """Детерминированная заглушка SOTA: отказывает на `refuse_tiers`, планирует на остальных."""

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
