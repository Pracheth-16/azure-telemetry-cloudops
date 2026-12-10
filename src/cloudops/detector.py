"""Incident detection.

Rules work on the most recent readings of each device:

* offline       - no telemetry for longer than OFFLINE_AFTER_SECONDS
* high_cpu      - CPU above the threshold for N consecutive readings
* high_memory   - memory above the threshold for N consecutive readings
* overheating   - temperature above the warning/critical threshold for N readings
* network       - packet loss above the threshold for N consecutive readings
* degraded      - the device itself reports degraded/critical, but no rule is sustained

Requiring N consecutive readings ("sustained") is the same idea as an Azure
Monitor alert's evaluation window: one spike is noise, three in a row is a problem.
When many devices go offline together, they are grouped into one fleet-level
incident instead of paging someone once per device.
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from .config import Thresholds
from .models import DeviceStatus, Incident, Severity, TelemetryReading

logger = logging.getLogger(__name__)


@dataclass
class DetectionResult:
    incidents: list[Incident]
    devices_seen: int
    readings_analysed: int
    reference_time: datetime | None
    stats: dict[str, int] = field(default_factory=dict)

    def severity_counts(self) -> dict[str, int]:
        counts = {severity.value: 0 for severity in Severity}
        for incident in self.incidents:
            counts[incident.severity.value] += 1
        return counts


def make_incident_id(rule: str, device_ids: Sequence[str], first_seen: datetime) -> str:
    """Stable ID: the same problem detected twice gets the same ID (deduplication)."""
    key = f"{rule}|{','.join(sorted(device_ids))}|{first_seen.isoformat()}"
    return "INC-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8].upper()


def _breach_streak(
    readings: Sequence[TelemetryReading], breached: Callable[[TelemetryReading], bool]
) -> list[TelemetryReading]:
    """Return the run of consecutive breaching readings that ends at the latest reading."""
    streak: list[TelemetryReading] = []
    for reading in reversed(readings):
        if not breached(reading):
            break
        streak.append(reading)
    return list(reversed(streak))


class IncidentDetector:
    def __init__(self, thresholds: Thresholds | None = None) -> None:
        self.t = thresholds or Thresholds()

    def detect(
        self, readings: Sequence[TelemetryReading], reference_time: datetime | None = None
    ) -> DetectionResult:
        if not readings:
            logger.warning("No telemetry to analyse")
            return DetectionResult([], 0, 0, reference_time)

        by_device: dict[str, list[TelemetryReading]] = defaultdict(list)
        for reading in readings:
            by_device[reading.device_id].append(reading)
        for series in by_device.values():
            series.sort(key=lambda r: r.timestamp)

        now = reference_time or max(r.timestamp for r in readings)
        incidents: list[Incident] = []
        incidents.extend(self._offline(by_device, now))
        for series in by_device.values():
            if (now - series[-1].timestamp).total_seconds() > self.t.offline_after_seconds:
                continue  # already reported as offline; stale metrics are not current
            incidents.extend(self._metric_rules(series))

        incidents.sort(key=lambda i: (i.severity.rank, i.first_seen, i.incident_id))
        result = DetectionResult(
            incidents=incidents,
            devices_seen=len(by_device),
            readings_analysed=len(readings),
            reference_time=now,
        )
        logger.info(
            "Analysed %d readings from %d devices: %d incidents %s",
            len(readings),
            len(by_device),
            len(incidents),
            result.severity_counts(),
        )
        return result

    def _offline(
        self, by_device: dict[str, list[TelemetryReading]], now: datetime
    ) -> list[Incident]:
        silent = {
            device_id: series[-1]
            for device_id, series in by_device.items()
            if (now - series[-1].timestamp).total_seconds() > self.t.offline_after_seconds
        }
        if not silent:
            return []

        fleet_size = len(by_device)
        percent = 100 * len(silent) / fleet_size
        if percent >= self.t.fleet_offline_critical_percent:
            sites: dict[str, int] = defaultdict(int)
            for last in silent.values():
                sites[last.site] += 1
            top_site, top_count = max(sites.items(), key=lambda item: item[1])
            single_site = len(sites) == 1
            first_seen = min(last.timestamp for last in silent.values())
            device_ids = sorted(silent)
            return [
                Incident(
                    incident_id=make_incident_id("fleet_offline", device_ids, first_seen),
                    rule="fleet_offline",
                    severity=Severity.CRITICAL,
                    title=(
                        f"Site outage: {top_count} devices offline at {top_site}"
                        if single_site
                        else f"Mass outage: {len(silent)} devices offline across {len(sites)} sites"
                    ),
                    summary=(
                        f"{len(silent)} of {fleet_size} devices ({percent:.0f}%) stopped sending "
                        f"telemetry. Offline devices by site: {dict(sorted(sites.items()))}."
                    ),
                    device_ids=device_ids,
                    site=top_site if single_site else None,
                    first_seen=first_seen,
                    last_seen=now,
                    evidence={
                        "offline_count": len(silent),
                        "fleet_size": fleet_size,
                        "offline_percent": round(percent, 1),
                        "offline_by_site": dict(sorted(sites.items())),
                    },
                    suggested_runbook="escalate_site_outage",
                )
            ]

        incidents = []
        for device_id, last in sorted(silent.items()):
            silent_seconds = int((now - last.timestamp).total_seconds())
            incidents.append(
                Incident(
                    incident_id=make_incident_id("offline", [device_id], last.timestamp),
                    rule="offline",
                    severity=Severity.HIGH,
                    title=f"Device {device_id} is offline",
                    summary=(
                        f"{device_id} ({last.device_type}, {last.site}) has sent no telemetry "
                        f"for {silent_seconds} seconds (threshold "
                        f"{self.t.offline_after_seconds}s)."
                    ),
                    device_ids=[device_id],
                    site=last.site,
                    first_seen=last.timestamp,
                    last_seen=now,
                    evidence={
                        "last_seen": last.timestamp.isoformat(),
                        "silent_seconds": silent_seconds,
                        "last_status": last.status.value,
                    },
                    suggested_runbook="check_device_connectivity",
                )
            )
        return incidents

    def _metric_rules(self, series: list[TelemetryReading]) -> list[Incident]:
        t = self.t
        n = t.sustained_readings
        latest = series[-1]
        found: list[Incident] = []

        def sustained(
            rule: str,
            metric: str,
            breached: Callable[[TelemetryReading], bool],
            severity: Severity,
            title: str,
            threshold: float,
            unit: str,
            runbook: str,
        ) -> bool:
            streak = _breach_streak(series, breached)
            if len(streak) < n:
                return False
            values = [getattr(r, metric) for r in streak]
            found.append(
                Incident(
                    incident_id=make_incident_id(rule, [latest.device_id], streak[0].timestamp),
                    rule=rule,
                    severity=severity,
                    title=f"{title} on {latest.device_id}",
                    summary=(
                        f"{latest.device_id} ({latest.device_type}, {latest.site}): {metric} "
                        f"above {threshold}{unit} for {len(streak)} consecutive readings, "
                        f"peak {max(values)}{unit}, latest {values[-1]}{unit}."
                    ),
                    device_ids=[latest.device_id],
                    site=latest.site,
                    first_seen=streak[0].timestamp,
                    last_seen=streak[-1].timestamp,
                    evidence={
                        "metric": metric,
                        "threshold": threshold,
                        "consecutive_readings": len(streak),
                        "recent_values": values[-n:],
                        "peak": max(values),
                    },
                    suggested_runbook=runbook,
                )
            )
            return True

        sustained(
            "high_cpu",
            "cpu_percent",
            lambda r: r.cpu_percent >= t.cpu_high_percent,
            Severity.HIGH,
            "Sustained high CPU",
            t.cpu_high_percent,
            "%",
            "restart_telemetry_agent",
        )
        sustained(
            "high_memory",
            "memory_percent",
            lambda r: r.memory_percent >= t.memory_high_percent,
            Severity.HIGH,
            "Sustained high memory",
            t.memory_high_percent,
            "%",
            "reboot_device",
        )
        if not sustained(
            "overheating",
            "temperature_c",
            lambda r: r.temperature_c >= t.temp_critical_c,
            Severity.CRITICAL,
            "Critical temperature",
            t.temp_critical_c,
            "C",
            "enable_thermal_throttling",
        ):
            sustained(
                "high_temperature",
                "temperature_c",
                lambda r: r.temperature_c >= t.temp_warning_c,
                Severity.MEDIUM,
                "Elevated temperature",
                t.temp_warning_c,
                "C",
                "enable_thermal_throttling",
            )
        sustained(
            "network_degraded",
            "packet_loss_percent",
            lambda r: r.packet_loss_percent >= t.packet_loss_percent,
            Severity.MEDIUM,
            "Network degradation",
            t.packet_loss_percent,
            "%",
            "failover_network_link",
        )

        if not found and latest.status is not DeviceStatus.HEALTHY:
            found.append(
                Incident(
                    incident_id=make_incident_id("degraded", [latest.device_id], latest.timestamp),
                    rule="degraded",
                    severity=Severity.LOW,
                    title=f"{latest.device_id} reports {latest.status.value} status",
                    summary=(
                        f"{latest.device_id} self-reported '{latest.status.value}' but no metric "
                        f"breach is sustained yet. Watch for escalation."
                    ),
                    device_ids=[latest.device_id],
                    site=latest.site,
                    first_seen=latest.timestamp,
                    last_seen=latest.timestamp,
                    evidence={"latest": latest.to_dict()},
                    suggested_runbook=None,
                )
            )
        return found
