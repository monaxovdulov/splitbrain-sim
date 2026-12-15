import json

from splitbrain.__main__ import main


def test_cli_demo_and_verify_json_and_human(tmp_path, capsys):
    case_dir = tmp_path / "case"

    assert main(["demo", "--dir", str(case_dir)]) == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["verification"]["ok"] is True
    assert out_json["result"]["tier"] == 2

    assert main(["demo", "--dir", str(case_dir), "--human"]) == 0
    out_human = capsys.readouterr().out
    assert "Split-Brain симуляция" in out_human
    assert "Аудит квитанций (verify): ОК" in out_human

    assert main(["verify", "--dir", str(case_dir), "--human"]) == 0
    out_verify = capsys.readouterr().out
    assert "Проверено квитанций" in out_verify


def test_cli_learn_prints_index_path(capsys):
    assert main(["learn"]) == 0
    out = capsys.readouterr().out
    assert "index.html" in out


def test_cli_demo_from_raw_legend(tmp_path, capsys):
    case_dir = tmp_path / "legend_case"
    assert main(["demo", "--dir", str(case_dir), "--legend"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verification"]["ok"] is True
    assert out["result"]["intake"]["parsed_handle"] is True
    assert any(
        item["to"] == "luminitza.brynza@mamaliga.md"
        for item in out["result"]["local_findings"]
    )

    assert main(["demo", "--dir", str(case_dir), "--legend", "--human"]) == 0
    human = capsys.readouterr().out
    assert "Локальные находки" in human
    assert "luminitza.brynza@mamaliga.md" in human
