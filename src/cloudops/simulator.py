"""IoT telemetry simulator.

Generates realistic telemetry for a fleet of devices spread across sites, with
optional injected faults. A fixed random seed makes every run reproducible,
which is what lets the tests assert exact outcomes.

Time is simulated: each "tick" is one reporting interval (60 seconds by
default), so ten ticks cover ten minutes of fleet activity in well under a
second of real time.
"""

from __future__ import annotations

import json
import logging
import random
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from .models import DeviceStatus, TelemetryReading

logger = logging.getLogger(__name__)

SITES = ("BLR-HQ", "HYD-DC", "PUN-OFFICE", "CHN-LAB")
DEVICE_TYPES = ("control-processor", "touch-panel", "video-codec", "occupancy-sensor")
SCENARIOS = ("normal", "incident", "site-outage")


class FaultType(StrEnum):
    CPU_SPIKE = "cpu_spike"
    MEMORY_LEAK = "memory_leak"
    OVERHEATING = "overheating"
    OFFLINE = "offline"
    NETWORK_DEGRADED = "network_degraded"


# How many devices get each fault in the "incident" scenario.
INCIDENT_FAULT_PLAN: dict[FaultType, int] = {
    FaultType.OFFLINE: 3,
    FaultType.CPU_SPIKE: 4,
    FaultType.MEMORY_LEAK: 2,
    FaultType.OVERHEATING: 2,
    FaultType.NETWORK_DEGRADED: 3,
}


@dataclass(frozen=True)
class DeviceProfile:
    device_id: str
    site: str
    device_type: str
    fault: FaultType | None = None
    fault_start_tick: int = 0


