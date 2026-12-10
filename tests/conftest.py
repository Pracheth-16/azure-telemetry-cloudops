from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cloudops.models import DeviceStatus, TelemetryReading

START = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


def reading(
    device_id: str = "dev-0001",
    minute: int = 0,
    *,
    site: str = "BLR-HQ",
    cpu: float = 30.0,
    memory: float = 50.0,
    temperature: float = 45.0,
    packet_loss: float = 0.2,
    status: DeviceStatus = DeviceStatus.HEALTHY,
) -> TelemetryReading:
    """Build one reading with healthy defaults; override only what a test cares about."""
    return TelemetryReading(
        device_id=device_id,
        site=site,
        device_type="control-processor",
        timestamp=START + timedelta(minutes=minute),
        cpu_percent=cpu,
        memory_percent=memory,
        temperature_c=temperature,
        network_kbps=800.0,
        packet_loss_percent=packet_loss,
        status=status,
    )


def healthy_fleet(devices: int, minutes: int, site: str = "BLR-HQ") -> list[TelemetryReading]:
    return [
        reading(f"dev-{d:04d}", m, site=site) for m in range(minutes) for d in range(1, devices + 1)
    ]


@pytest.fixture
def start_time() -> datetime:
    return START
