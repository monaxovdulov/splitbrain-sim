"""Асинхронный исполнитель волн (`WaveRunner`) с DAG-зависимостями и квитанциями.

Что делает за одну волну (`run_wave`):
1. Де-токенизирует цели плана через Vault (токен → `commitment` → реальное значение).
2. Кладёт действия в очередь `jobs` с `idempotency_key` (повторный запуск той же волны
   не создаст дублей).
3. Выполняет задачи параллельно в `ThreadPoolExecutor` с учётом `depends_on` (DAG —
   ориентированный ациклический граф зависимостей) и ждёт барьера завершения волны.
4. Сохраняет сырой результат в `BlobStore` (по SHA-256) и подписывает квитанцию (`receipt`)
   с одноразовым `nonce` и ссылкой `prev_hash` на предыдущую квитанцию.
"""

from __future__ import annotations

import concurrent.futures
import secrets

from .blobs import BlobStore
from .canonical import canonical_json, sha256_hex
from .journal import CaseDB
from .receipts import facts_hash_for, normalize_edges, normalize_facts
from .signer import Signer
from .util import utc_now
from .vault import Vault
from .world import SimWorld, execute_action


class WaveRunner:
    """Выполняет волну плана асинхронно и выдаёт подписанную квитанцию на каждый джоб."""

    def __init__(
        self,
        vault: Vault,
        world: SimWorld,
        case_db: CaseDB,
        blobs: BlobStore,
        signer: Signer,
        case_id: str,
        env_fp: str = "sim-world v1",
    ) -> None:
        self.vault = vault
        self.world = world
        self.case_db = case_db
        self.blobs = blobs
        self.signer = signer
        self.case_id = case_id
        self.env_fp = env_fp

    def run_wave(
        self, wave_id: str, plan: dict, plan_hash: str, max_workers: int = 4
    ) -> list[dict]:
        actions = plan.get("next_actions", [])
        if not actions:
            return []
        self.case_db.record_plan(plan_hash, wave_id, plan)

        action_ids: list[str] = []
        for idx, action in enumerate(actions):
            aid = action.get("id")
            if not isinstance(aid, str) or not aid:
                aid = f"A{idx + 1}"
            action_ids.append(aid)

        action_job: dict[str, str] = {}
        job_specs = []
        for idx, action in enumerate(actions):
            if "target" in action:
                raw_targets = [action["target"]]
            else:
                raw_targets = list(action.get("targets", []))
            targets = []
            for token in raw_targets:
                commitment = self.vault.resolve_token(token)
                targets.append({"commitment": commitment, "token": token})
            commitments = [t["commitment"] for t in targets]
            params = dict(action.get("params", {}) or {})
            idem = sha256_hex(
                canonical_json(
                    [self.case_id, wave_id, action["op"], commitments, params]
                )
            )
            job_id = "J_" + idem[:12]
            action_job[action_ids[idx]] = job_id
            job_specs.append(
                {
                    "action": action,
                    "targets": targets,
                    "params": params,
                    "idem": idem,
                    "job_id": job_id,
                    "deps": action.get("depends_on", []),
                }
            )

        for spec in job_specs:
            dep_ids = []
            for dep in spec["deps"]:
                if dep not in action_job:
                    raise KeyError(f"unknown dependency in plan: {dep}")
                dep_ids.append(action_job[dep])
            self.case_db.enqueue_job(
                job_id=spec["job_id"],
                case_id=self.case_id,
                wave_id=wave_id,
                plan_hash=plan_hash,
                action=spec["action"]["op"],
                targets=spec["targets"],
                depends_on=dep_ids,
                idempotency_key=spec["idem"],
                params=spec["params"],
            )

        jobs = {
            job["job_id"]: job for job in self.case_db.list_wave_jobs(wave_id)
        }
        pending = {
            jid: job for jid, job in jobs.items() if job["status"] == "queued"
        }
        running: dict[concurrent.futures.Future, str] = {}
        results: list[dict] = []

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers
        ) as pool:
            while pending or running:
                for jid in list(pending):
                    job = jobs[jid]
                    dep_states = [
                        jobs[dep]["status"] if dep in jobs else "failed"
                        for dep in job["depends_on"]
                    ]
                    if any(state == "failed" for state in dep_states):
                        del pending[jid]
                        jobs[jid]["status"] = "failed"
                        self.case_db.mark_job_failed(jid, "dependency failed")
                        continue
                    if all(state == "done" for state in dep_states):
                        del pending[jid]
                        if self.case_db.mark_job_running(jid):
                            jobs[jid]["status"] = "running"
                            future = pool.submit(self._execute_job, job)
                            running[future] = jid
                        else:
                            jobs[jid]["status"] = "failed"
                if not running:
                    if pending:
                        for jid in list(pending):
                            jobs[jid]["status"] = "failed"
                            self.case_db.mark_job_failed(
                                jid, "unresolvable dependencies"
                            )
                            del pending[jid]
                    break
                done, _ = concurrent.futures.wait(
                    running, return_when=concurrent.futures.FIRST_COMPLETED
                )
                for future in done:
                    jid = running.pop(future)
                    try:
                        receipt = future.result()
                    except Exception as exc:
                        jobs[jid]["status"] = "failed"
                        self.case_db.mark_job_failed(
                            jid, f"{type(exc).__name__}: {exc}"
                        )
                    else:
                        jobs[jid]["status"] = "done"
                        results.append(receipt)
        return results

    def _execute_job(self, job: dict) -> dict:
        started_at = utc_now()
        targets = job["targets"]
        params = job.get("params", {}) or {}
        real_args = [
            self.vault.resolve_commitment(t["commitment"])[1] for t in targets
        ]
        outcome = execute_action(
            job["action"], real_args, self.vault, self.world, params=params
        )
        blob_info = self.blobs.put(outcome.raw)
        artifacts = [
            {
                "sha256": blob_info["sha256"],
                "size": blob_info["size"],
                "media_type": outcome.media_type,
            }
        ]
        facts = normalize_facts(outcome.facts)
        edges = normalize_edges(outcome.edges)
        nonce = secrets.token_hex(16)
        receipt_id = "R_" + secrets.token_hex(5)
        ended_at = utc_now()
        fields = {
            "receipt_id": receipt_id,
            "case_id": self.case_id,
            "wave_id": job["wave_id"],
            "plan_hash": job["plan_hash"],
            "job_id": job["job_id"],
            "attempt": self.case_db.job_attempts(job["job_id"]),
            "action": job["action"],
            "params": params,
            "targets": [
                {"commitment": t["commitment"], "token": t["token"]}
                for t in targets
            ],
            "args_hash": sha256_hex(canonical_json(real_args)),
            "env_fp": self.env_fp,
            "started_at": started_at,
            "ended_at": ended_at,
            "exit_code": 0,
            "artifacts": artifacts,
            "facts_hash": facts_hash_for(facts, edges),
            "nonce": nonce,
        }
        return self.case_db.finalize_job(
            job_id=job["job_id"],
            case_id=self.case_id,
            receipt_fields=fields,
            signer=self.signer,
            facts=facts,
            edges=edges,
            nonce=nonce,
            observed_at=ended_at,
        )
