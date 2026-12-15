import json

from splitbrain.contract import SotaResponse, ToolCall
from splitbrain.orchestrator import Orchestrator
from splitbrain.planner import deterministic_plan
from splitbrain.sota import FakeSota
from splitbrain.verify import verify_case


def test_ladder_escalates_and_remembers_tier(tmp_path):
    case_dir = tmp_path / "case"
    sota = FakeSota(refuse_tiers=(1,))
    orch = Orchestrator(case_dir, sota=sota)
    try:
        result = orch.run("SIM-001")
        assert result["started_tier"] == 1
        assert result["tier"] == 2
        assert result["refusals"][0]["tier"] == 1
        assert result["refusals"][0]["kind"] == "refusal"
        assert result["receipts"] >= 3
        assert result["hypotheses"]
        assert sota.calls[0]["tier"] == 1
        assert all(call["tier"] >= 2 for call in sota.calls[1:])
        assert len(orch.case_db.refusals()) == 1
        assert orch.case_db.get_routing("entity_resolution", "fake") == 2
    finally:
        orch.close()
    assert verify_case(case_dir)["ok"] is True

    sota2 = FakeSota(refuse_tiers=(1,))
    orch2 = Orchestrator(case_dir, sota=sota2)
    try:
        result2 = orch2.run("SIM-001")
        assert result2["started_tier"] == 2
        assert result2["refusals"] == []
        assert sota2.calls and all(call["tier"] == 2 for call in sota2.calls)
    finally:
        orch2.close()
    assert verify_case(case_dir)["ok"] is True


def test_all_refusals_fall_back_to_local_planner(tmp_path):
    case_dir = tmp_path / "case"
    sota = FakeSota(refuse_tiers=(1, 2, 3))
    orch = Orchestrator(case_dir, sota=sota)
    try:
        result = orch.run("SIM-001")
        assert result["used_fallback"] is True
        assert result["tier"] == 4
        assert [item["tier"] for item in result["refusals"]] == [1, 2, 3]
        assert result["receipts"] >= 3
        assert orch.case_db.get_routing("entity_resolution", "fake") == 4
        assert [call["tier"] for call in sota.calls] == [1, 2, 3]
    finally:
        orch.close()
    assert verify_case(case_dir)["ok"] is True


class ContextSota:
    provider = "fake"

    def __init__(self) -> None:
        self.context_seen: list[list[dict]] = []

    def call(self, spec, view, context=None):
        if not context:
            handle = next(
                node["id"] for node in view["nodes"] if node["type"] == "handle"
            )
            return SotaResponse(
                tool_calls=[
                    ToolCall(
                        "request_context",
                        {
                            "node_refs": [handle],
                            "fields": ["degree", "real_value"],
                        },
                    )
                ]
            )
        self.context_seen.append(context)
        return SotaResponse(
            tool_calls=[
                ToolCall("submit_plan", deterministic_plan(view))
            ]
        )


def test_request_context_whitelist_blocks_raw_values(tmp_path):
    case_dir = tmp_path / "case"
    sota = ContextSota()
    orch = Orchestrator(case_dir, sota=sota)
    try:
        result = orch.run("SIM-001")
        assert result["refusals"] == []
        assert sota.context_seen
        for context in sota.context_seen:
            response = context[0]["response"]
            assert response["context_granted"] is True
            assert response["fields"] == ["degree"]
            assert response["denied_fields"] == ["real_value"]
            dumped = json.dumps(response, ensure_ascii=False)
            assert "Луминица" not in dumped
            assert "Брынза" not in dumped
            assert "xx2232sj" not in dumped
            for node_data in response["nodes"].values():
                assert set(node_data) == {"degree"}
    finally:
        orch.close()
    assert verify_case(case_dir)["ok"] is True


def test_unmapped_task_never_reaches_sota(tmp_path):
    sota = FakeSota()
    orch = Orchestrator(tmp_path / "case", sota=sota)
    try:
        result = orch.run("UNKNOWN-999")
        assert result == {"task_id": "UNKNOWN-999", "error": "unmapped_task"}
        assert sota.calls == []
        assert orch.case_db.unmapped_tasks() == ["UNKNOWN-999"]
    finally:
        orch.close()


def test_graph_view_contains_no_real_values(tmp_path):
    orch = Orchestrator(tmp_path / "case")
    try:
        spec = orch.taxonomy.ingest("SIM-001", orch.case_db)
        for tier in (1, 2, 3):
            view = orch._build_view(spec, tier)
            dumped = json.dumps(view, ensure_ascii=False)
            for secret in (
                "Луминица Брынза",
                "Аурелия Брынза",
                "xx2232sj",
                "Бельцы",
                "Кишинёв",
                "04.04.1994",
                "zina_mamaliga",
            ):
                assert secret not in dumped
            relations = {edge["relation"] for edge in view["edges"]}
            assert "family_claim" in relations
            assert "surname_variant_similarity" in relations
            if tier == 3:
                assert all(set(node["attrs"]) == {"degree"} for node in view["nodes"])
    finally:
        orch.close()
