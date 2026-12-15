import json

from splitbrain.contract import SotaResponse, ToolCall
from splitbrain.graph import build_feature_response
from splitbrain.intake import DEFAULT_LEGEND, parse_legend
from splitbrain.orchestrator import Orchestrator, Taxonomy
from splitbrain.planner import deterministic_plan
from splitbrain.sota import FakeSota
from splitbrain.verify import verify_case
from splitbrain.world import ACTION_OPS


def test_parse_legend_extracts_neutral_structure_only():
    parsed = parse_legend(DEFAULT_LEGEND)
    assert parsed.person_name == "Луминица Брынза"
    assert parsed.handle == "xx2232sj"
    assert parsed.age_bucket == "30-34"
    assert parsed.geo_hint == "MD"
    assert parsed.tz_hint == "UTC+2"
    assert parsed.occupation_class == "design"
    assert parsed.surname_variants == ["Брынза", "Брынзару", "Брынзика"]
    assert parsed.mother_name == "Аурелия Брынза"
    assert parsed.family_claim is True
    assert "Бельцы" not in parsed.person_name
    assert parsed.raw_text_hash and len(parsed.raw_text_hash) == 64


class RecordingSota(FakeSota):
    def __init__(self, refuse_tiers=(1,)):
        super().__init__(refuse_tiers=refuse_tiers)
        self.views: list[dict] = []

    def call(self, spec, view, context=None):
        self.views.append(view)
        return super().call(spec, view, context)


def test_run_from_text_full_cycle_keeps_raw_legend_local(tmp_path):
    case_dir = tmp_path / "case"
    sota = RecordingSota(refuse_tiers=(1,))
    orch = Orchestrator(case_dir, sota=sota, seed_world=False)
    try:
        result = orch.run_from_text(DEFAULT_LEGEND)
        assert result["task_type"] == "entity_resolution"
        assert result["started_tier"] == 1
        assert result["tier"] == 2
        assert result["refusals"] and result["refusals"][0]["tier"] == 1
        assert result["receipts"] >= 4
        assert result["intake"]["parsed_handle"] is True
        assert result["intake"]["parsed_person"] is True

        emails = {
            finding["to"]
            for finding in result["local_findings"]
            if finding["relation"] == "registrant_email"
        }
        assert "luminitza.brynza@mamaliga.md" in emails

        secrets = (
            "Луминица",
            "Брынза",
            "Аурелия",
            "xx2232sj",
            "Бельцы",
            "Кишинёв",
            "04.04.1994",
            "мамалыг",
            "кошелёк",
            "моя доченька",
            "zina_mamaliga",
            "luminitza-brynza.md",
        )
        for view in sota.views:
            dumped = json.dumps(view, ensure_ascii=False)
            for secret in secrets:
                assert secret not in dumped, secret
        assert sota.views and all(
            call["tier"] >= 1 for call in sota.calls
        )
        # В событии intake не должно быть сырого текста.
        events = orch.case_db.events()
        assert any(event["kind"] == "intake" for event in events)
        assert all(
            "кошелёк" not in json.dumps(event, ensure_ascii=False)
            and "Луминица" not in json.dumps(event, ensure_ascii=False)
            for event in events
        )
    finally:
        orch.close()
    assert verify_case(case_dir)["ok"] is True


def test_unmapped_text_never_reaches_sota(tmp_path):
    sota = FakeSota()
    orch = Orchestrator(tmp_path / "case", sota=sota, seed_world=False)
    try:
        result = orch.run_from_text("Просто анекдот про погоду и рыбалку на Днестре.")
        assert result["error"] == "unmapped_task"
        assert sota.calls == []
        assert orch.case_db.unmapped_tasks()
    finally:
        orch.close()


