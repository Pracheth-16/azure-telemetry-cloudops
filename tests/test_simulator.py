from __future__ import annotations

from collections import Counter

import pytest

from cloudops.simulator import (
    INCIDENT_FAULT_PLAN,
    FaultType,
    SimulatorError,
    TelemetrySimulator,
    read_jsonl,
    write_jsonl,
)


def test_normal_scenario_produces_one_reading_per_device_per_tick(start_time):
    sim = TelemetrySimulator(device_count=100, ticks=10, scenario="normal", start_time=start_time)
    readings = list(sim.generate())
    assert len(readings) == 1000
    assert len({r.device_id for r in readings}) == 100


def test_normal_readings_stay_in_healthy_ranges(start_time):
    sim = TelemetrySimulator(scenario="normal", start_time=start_time)
    for r in sim.generate():
        assert 5 <= r.cpu_percent <= 75
        assert 20 <= r.memory_percent <= 80
        assert 30 <= r.temperature_c <= 65
        assert 0 <= r.packet_loss_percent <= 2
        assert r.timestamp.tzinfo is not None


def test_same_seed_gives_identical_telemetry(start_time):
    a = [r.to_dict() for r in TelemetrySimulator(seed=7, start_time=start_time).generate()]
    b = [r.to_dict() for r in TelemetrySimulator(seed=7, start_time=start_time).generate()]
    assert a == b


def test_incident_scenario_injects_the_planned_faults(start_time):
    sim = TelemetrySimulator(scenario="incident", start_time=start_time)
    counts = Counter(d.fault for d in sim.devices if d.fault)
    assert counts == Counter(INCIDENT_FAULT_PLAN)


def test_offline_devices_stop_reporting_after_fault_starts(start_time):
    sim = TelemetrySimulator(scenario="incident", start_time=start_time)
    offline = {d.device_id: d.fault_start_tick for d in sim.devices if d.fault is FaultType.OFFLINE}
    per_device = Counter(r.device_id for r in sim.generate())
    for device_id, start_tick in offline.items():
        assert per_device[device_id] == start_tick  # only the healthy ticks before the fault


def test_site_outage_takes_down_one_whole_site(start_time):
    sim = TelemetrySimulator(scenario="site-outage", start_time=start_time)
    down = {d.site for d in sim.devices if d.fault is FaultType.OFFLINE}
    assert len(down) == 1
    assert sum(1 for d in sim.devices if d.fault) == 25


@pytest.mark.parametrize(
    "kwargs",
    [{"device_count": 0}, {"ticks": 0}, {"scenario": "chaos"}, {"device_count": 5}],
)
def test_invalid_settings_are_rejected(kwargs):
    with pytest.raises(SimulatorError):
        TelemetrySimulator(**kwargs)


def test_jsonl_round_trip(tmp_path, start_time):
    path = tmp_path / "telemetry.jsonl"
    readings = list(
        TelemetrySimulator(
            device_count=20, ticks=2, scenario="normal", start_time=start_time
        ).generate()
    )
    assert write_jsonl(readings, path) == 40
    loaded, rejected = read_jsonl(path)
    assert rejected == 0
    assert loaded == readings


def test_malformed_lines_are_skipped_not_fatal(tmp_path, start_time):
    path = tmp_path / "telemetry.jsonl"
    good = list(
        TelemetrySimulator(
            device_count=20, ticks=1, scenario="normal", start_time=start_time
        ).generate()
    )
    write_jsonl(good, path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{not json}\n")
        handle.write('{"device_id": "dev-9999"}\n')  # missing fields
    loaded, rejected = read_jsonl(path)
    assert len(loaded) == 20
    assert rejected == 2


def test_missing_file_raises_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_jsonl(tmp_path / "missing.jsonl")
