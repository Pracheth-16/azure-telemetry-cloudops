from __future__ import annotations

from collections import Counter

import pytest

from cloudops.config import ConfigError, Thresholds
from cloudops.detector import IncidentDetector, make_incident_id
from cloudops.models import DeviceStatus, Severity
from cloudops.simulator import TelemetrySimulator

from .conftest import healthy_fleet, reading


def detect(readings, **thresholds):
    return IncidentDetector(Thresholds(**thresholds)).detect(readings)


def test_healthy_fleet_has_no_incidents():
    assert detect(healthy_fleet(devices=20, minutes=10)).incidents == []


def test_empty_input_is_handled():
    result = detect([])
    assert result.incidents == [] and result.devices_seen == 0


def test_device_that_goes_silent_is_offline():
    readings = healthy_fleet(devices=20, minutes=10)
    readings = [r for r in readings if not (r.device_id == "dev-0003" and r.timestamp.minute >= 5)]
    result = detect(readings)
    assert [(i.rule, i.severity, i.device_ids) for i in result.incidents] == [
        ("offline", Severity.HIGH, ["dev-0003"])
    ]
    assert result.incidents[0].evidence["silent_seconds"] == 300


def test_short_gap_below_threshold_is_not_offline():
    readings = healthy_fleet(devices=20, minutes=10)
    readings = [r for r in readings if not (r.device_id == "dev-0003" and r.timestamp.minute == 9)]
    assert detect(readings, offline_after_seconds=180).incidents == []


def test_many_silent_devices_become_one_critical_fleet_incident():
    # 10 devices keep reporting at BLR-HQ; all 10 at HYD-DC stop after 4 minutes.
    readings = healthy_fleet(devices=10, minutes=10, site="BLR-HQ")
    readings += [reading(f"hyd-{d:02d}", m, site="HYD-DC") for m in range(4) for d in range(1, 11)]
    result = detect(readings)
    assert len(result.incidents) == 1  # one page, not ten
    incident = result.incidents[0]
    assert incident.rule == "fleet_offline"
    assert incident.severity is Severity.CRITICAL
    assert incident.site == "HYD-DC"
    assert len(incident.device_ids) == 10
    assert incident.evidence["offline_percent"] == 50.0


def test_single_cpu_spike_is_not_an_incident():
    readings = [reading(minute=m, cpu=30) for m in range(9)] + [reading(minute=9, cpu=97)]
    result = detect(readings)
    assert all(i.rule != "high_cpu" for i in result.incidents)


def test_sustained_cpu_is_high_severity():
    readings = [reading(minute=m, cpu=30) for m in range(6)]
    readings += [reading(minute=m, cpu=95) for m in range(6, 10)]
    (incident,) = detect(readings).incidents
    assert incident.rule == "high_cpu"
    assert incident.severity is Severity.HIGH
    assert incident.evidence["consecutive_readings"] == 4
    assert incident.first_seen.minute == 6
    assert incident.suggested_runbook == "restart_telemetry_agent"


def test_recovered_cpu_is_not_reported():
    readings = [reading(minute=m, cpu=95) for m in range(5)]
    readings += [reading(minute=m, cpu=30) for m in range(5, 10)]
    assert detect(readings).incidents == []


def test_sustained_high_memory():
    readings = [reading(minute=m, memory=92) for m in range(5)]
    (incident,) = detect(readings).incidents
    assert (incident.rule, incident.severity) == ("high_memory", Severity.HIGH)


@pytest.mark.parametrize(
    ("temperature", "rule", "severity"),
    [(85.0, "overheating", Severity.CRITICAL), (74.0, "high_temperature", Severity.MEDIUM)],
)
def test_temperature_severity_levels(temperature, rule, severity):
    readings = [reading(minute=m, temperature=temperature) for m in range(5)]
    (incident,) = detect(readings).incidents
    assert (incident.rule, incident.severity) == (rule, severity)


def test_packet_loss_is_network_degradation():
    readings = [reading(minute=m, packet_loss=12) for m in range(5)]
    (incident,) = detect(readings).incidents
    assert (incident.rule, incident.severity) == ("network_degraded", Severity.MEDIUM)


def test_self_reported_degraded_without_breach_is_low():
    readings = [reading(minute=m) for m in range(4)] + [
        reading(minute=4, status=DeviceStatus.DEGRADED)
    ]
    (incident,) = detect(readings).incidents
    assert (incident.rule, incident.severity) == ("degraded", Severity.LOW)


def test_incidents_are_sorted_most_severe_first():
    readings = [reading("dev-a", m, packet_loss=12) for m in range(5)]
    readings += [reading("dev-b", m, temperature=88) for m in range(5)]
    readings += [reading("dev-c", m, cpu=96) for m in range(5)]
    severities = [i.severity for i in detect(readings).incidents]
    assert severities == [Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM]


def test_incident_ids_are_stable_for_deduplication(start_time):
    assert make_incident_id("x", ["b", "a"], start_time) == make_incident_id(
        "x", ["a", "b"], start_time
    )
    assert make_incident_id("x", ["a"], start_time) != make_incident_id("y", ["a"], start_time)


def test_full_incident_scenario_finds_every_injected_fault(start_time):
    readings = list(
        TelemetrySimulator(scenario="incident", seed=42, start_time=start_time).generate()
    )
    rules = Counter(i.rule for i in detect(readings).incidents)
    assert rules == Counter(
        {"offline": 3, "high_cpu": 4, "high_memory": 2, "overheating": 2, "network_degraded": 3}
    )


def test_site_outage_scenario_is_one_critical_incident(start_time):
    readings = list(TelemetrySimulator(scenario="site-outage", start_time=start_time).generate())
    (incident,) = detect(readings).incidents
    assert incident.rule == "fleet_offline" and len(incident.device_ids) == 25


def test_thresholds_from_env_validates_values(monkeypatch):
    monkeypatch.setenv("CPU_HIGH_PERCENT", "abc")
    with pytest.raises(ConfigError):
        Thresholds.from_env()
    monkeypatch.setenv("CPU_HIGH_PERCENT", "85")
    monkeypatch.setenv("TEMP_WARNING_C", "90")
    with pytest.raises(ConfigError):
        Thresholds.from_env()
    monkeypatch.setenv("TEMP_WARNING_C", "65")
    assert Thresholds.from_env().cpu_high_percent == 85
