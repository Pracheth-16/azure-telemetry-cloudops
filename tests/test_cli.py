from __future__ import annotations

import json

from cloudops.cli import main


def test_demo_runs_end_to_end_with_mock_provider(tmp_path, capsys):
    assert main(["demo", "--provider", "mock", "--data-dir", str(tmp_path), "--limit", "2"]) == 0
    report = json.loads((tmp_path / "incidents.json").read_text())
    assert report["devices_seen"] == 100
    assert report["incident_count"] == 14
    analysis = json.loads((tmp_path / "analysis.json").read_text())
    assert len(analysis) == 2 and all(a["provider"] == "mock" for a in analysis)
    assert "Critical temperature" in capsys.readouterr().out


def test_detect_can_fail_on_critical_for_automation(tmp_path):
    telemetry = tmp_path / "t.jsonl"
    assert main(["simulate", "--scenario", "site-outage", "--out", str(telemetry)]) == 0
    out = tmp_path / "r.json"
    assert main(["detect", "--input", str(telemetry), "--out", str(out)]) == 0
    assert main(["detect", "--input", str(telemetry), "--out", str(out), "--fail-on-critical"]) == 2


def test_missing_input_gives_error_not_traceback(tmp_path, capsys):
    assert main(["detect", "--input", str(tmp_path / "nope.jsonl")]) == 1
    assert "not found" in capsys.readouterr().err


def test_bad_simulator_settings_exit_cleanly(capsys):
    assert main(["simulate", "--devices", "0"]) == 1
    assert "device_count" in capsys.readouterr().err
