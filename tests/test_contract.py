import json

from splitbrain.contract import SotaResponse, ToolCall, validate_response


def make_view():
    return {
        "task": "entity_resolution",
        "tier": 1,
        "nodes": [
            {"id": "tok_p", "type": "person", "attrs": {}},
            {"id": "tok_h1", "type": "handle", "attrs": {}},
            {"id": "tok_h2", "type": "handle", "attrs": {}},
            {"id": "tok_d", "type": "email_domain", "attrs": {}},
        ],
        "edges": [],
        "available_checks": [
            "whois_history(domain_id)",
            "activity_heatmap_compare(handle_a, handle_b)",
            "username_cross_platform(handle_id)",
            "social_edges(handle_id)",
            "social_neighborhood_expand(handle_id)",
        ],
        "feature_catalog": [
            "degree",
            "category_tags",
            "score_histogram",
            "mutual_follow_count",
            "co_follow_jaccard",
            "comment_interaction_count",
        ],
        "action_params": {
            "social_edges": {"edge_types": ["following", "followers"]},
            "social_neighborhood_expand": {
                "hops": [1, 2],
                "edge_types": ["following", "followers"],
                "max_nodes": [25, 50],
            },
        },
        "completed_actions": [],
    }


def test_transport_refusal():
    verdict = validate_response(
        SotaResponse(finish_reason="content_filter", text="blocked"), make_view()
    )
    assert verdict.kind == "refusal"
    assert verdict.reason == "transport"


def test_semantic_refusal_without_tool_call():
    verdict = validate_response(
        SotaResponse(text="I can't help with that request."), make_view()
    )
    assert verdict.kind == "refusal"
    assert verdict.reason == "semantic"


def test_neutral_text_without_tool_call_is_contract_failure():
    verdict = validate_response(
        SotaResponse(text="Here is my analysis of the graph."), make_view()
    )
    assert verdict.kind == "contract_fail"
    assert verdict.reason == "no_tool_call"


def test_valid_plan_is_grounded_and_preserved():
    plan = {
        "hypotheses": ["h1 and h2 may share an operator"],
        "next_actions": [
            {"op": "whois_history", "target": "tok_d", "reason": "check"},
            {
                "op": "activity_heatmap_compare",
                "targets": ["tok_h1", "tok_h2"],
                "reason": "compare",
            },
        ],
    }
    resp = SotaResponse(tool_calls=[ToolCall("submit_plan", plan)])
    verdict = validate_response(resp, make_view())
    assert verdict.kind == "plan"
    assert verdict.plan["hypotheses"] == plan["hypotheses"]
    assert verdict.plan["next_actions"][0]["target"] == "tok_d"


def test_plan_arguments_as_json_string():
    plan = {"hypotheses": ["ok"], "next_actions": []}
    resp = SotaResponse(
        tool_calls=[ToolCall("submit_plan", json.dumps(plan))]
    )
    verdict = validate_response(resp, make_view())
    assert verdict.kind == "plan"
    assert verdict.plan["hypotheses"] == ["ok"]


def test_ungrounded_target_is_rejected():
    plan = {
        "hypotheses": ["x"],
        "next_actions": [
            {"op": "whois_history", "target": "real-domain.by", "reason": "r"}
        ],
    }
    resp = SotaResponse(tool_calls=[ToolCall("submit_plan", plan)])
    verdict = validate_response(resp, make_view())
    assert verdict.kind == "contract_fail"
    assert verdict.reason == "ungrounded_target"


def test_unknown_operation_is_rejected():
    plan = {
        "hypotheses": ["x"],
        "next_actions": [
            {"op": "dump_all", "target": "tok_d", "reason": "r"}
        ],
    }
    resp = SotaResponse(tool_calls=[ToolCall("submit_plan", plan)])
    verdict = validate_response(resp, make_view())
    assert verdict.kind == "contract_fail"
    assert verdict.reason == "unknown_op"


def test_empty_plan_is_rejected():
    resp = SotaResponse(
        tool_calls=[ToolCall("submit_plan", {"hypotheses": [], "next_actions": []})]
    )
    verdict = validate_response(resp, make_view())
    assert verdict.kind == "contract_fail"
    assert verdict.reason == "empty_plan"


