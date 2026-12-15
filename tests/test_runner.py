import json
import sqlite3

from splitbrain.canonical import canonical_json, sha256_hex
from splitbrain.orchestrator import Orchestrator
from splitbrain.verify import verify_case


def test_wave_runner_dag_idempotency_and_receipts(tmp_path):
    case_dir = tmp_path / "case"
    orch = Orchestrator(case_dir)
    try:
        spec = orch.taxonomy.ingest("SIM-001", orch.case_db)
        view = orch._build_view(spec, 1)
        by_type: dict[str, list[str]] = {}
        for node in view["nodes"]:
            by_type.setdefault(node["type"], []).append(node["id"])
        handle_id = by_type["handle"][0]

        plan = {
            "hypotheses": ["dag test"],
            "next_actions": [
                {
                    "id": "a1",
                    "op": "profile_snapshot",
                    "target": handle_id,
                    "reason": "r",
                },
                {
                    "id": "a2",
                    "op": "username_cross_platform",
                    "target": handle_id,
                    "depends_on": ["a1"],
                    "reason": "r",
                },
                {
                    "id": "a3",
                    "op": "post_comments",
                    "target": handle_id,
                    "params": {"window": "recent"},
                    "reason": "r",
                },
            ],
        }
        plan_hash = sha256_hex(canonical_json(plan))
        receipts = orch.runner.run_wave("W_01", plan, plan_hash)
        assert len(receipts) == 3

        jobs = orch.case_db.list_wave_jobs("W_01")
        assert {
            job["action"] for job in jobs
        } == {"profile_snapshot", "username_cross_platform", "post_comments"}
        assert all(job["status"] == "done" for job in jobs)

        profile_receipt = next(r for r in receipts if r["action"] == "profile_snapshot")
        username_receipt = next(
            r for r in receipts if r["action"] == "username_cross_platform"
        )
        comments_receipt = next(r for r in receipts if r["action"] == "post_comments")
        assert username_receipt["started_at"] >= profile_receipt["ended_at"]
        assert comments_receipt["params"] == {"window": "recent"}

        ordered = [
            json.loads(row["payload_json"]) for row in orch.case_db.receipts()
        ]
        assert ordered[0]["prev_hash"] == "0" * 64
        for prev, cur in zip(ordered, ordered[1:]):
            assert cur["prev_hash"] == prev["hash"]

        artifact = profile_receipt["artifacts"][0]
        blob = orch.blobs.get(artifact["sha256"])
        assert b"xx2232sj" in blob
        assert sha256_hex(blob) == artifact["sha256"]
        assert artifact["size"] == len(blob)

        # Планы SOTA архивируются, чтобы verify мог сверить plan_hash.
        archived = orch.case_db.get_plan(plan_hash)
        assert archived is not None
        assert archived["plan"] == plan

        before = orch.case_db.receipt_count()
        again = orch.runner.run_wave("W_01", plan, plan_hash)
        assert again == []
        assert orch.case_db.receipt_count() == before
    finally:
        orch.close()

    verification = verify_case(case_dir)
    assert verification["ok"] is True
    assert verification["errors"] == []
    assert verification["receipts"] == 3


def test_verify_detects_blob_and_receipt_tampering(tmp_path):
    case_dir = tmp_path / "case"
    orch = Orchestrator(case_dir)
    try:
        orch.run("SIM-001")
    finally:
        orch.close()
    assert verify_case(case_dir)["ok"] is True

    blob_files = [p for p in (case_dir / "blobs").rglob("*") if p.is_file()]
    assert blob_files
    target = blob_files[0]
    original = target.read_bytes()
    target.write_bytes(original + b"!")
    result = verify_case(case_dir)
    assert result["ok"] is False
    assert any("blob" in error for error in result["errors"])
    target.write_bytes(original)
    assert verify_case(case_dir)["ok"] is True

    conn = sqlite3.connect(case_dir / "case.sqlite3")
    conn.execute(
        "UPDATE receipts SET payload_json = replace(payload_json,"
        " '\"exit_code\":0', '\"exit_code\":1') WHERE seq=1"
    )
    conn.commit()
    conn.close()
    result = verify_case(case_dir)
    assert result["ok"] is False
    assert any(
        "hash" in error or "signature" in error for error in result["errors"]
    )

    # Порча архивированного плана тоже ловится verify.
    conn = sqlite3.connect(case_dir / "case.sqlite3")
    conn.execute(
        "UPDATE plans SET plan_json = replace(plan_json, '\"next_actions\"',"
        " '\"next_actions_evil\"') WHERE rowid=1"
    )
    conn.commit()
    conn.close()
    result = verify_case(case_dir)
    assert result["ok"] is False
    assert any("plan" in error for error in result["errors"])
