from __future__ import annotations

import json

import pytest

from cloudops.actions import RECOVERY_ACTIONS, ActionNotAllowedError, run_action
from cloudops.models import Incident, Severity

from .conftest import START


def make_incident(rule: str = "high_cpu") -> Incident:
    return Incident(
        incident_id="INC-TEST0001",
        rule=rule,
        severity=Severity.HIGH,
        title="Sustained high CPU on dev-0001",
        summary="test",
        device_ids=["dev-0001"],
        site="BLR-HQ",
        first_seen=START,
        last_seen=START,
    )


def approve(*_):
    return True


def reject(*_):
    return False


def test_unknown_action_is_refused_before_asking_anyone(tmp_path):
    asked = []
    with pytest.raises(ActionNotAllowedError):
        run_action(
            make_incident(),
            "delete_resource_group",
            lambda *a: asked.append(a) or True,
            tmp_path / "audit.jsonl",
        )
    assert asked == []
    assert not (tmp_path / "audit.jsonl").exists()


def test_action_must_match_the_incident_type(tmp_path):
    with pytest.raises(ActionNotAllowedError):
        run_action(
            make_incident("high_cpu"), "failover_network_link", approve, tmp_path / "audit.jsonl"
        )


def test_rejected_action_is_recorded_and_not_run(tmp_path):
    record = run_action(
        make_incident(),
        "restart_telemetry_agent",
        reject,
        tmp_path / "a.jsonl",
        execute=True,
        operator="tester",
    )
    assert record["approved"] is False
    assert record["outcome"] == "rejected by operator"


def test_approved_action_defaults_to_dry_run(tmp_path):
    record = run_action(make_incident(), "restart_telemetry_agent", approve, tmp_path / "a.jsonl")
    assert record["mode"] == "dry-run"
    assert "no change" in str(record["outcome"])


def test_execute_mode_and_audit_log_append(tmp_path):
    audit = tmp_path / "a.jsonl"
    run_action(make_incident(), "restart_telemetry_agent", approve, audit, operator="tester")
    run_action(
        make_incident(), "restart_telemetry_agent", approve, audit, execute=True, operator="tester"
    )
    lines = [json.loads(line) for line in audit.read_text().splitlines()]
    assert [line["mode"] for line in lines] == ["dry-run", "execute"]
    assert all(line["operator"] == "tester" for line in lines)


def test_every_detector_runbook_is_allow_listed_for_its_rule():
    runbooks = {
        "offline": "check_device_connectivity",
        "fleet_offline": "escalate_site_outage",
        "high_cpu": "restart_telemetry_agent",
        "high_memory": "reboot_device",
        "overheating": "enable_thermal_throttling",
        "high_temperature": "enable_thermal_throttling",
        "network_degraded": "failover_network_link",
    }
    for rule, action_id in runbooks.items():
        assert rule in RECOVERY_ACTIONS[action_id].applies_to
