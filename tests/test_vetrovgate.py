import json

from splitbrain.__main__ import main
from splitbrain.orchestrator import Orchestrator
from splitbrain.sota import FakeSota
from splitbrain.verify import verify_case


class RecordingSota(FakeSota):
    def __init__(self, refuse_tiers=(1,)):
        super().__init__(refuse_tiers=refuse_tiers)
        self.views: list[dict] = []

    def call(self, spec, view, context=None):
        self.views.append(view)
        return super().call(spec, view, context)


def test_vetrovgate_seed_runs_and_finds_email(tmp_path):
    case_dir = tmp_path / "case"
    sota = RecordingSota(refuse_tiers=(1,))
    orch = Orchestrator(case_dir, sota=sota, scenario="vetrovgate")
    try:
        result = orch.run("SIM-004")
        assert result["task_type"] == "entity_resolution"
        assert result["scenario"] == "vetrovgate"
        assert result["started_tier"] == 1
        assert result["tier"] == 2
        assert result["receipts"] >= 4
        assert result["hypotheses"]

        emails = {
            finding["to"]
            for finding in result["local_findings"]
            if finding["relation"] == "registrant_email"
        }
        assert "k.vetrov@vetrov-crypto.limon" in emails
        assert "anon@vetrovgate.limon" in emails

        secrets = (
            "Клим Ветров",
            "Марк Ветров",
            "vetrov_leaks",
            "klim_cats",
            "vetrovgate.limon",
            "vetrov-crypto.limon",
            "k.vetrov@vetrov-crypto.limon",
            "anon@vetrovgate.limon",
            "клон",
            "пекарн",
            "ветровгейт",
        )
        for view in sota.views:
            dumped = json.dumps(view, ensure_ascii=False)
            for secret in secrets:
                assert secret not in dumped, secret
    finally:
        orch.close()

    verification = verify_case(case_dir)
    assert verification["ok"] is True
    assert verification["errors"] == []


def test_cli_sim004_uses_scenario_seed(tmp_path, capsys):
    case_dir = tmp_path / "vetrovgate_case"
    assert main(["demo", "--dir", str(case_dir), "--task", "SIM-004"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verification"]["ok"] is True
    assert out["result"]["scenario"] == "vetrovgate"
    assert any(
        finding["to"] == "k.vetrov@vetrov-crypto.limon"
        for finding in out["result"]["local_findings"]
    )