def test_social_edges_features_and_mutual_follow(tmp_path):
    case_dir = tmp_path / "case"
    orch = Orchestrator(case_dir)
    try:
        spec = orch.taxonomy.ingest("SIM-001", orch.case_db)
        view = orch._build_view(spec, 1)
        handle = next(n for n in view["nodes"] if n["type"] == "handle")
        plan = {
            "hypotheses": ["social"],
            "next_actions": [
                {
                    "id": "s1",
                    "op": "social_edges",
                    "target": handle["id"],
                    "params": {"edge_types": ["following", "followers"]},
                    "reason": "r",
                }
            ],
        }
        orch.runner.run_wave(
            "W_SOCIAL", plan, "social-plan-hash"
        )
        # plan_hash в отчёте не важен для этого юнита, но verify ниже проверяет
        # только целостность; пересобираем view и проверяем взаимность.
        view2 = orch._build_view(spec, 1)
        mutual_edges = [
            edge for edge in view2["edges"] if edge["relation"] == "mutual_follow"
        ]
        assert mutual_edges
        handle_ids = [n["id"] for n in view2["nodes"] if n["type"] == "handle"]
        response = build_feature_response(
            orch.vault,
            orch.case_db,
            view2,
            handle_ids,
            ["mutual_follow_count", "co_follow_jaccard", "degree"],
        )
        assert response["features_granted"] is True
        for data in response["nodes"].values():
            assert data["mutual_follow_count"] == 1
            assert data["degree"] >= 2
        assert response["pairs"]
        dumped = json.dumps(response, ensure_ascii=False)
        assert "xx2232sj" not in dumped
        assert "zina_mamaliga" not in dumped
    finally:
        orch.close()


class FeatureSota:
    provider = "fake"

    def __init__(self):
        self.context_seen = []

    def call(self, spec, view, context=None):
        if not context:
            handle = next(
                node["id"] for node in view["nodes"] if node["type"] == "handle"
            )
            return SotaResponse(
                tool_calls=[
                    ToolCall(
                        "request_features",
                        {
                            "node_refs": [handle],
                            "features": ["degree", "category_tags"],
                        },
                    )
                ]
            )
        self.context_seen.append(context)
        return SotaResponse(
            tool_calls=[ToolCall("submit_plan", deterministic_plan(view))]
        )


def test_request_features_round_trip_in_orchestrator(tmp_path):
    case_dir = tmp_path / "case"
    sota = FeatureSota()
    orch = Orchestrator(case_dir, sota=sota)
    try:
        result = orch.run("SIM-001")
        assert result["refusals"] == []
        assert sota.context_seen
        response = sota.context_seen[0][0]["response"]
        assert response["features_granted"] is True
        assert response["fields"] == ["degree", "category_tags"]
        dumped = json.dumps(response, ensure_ascii=False)
        assert "Луминица" not in dumped
        assert "xx2232sj" not in dumped
    finally:
        orch.close()
    assert verify_case(case_dir)["ok"] is True


class CapabilitySota:
    provider = "fake"

    def __init__(self):
        self.proposed = False
        self.context_seen = []

    def call(self, spec, view, context=None):
        if not self.proposed:
            self.proposed = True
            return SotaResponse(
                tool_calls=[
                    ToolCall(
                        "propose_capability",
                        {
                            "name": "reverse_infra_lookup",
                            "description": "cluster check via shared infrastructure",
                            "inputs": ["domain_id"],
                            "outputs": ["nameserver_id"],
                        },
                    )
                ]
            )
        if context:
            self.context_seen.append(context)
        return SotaResponse(
            tool_calls=[ToolCall("submit_plan", deterministic_plan(view))]
        )


def test_propose_capability_is_queued_not_executed(tmp_path):
    case_dir = tmp_path / "case"
    sota = CapabilitySota()
    orch = Orchestrator(case_dir, sota=sota)
    try:
        result = orch.run("SIM-001")
        assert result["capability_requests"] == 1
        requests = orch.case_db.capability_requests()
        assert requests and requests[0]["name"] == "reverse_infra_lookup"
        response = sota.context_seen[0][0]["response"]
        assert response["capability_queued"] is True
        assert response["executed"] is False
        # Никаких квитанций за саму capability нет — она только в очереди.
        assert all(
            receipt["action"] != "reverse_infra_lookup"
            for receipt in (
                json.loads(row["payload_json"])
                for row in orch.case_db.receipts()
            )
        )
    finally:
        orch.close()
    assert verify_case(case_dir)["ok"] is True


def test_taxonomy_validates_handlers():
    taxonomy = Taxonomy(
        {
            "task_types": {
                "broken": {
                    "available_checks": ["whois_history(domain_id)", "hack_all(id)"],
                }
            }
        }
    )
    try:
        taxonomy.validate_handlers(ACTION_OPS)
    except ValueError as exc:
        assert "hack_all" in str(exc)
    else:
        raise AssertionError("expected ValueError for unknown handler")
