"""Главный оркестратор цикла Split-Brain (`Orchestrator`).

Связывает два контура воедино:
1. Принимает `task_id` через локальную таксономию (`Taxonomy`) → `TaskSpec`
   (сырое текстовое условие никогда не попадает в SOTA).
2. Подбирает уровень абстракции `tier` из памяти `routing` (L1 → L2 → L3 → L4).
3. Собирает обезличенный `GraphView`, вызывает SOTA и прогоняет ответ через `validate_response`.
4. При отказе логирует событие и автоматически поднимает `tier + 1` с чистым шаблоном.
5. Валидный план передаёт в `WaveRunner` для параллельного выполнения с квитанциями.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .blobs import BlobStore
from .canonical import canonical_json, sha256_hex
from .contract import Verdict, validate_response
from .graph import build_context_response, build_view
from .journal import CaseDB
from .planner import deterministic_plan
from .runner import WaveRunner
from .signer import Signer
from .sota import FakeSota, SotaClient
from .vault import Vault
from .world import SimWorld, seed_case

DATA_DIR = Path(__file__).parent / "data"
MAX_CONTEXT_ROUNDS = 2


@dataclass
class TaskSpec:
    task_id: str
    task_type: str
    provider: str
    available_checks: list[str]
    max_waves: int = 3


class Taxonomy:
    def __init__(self, data: dict) -> None:
        self.data = data

    @classmethod
    def load_default(cls) -> "Taxonomy":
        raw = json.loads((DATA_DIR / "taxonomy.json").read_text(encoding="utf-8"))
        return cls(raw)

    def ingest(self, task_id: str, case_db: CaseDB) -> TaskSpec | None:
        item = self.data.get(task_id)
        if item is None:
            case_db.record_unmapped(task_id)
            return None
        return TaskSpec(
            task_id=task_id,
            task_type=item["task_type"],
            provider=item.get("provider", "fake"),
            available_checks=list(item["available_checks"]),
            max_waves=int(item.get("max_waves", 3)),
        )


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
    ) -> None:
        self.case_dir = Path(case_dir)
        self.case_dir.mkdir(parents=True, exist_ok=True)
        self.case_id = case_id
        self.env_fp = env_fp
        self.vault = Vault.open(self.case_dir)
        self.case_db = CaseDB.open(self.case_dir)
        self.blobs = BlobStore(self.case_dir)
        self.signer = Signer.open(self.case_dir)
        self.world = world or SimWorld.load_default()
        self.taxonomy = taxonomy or Taxonomy.load_default()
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
            return None, verdict, context_rounds
        return None, Verdict("contract_fail", "context_rounds_exhausted"), context_rounds

    def run(self, task_id: str) -> dict:
        spec = self.taxonomy.ingest(task_id, self.case_db)
        if spec is None:
            return {"task_id": task_id, "error": "unmapped_task"}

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
            "started_tier": started_tier,
            "tier": final_tier,
            "used_fallback": used_fallback,
            "waves": waves,
            "refusals": refusals,
            "hypotheses": hypotheses,
            "receipts": self.case_db.receipt_count(),
            "facts": len(self.case_db.all_facts()),
            "edges": len(self.case_db.all_edges()),
        }