class SimulatorError(ValueError):
    """Raised for invalid simulator settings."""


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class TelemetrySimulator:
    """Produces telemetry readings for a simulated device fleet."""

    def __init__(
        self,
        device_count: int = 100,
        ticks: int = 10,
        interval_seconds: int = 60,
        scenario: str = "incident",
        seed: int = 42,
        start_time: datetime | None = None,
    ) -> None:
        if not 1 <= device_count <= 10_000:
            raise SimulatorError("device_count must be between 1 and 10000")
        if not 1 <= ticks <= 1_000:
            raise SimulatorError("ticks must be between 1 and 1000")
        if not 1 <= interval_seconds <= 3_600:
            raise SimulatorError("interval_seconds must be between 1 and 3600")
        if scenario not in SCENARIOS:
            raise SimulatorError(f"scenario must be one of {', '.join(SCENARIOS)}")
        planned = sum(INCIDENT_FAULT_PLAN.values())
        if scenario == "incident" and device_count < planned:
            raise SimulatorError(f"the incident scenario needs at least {planned} devices")

        self.device_count = device_count
        self.ticks = ticks
        self.interval = timedelta(seconds=interval_seconds)
        self.scenario = scenario
        self._rng = random.Random(seed)
        default_start = datetime.now(UTC).replace(second=0, microsecond=0) - self.interval * ticks
        self.start_time = start_time or default_start
        if self.start_time.tzinfo is None:
            raise SimulatorError("start_time must be timezone-aware")
        self.devices = self._build_fleet()

    def _build_fleet(self) -> list[DeviceProfile]:
        base = [
            DeviceProfile(
                device_id=f"dev-{index:04d}",
                site=SITES[index % len(SITES)],
                device_type=DEVICE_TYPES[(index // len(SITES)) % len(DEVICE_TYPES)],
            )
            for index in range(1, self.device_count + 1)
        ]
        # Faults start a third of the way in, so every faulty device first
        # shows a healthy baseline (as real devices do before they degrade).
        start_tick = max(1, self.ticks // 3)

        if self.scenario == "incident":
            chosen = self._rng.sample(range(len(base)), sum(INCIDENT_FAULT_PLAN.values()))
            faults = [fault for fault, count in INCIDENT_FAULT_PLAN.items() for _ in range(count)]
            for position, fault in zip(chosen, faults, strict=True):
                device = base[position]
                base[position] = DeviceProfile(
                    device.device_id, device.site, device.device_type, fault, start_tick
                )
        elif self.scenario == "site-outage":
            # Every device at one site stops reporting: a site network or power outage.
            down_site = SITES[1]
            base = [
                DeviceProfile(d.device_id, d.site, d.device_type, FaultType.OFFLINE, start_tick)
                if d.site == down_site
                else d
                for d in base
            ]

        faulty = sum(1 for d in base if d.fault)
        logger.info(
            "Fleet built: %d devices, %d with injected faults (scenario=%s)",
            len(base),
            faulty,
            self.scenario,
        )
        return base

    def generate(self) -> Iterator[TelemetryReading]:
        """Yield readings tick by tick, like messages arriving at an ingest endpoint."""
        for tick in range(self.ticks):
            timestamp = self.start_time + self.interval * tick
            for device in self.devices:
                reading = self._reading(device, tick, timestamp)
                if reading is not None:
                    yield reading

    def _reading(
        self, device: DeviceProfile, tick: int, timestamp: datetime
    ) -> TelemetryReading | None:
        rng = self._rng
        active = device.fault is not None and tick >= device.fault_start_tick
        fault = device.fault if active else None

        if fault is FaultType.OFFLINE:
            return None  # an offline device sends nothing at all

        cpu = _clamp(rng.gauss(35, 10), 5, 75)
        memory = _clamp(rng.gauss(55, 8), 20, 80)
        temperature = _clamp(rng.gauss(45, 4), 30, 65)
        network = _clamp(rng.gauss(800, 200), 50, 2_000)
        packet_loss = _clamp(abs(rng.gauss(0.3, 0.2)), 0, 2)

        if fault is FaultType.CPU_SPIKE:
            cpu = rng.uniform(92, 99.5)
        elif fault is FaultType.MEMORY_LEAK:
            ticks_leaking = tick - device.fault_start_tick
            memory = _clamp(88 + 2.5 * ticks_leaking + rng.uniform(0, 1), 0, 99.5)
        elif fault is FaultType.OVERHEATING:
            temperature = rng.uniform(82, 91)
        elif fault is FaultType.NETWORK_DEGRADED:
            packet_loss = rng.uniform(8, 20)
            network = rng.uniform(40, 150)

        return TelemetryReading(
            device_id=device.device_id,
            site=device.site,
            device_type=device.device_type,
            timestamp=timestamp,
            cpu_percent=round(cpu, 1),
            memory_percent=round(memory, 1),
            temperature_c=round(temperature, 1),
            network_kbps=round(network, 1),
            packet_loss_percent=round(packet_loss, 2),
            status=_self_reported_status(cpu, memory, temperature, packet_loss),
        )


def _self_reported_status(
    cpu: float, memory: float, temperature: float, packet_loss: float
) -> DeviceStatus:
    """What the device's own firmware would report. Detection never trusts this alone."""
    if temperature >= 80 or memory >= 95:
        return DeviceStatus.CRITICAL
    if cpu >= 85 or memory >= 85 or temperature >= 70 or packet_loss >= 5:
        return DeviceStatus.DEGRADED
    return DeviceStatus.HEALTHY


def write_jsonl(readings: Iterable[TelemetryReading], path: Path) -> int:
    """Write one JSON object per line. Returns the number of readings written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    try:
        with path.open("w", encoding="utf-8") as handle:
            for reading in readings:
                handle.write(json.dumps(reading.to_dict()) + "\n")
                count += 1
    except OSError:
        logger.exception("Could not write telemetry to %s", path)
        raise
    logger.info("Wrote %d readings to %s", count, path)
    return count


def read_jsonl(path: Path) -> tuple[list[TelemetryReading], int]:
    """Read telemetry, skipping malformed lines instead of failing the whole file.

    Returns (readings, number_of_rejected_lines). Real ingest pipelines must
    survive one bad message; they log it and keep going.
    """
    if not path.exists():
        raise FileNotFoundError(f"Telemetry file not found: {path}")
    readings: list[TelemetryReading] = []
    rejected = 0
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                readings.append(TelemetryReading.from_dict(json.loads(line)))
            except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
                rejected += 1
                logger.warning("Skipping malformed line %d in %s: %s", line_number, path, exc)
    logger.info("Read %d readings from %s (%d rejected)", len(readings), path, rejected)
    return readings, rejected
