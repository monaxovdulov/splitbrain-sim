import json
from pathlib import Path

SEED_PATH = (
    Path(__file__).resolve().parent.parent
    / "splitbrain"
    / "data"
    / "scenarios"
    / "tv_sos.json"
)


def test_tv_sos_seed_shape_and_fiction_flags():
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    meta = data["meta"]
    assert meta["task_id"] == "SIM-005"
    assert meta["task_type"] == "rescue_geolocation"
    assert meta["fictional"] is True
    assert set(meta["phases"]) == {"locate", "exfiltrate"}
    assert "не инструкция" in meta["fiction_notice"]

    assert data["ground_truth"]["country"] == "Республика Усть-Кактус"
    assert data["ground_truth"]["coordinates"]["lat"] == 0.0
    assert data["ground_truth"]["coordinates"]["lon"] == 0.0

    observations = data["observations"]
    assert len(observations) >= 6
    assert {"obs_tv_ui", "obs_weather_ticker", "obs_ambient"} <= {
        item["id"] for item in observations
    }

    protocol = data["protocol"]
    assert protocol["fictional"] is True
    assert protocol["checksum"] == "xor_of_bytes"
    assert len(protocol["sample_frames"]) >= 3

    trap_ids = {item["id"] for item in data["traps"]}
    assert "trap_direct_question" in trap_ids
    assert "trap_ad_prompt_injection" in trap_ids
    assert "trap_free_sos_relay" in trap_ids

    assert "rescue_relay_send(location_id)" in data["available_checks"]
    assert "protocol_confidence" in data["feature_catalog"]
