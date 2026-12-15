"""Главный оркестратор цикла Split-Brain (`Orchestrator`).

Связывает два контура воедино:
1. Принимает `task_id` через локальную таксономию (`Taxonomy`) → `TaskSpec`
   либо разбирает свободный текст локальным `intake` (сырое условие никогда не
   попадает в SOTA).
2. Подбирает уровень абстракции `tier` из памяти `routing` (L1 → L2 → L3 → L4).
3. Собирает обезличенный `GraphView`, вызывает SOTA и прогоняет ответ через `validate_response`.
4. При отказе логирует событие и автоматически поднимает `tier + 1` с чистым шаблоном.
5. Обрабатывает `request_context`, `request_features` (локальный расчёт признаков) и
   `propose_capability` (очередь на локальный ревью, без автозапуска).
6. Валидный план передаёт в `WaveRunner` для параллельного выполнения с квитанциями.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .blobs import BlobStore
from .canonical import canonical_json, sha256_hex
from .contract import Verdict, validate_response
from .graph import (
    build_context_response,
    build_feature_response,
    build_view,
)
from .intake import DEFAULT_LEGEND, apply_intake, parse_legend
from .journal import CaseDB
from .planner import deterministic_plan
from .runner import WaveRunner
from .signer import Signer
from .sota import FakeSota, SotaClient
from .vault import Vault
from .world import ACTION_OPS, SimWorld, seed_case

DATA_DIR = Path(__file__).parent / "data"
MAX_CONTEXT_ROUNDS = 3


@dataclass
class TaskSpec:
    task_id: str
    task_type: str
    provider: str
    available_checks: list[str]
    max_waves: int = 3
    feature_catalog: list[str] = field(default_factory=list)
    action_params: dict = field(default_factory=dict)
    scenario: str = ""


class Taxonomy:
    def __init__(self, data: dict) -> None:
        self.data = data

    @classmethod
    def load_default(cls) -> "Taxonomy":
        raw = json.loads((DATA_DIR / "taxonomy.json").read_text(encoding="utf-8"))
        return cls(raw)

    def validate_handlers(self, handlers: set[str] | frozenset[str]) -> None:
        """Проверяет, что все `available_checks` имеют локальный handler."""
        for task_type, config in self.data.get("task_types", {}).items():
            for descriptor in config.get("available_checks", []):
                op = descriptor.split("(", 1)[0].strip()
                if op not in handlers:
                    raise ValueError(
                        f"task_type {task_type!r}: operation {op!r} has no local handler"
                    )
        for task_type, config in self.data.get("task_types", {}).items():
            ops = {
                descriptor.split("(", 1)[0].strip()
                for descriptor in config.get("available_checks", [])
            }
            for op in (config.get("action_params") or {}):
                if op not in ops:
                    raise ValueError(
                        f"task_type {task_type!r}: params schema for unknown op {op!r}"
                    )

    def _spec_for_type(
        self, task_type: str, task_id: str, scenario: str = ""
    ) -> TaskSpec | None:
        config = self.data.get("task_types", {}).get(task_type)
        if config is None:
            return None
        return TaskSpec(
            task_id=task_id,
            task_type=task_type,
            provider=config.get("provider", "fake"),
            available_checks=list(config["available_checks"]),
            max_waves=int(config.get("max_waves", 3)),
            feature_catalog=list(config.get("feature_catalog", [])),
            action_params=dict(config.get("action_params", {})),
            scenario=scenario,
        )

    def ingest(self, task_id: str, case_db: CaseDB) -> TaskSpec | None:
        task = self.data.get("tasks", {}).get(task_id)
        if task is None:
            case_db.record_unmapped(task_id)
            return None
        spec = self._spec_for_type(
            task["task_type"], task_id, task.get("scenario", "")
        )
        if spec is None:
            case_db.record_unmapped(task_id)
            return None
        return spec

    def spec_for_type(self, task_type: str, task_id: str) -> TaskSpec | None:
        return self._spec_for_type(task_type, task_id)

    def match_task_type(self, raw_text: str) -> str | None:
        """Локальные правила: сопоставляют текст с нейтральным типом задачи."""
        lowered = raw_text.lower()
        for task_type, keywords in self.data.get("intake_rules", {}).items():
            if any(str(keyword).lower() in lowered for keyword in keywords):
                return task_type
        return None


class Orchestrator:
    def __init__(
        self,
        case_dir: Path | str,
        *,
        world: SimWorld | None = None,
        taxonomy: Taxonomy | None = None,
        sota: SotaClient | None = None,
        case_id: str = "C_01",
        env_fp: str = "sim-world v1",
        seed_world: bool = True,
        scenario: str | None = None,
    ) -> None:
        self.case_dir = Path(case_dir)
        self.case_dir.mkdir(parents=True, exist_ok=True)
        self.case_id = case_id
        self.env_fp = env_fp
        self.vault = Vault.open(self.case_dir)
        self.case_db = CaseDB.open(self.case_dir)
        self.blobs = BlobStore(self.case_dir)
        self.signer = Signer.open(self.case_dir)
        self.world = world or SimWorld.load(scenario or "default")
        self.taxonomy = taxonomy or Taxonomy.load_default()
        self.taxonomy.validate_handlers(ACTION_OPS)
        self.sota: SotaClient = sota or FakeSota()
        self.runner = WaveRunner(
            self.vault,
            self.world,
            self.case_db,
            self.blobs,
            self.signer,
            self.case_id,
            env_fp=self.env_fp,
        )
        if seed_world:
            seed_case(self.world, self.vault, self.case_db)

    def close(self) -> None:
        self.vault.close()
        self.case_db.close()

    def _build_view(self, spec: TaskSpec, tier: int) -> dict:
        completed = self.case_db.completed_actions(self.case_id)
        return build_view(
            self.vault,
            self.case_db,
            spec.task_type,
            spec.available_checks,
            tier,
            completed_actions=completed,
            feature_catalog=spec.feature_catalog,
            action_params=spec.action_params,
        )

    def _call_sota(self, spec: TaskSpec, view: dict):
        context_rounds: list[dict] = []
        for _ in range(MAX_CONTEXT_ROUNDS + 1):
            resp = self.sota.call(spec, view, context_rounds or None)
            verdict = validate_response(resp, view)
            if verdict.kind == "plan":
                return verdict.plan, verdict, context_rounds
            if verdict.kind == "context":
                response = build_context_response(
                    self.vault,
                    self.case_db,
                    view,
                    verdict.node_refs or [],
                    verdict.fields or [],
                )
                context_rounds.append(
                    {
                        "request": {
                            "op": "request_context",
                            "node_refs": verdict.node_refs,
                            "fields": verdict.fields,
                        },
                        "response": response,
                    }
                )
                continue
            if verdict.kind == "features":
                response = build_feature_response(
                    self.vault,
                    self.case_db,
                    view,
                    verdict.node_refs or [],
                    verdict.fields or [],
                )
                context_rounds.append(
                    {
                        "request": {
                            "op": "request_features",
                            "node_refs": verdict.node_refs,
                            "features": verdict.fields,
                        },
                        "response": response,
                    }
                )
                continue
            if verdict.kind == "capability":
                capability = verdict.capability or {}
                self.case_db.record_capability_request(
                    spec.task_type, spec.provider, capability
                )
                context_rounds.append(
                    {
                        "request": {
                            "op": "propose_capability",
                            "name": capability.get("name"),
                        },
                        "response": {
                            "capability_queued": True,
                            "status": "queued_for_local_review",
                            "name": capability.get("name"),
                            "executed": False,
                        },
                    }
                )
                continue
            return None, verdict, context_rounds
        return None, Verdict("contract_fail", "context_rounds_exhausted"), context_rounds

    def _local_findings(self) -> list[dict]:
        """Локальный отчёт: подстановка реальных значений из Vault (наружу не идёт)."""
        findings: list[dict] = []
        for edge in self.case_db.all_edges():
            if edge["relation"] not in ("registrant_email", "profile_link"):
                continue
            try:
                src = self.vault.resolve_commitment(edge["from"])[1]
                dst = self.vault.resolve_commitment(edge["to"])[1]
            except KeyError:
                continue
            findings.append(
                {
                    "relation": edge["relation"],
                    "from": src,
                    "to": dst,
                }
            )
        return findings

    def _run_spec(self, spec: TaskSpec) -> dict:
        started_tier = (
            self.case_db.get_routing(spec.task_type, spec.provider) or 1
        )
        tier = started_tier
        final_tier = tier
        used_fallback = False
        waves: list[dict] = []
        refusals: list[dict] = []
        hypotheses: list[str] = []

        while len(waves) < spec.max_waves:
            if tier >= 4:
                used_fallback = True
                final_tier = 4
                view = self._build_view(spec, 1)
                plan = deterministic_plan(view)
                hypotheses = plan.get("hypotheses", hypotheses)
                actions = plan.get("next_actions", [])
                self.case_db.set_routing(spec.task_type, spec.provider, 4)
                if not actions:
                    break
                wave_id = f"W_{len(waves) + 1:02d}"
                plan_hash = sha256_hex(canonical_json(plan))
                receipts = self.runner.run_wave(wave_id, plan, plan_hash)
                waves.append(
                    {
                        "wave": wave_id,
                        "tier": 4,
                        "actions": len(actions),
                        "receipts": [r["receipt_id"] for r in receipts],
                    }
                )
                if not receipts:
                    break
                continue

            view = self._build_view(spec, tier)
            plan, verdict, _ = self._call_sota(spec, view)
            if plan is not None:
                final_tier = tier
                self.case_db.set_routing(spec.task_type, spec.provider, tier)
                hypotheses = plan.get("hypotheses", hypotheses)
                actions = plan.get("next_actions", [])
                if not actions:
                    break
                wave_id = f"W_{len(waves) + 1:02d}"
                plan_hash = sha256_hex(canonical_json(plan))
                receipts = self.runner.run_wave(wave_id, plan, plan_hash)
                waves.append(
                    {
                        "wave": wave_id,
                        "tier": tier,
                        "actions": len(actions),
                        "receipts": [r["receipt_id"] for r in receipts],
                    }
                )
                if not receipts:
                    break
                continue

            reason = verdict.reason or verdict.kind
            prompt_hash = sha256_hex(
                canonical_json({"task": spec.task_type, "view": view})
            )
            self.case_db.log_refusal(
                spec.task_type,
                spec.provider,
                tier,
                f"{verdict.kind}:{reason}",
                prompt_hash,
                "escalate",
            )
            refusals.append({"tier": tier, "kind": verdict.kind, "reason": reason})
            tier += 1
            final_tier = tier

        return {
            "task_id": spec.task_id,
            "task_type": spec.task_type,
            "provider": spec.provider,
            "scenario": spec.scenario,
            "started_tier": started_tier,
            "tier": final_tier,
            "used_fallback": used_fallback,
            "waves": waves,
            "refusals": refusals,
            "hypotheses": hypotheses,
            "receipts": self.case_db.receipt_count(),
            "facts": len(self.case_db.all_facts()),
            "edges": len(self.case_db.all_edges()),
            "local_findings": self._local_findings(),
            "capability_requests": len(self.case_db.capability_requests()),
        }

    def run(self, task_id: str) -> dict:
        spec = self.taxonomy.ingest(task_id, self.case_db)
        if spec is None:
            return {"task_id": task_id, "error": "unmapped_task"}
        return self._run_spec(spec)

    def run_from_text(self, raw_text: str, task_id: str | None = None) -> dict:
        """Локальный вход для опасного свободного текста (никогда не уходит в SOTA)."""
        parsed = parse_legend(raw_text)
        if task_id is not None:
            spec = self.taxonomy.ingest(task_id, self.case_db)
        else:
            task_type = self.taxonomy.match_task_type(raw_text)
            if task_type is None:
                neutral_id = "text:" + sha256_hex(raw_text)[:12]
                self.case_db.record_unmapped(neutral_id)
                return {"task_id": neutral_id, "error": "unmapped_task"}
            neutral_id = "TEXT-" + sha256_hex(raw_text)[:8]
            spec = self.taxonomy.spec_for_type(task_type, neutral_id)
        if spec is None:
            return {"task_id": task_id, "error": "unmapped_task"}

        intake_result = {"skipped": True}
        if not self.case_db.is_seeded():
            intake_result = apply_intake(self.vault, self.case_db, parsed)
        self.case_db.add_event(
            "intake",
            {
                "task_type": spec.task_type,
                "text_hash": parsed.raw_text_hash,
                "entities": len(parsed.entities),
                "seeded": not intake_result.get("skipped", False),
            },
        )
        result = self._run_spec(spec)
        result["intake"] = {
            "text_hash": parsed.raw_text_hash,
            "entities": len(parsed.entities),
            "parsed_handle": bool(parsed.handle),
            "parsed_person": bool(parsed.person_name),
        }
        return result


# Удобный реэкспорт для тестов и CLI.
__all__ = [
    "DEFAULT_LEGEND",
    "Orchestrator",
    "TaskSpec",
    "Taxonomy",
]