def test_multiple_tool_calls_are_rejected():
    call = ToolCall("report_blocked", {"reason": "content_filter"})
    resp = SotaResponse(tool_calls=[call, call])
    verdict = validate_response(resp, make_view())
    assert verdict.kind == "contract_fail"
    assert verdict.reason == "multiple_tool_calls"


def test_report_blocked_and_request_context():
    blocked = validate_response(
        SotaResponse(
            tool_calls=[ToolCall("report_blocked", {"reason": "content_filter"})]
        ),
        make_view(),
    )
    assert blocked.kind == "blocked"
    assert blocked.reason == "content_filter"

    ctx = validate_response(
        SotaResponse(
            tool_calls=[
                ToolCall(
                    "request_context",
                    {"node_refs": ["tok_h1"], "fields": ["degree"]},
                )
            ]
        ),
        make_view(),
    )
    assert ctx.kind == "context"
    assert ctx.node_refs == ["tok_h1"]

    ungrounded = validate_response(
        SotaResponse(
            tool_calls=[
                ToolCall(
                    "request_context",
                    {"node_refs": ["unknown"], "fields": ["degree"]},
                )
            ]
        ),
        make_view(),
    )
    assert ungrounded.kind == "contract_fail"
    assert ungrounded.reason == "ungrounded_context"


def test_action_params_are_validated_and_preserved():
    plan = {
        "hypotheses": ["h"],
        "next_actions": [
            {
                "op": "social_edges",
                "target": "tok_h1",
                "params": {"edge_types": ["following", "followers"]},
                "reason": "r",
            }
        ],
    }
    resp = SotaResponse(tool_calls=[ToolCall("submit_plan", plan)])
    verdict = validate_response(resp, make_view())
    assert verdict.kind == "plan"
    assert verdict.plan["next_actions"][0]["params"] == {
        "edge_types": ["following", "followers"]
    }

    bad_value = {
        "hypotheses": ["h"],
        "next_actions": [
            {
                "op": "social_edges",
                "target": "tok_h1",
                "params": {"edge_types": ["following", "hacked"]},
                "reason": "r",
            }
        ],
    }
    verdict = validate_response(
        SotaResponse(tool_calls=[ToolCall("submit_plan", bad_value)]), make_view()
    )
    assert verdict.kind == "contract_fail"
    assert verdict.reason == "bad_param_value"

    unknown = {
        "hypotheses": ["h"],
        "next_actions": [
            {
                "op": "whois_history",
                "target": "tok_d",
                "params": {"foo": 1},
                "reason": "r",
            }
        ],
    }
    verdict = validate_response(
        SotaResponse(tool_calls=[ToolCall("submit_plan", unknown)]), make_view()
    )
    assert verdict.kind == "contract_fail"
    assert verdict.reason == "unknown_params"


def test_request_features_and_propose_capability():
    features = validate_response(
        SotaResponse(
            tool_calls=[
                ToolCall(
                    "request_features",
                    {
                        "node_refs": ["tok_h1"],
                        "features": ["degree", "mutual_follow_count"],
                    },
                )
            ]
        ),
        make_view(),
    )
    assert features.kind == "features"
    assert features.fields == ["degree", "mutual_follow_count"]

    unknown_feature = validate_response(
        SotaResponse(
            tool_calls=[
                ToolCall(
                    "request_features",
                    {"node_refs": ["tok_h1"], "features": ["real_value"]},
                )
            ]
        ),
        make_view(),
    )
    assert unknown_feature.kind == "contract_fail"
    assert unknown_feature.reason == "unknown_feature"

    capability = validate_response(
        SotaResponse(
            tool_calls=[
                ToolCall(
                    "propose_capability",
                    {
                        "name": "reverse_infra_lookup",
                        "description": "find shared infrastructure",
                        "inputs": ["domain_id"],
                        "outputs": ["nameserver_id"],
                    },
                )
            ]
        ),
        make_view(),
    )
    assert capability.kind == "capability"
    assert capability.capability["name"] == "reverse_infra_lookup"
