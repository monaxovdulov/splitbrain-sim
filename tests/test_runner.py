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
        domain_id = by_type["email_domain"][0]
        handle_a, handle_b = by_type["handle"][0], by_type["handle"][1]

        plan = {
            "hypotheses": ["dag test"],
            "next_actions": [
                {"id": "a1", "op": "whois_history", "target": domain_id, "reason": "r"},
                {
                    "id": "a2",
                    "op": "username_cross_platform",
                    "target": handle_a,
                    "depends_on": ["a1"],
                    "reason": "r",
                },
                {
                    "id": "a3",
                    "op": "activity_heatmap_compare",
                    "targets": [handle_a, handle_b],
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
        } == {"whois_history", "username_cross_platform", "activity_heatmap_compare"}
        assert all(job["status"] == "done" for job in jobs)

        whois_receipt = next(r for r in receipts if r["action"] == "whois_history")
        username_receipt = next(
            r for r in receipts if r["action"] == "username_cross_platform"
        )
        assert username_receipt["started_at"] >= whois_receipt["ended_at"]

        ordered = [
            json.loads(row["payload_json"]) for row in orch.case_db.receipts()
        ]
        assert ordered[0]["prev_hash"] == "0" * 64
        for prev, cur in zip(ordered, ordered[1:]):
            assert cur["prev_hash"] == prev["hash"]

        artifact = whois_receipt["artifacts"][0]
        blob = orch.blobs.get(artifact["sha256"])
        assert b"petrov-factory.by" in blob
        assert sha256_hex(blob) == artifact["sha256"]
        assert artifact["size"] == len(blob)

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
