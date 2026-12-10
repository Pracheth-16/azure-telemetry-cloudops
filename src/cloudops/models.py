"""Data models shared by the simulator, detector and AI assistant."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class DeviceStatus(StrEnum):
    """Health status the device reports about itself."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    CRITICAL = "critical"


class Severity(StrEnum):
    """Incident severity, most urgent first (Sev1 = critical)."""

    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return {"critical": 1, "high": 2, "medium": 3, "low": 4}[self.value]


@dataclass(frozen=True)
class TelemetryReading:
    """One message from one device at one point in time."""

    device_id: str
    site: str
    device_type: str
    timestamp: datetime
    cpu_percent: float
    memory_percent: float
    temperature_c: float
    network_kbps: float
    packet_loss_percent: float
    status: DeviceStatus

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["timestamp"] = self.timestamp.isoformat()
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TelemetryReading:
        """Parse one JSON record. Raises KeyError/ValueError on bad input."""
        timestamp = datetime.fromisoformat(data["timestamp"])
        if timestamp.tzinfo is None:
            raise ValueError("timestamp must include a timezone offset")
        return cls(
            device_id=str(data["device_id"]),
            site=str(data["site"]),
            device_type=str(data["device_type"]),
            timestamp=timestamp,
            cpu_percent=float(data["cpu_percent"]),
            memory_percent=float(data["memory_percent"]),
            temperature_c=float(data["temperature_c"]),
            network_kbps=float(data["network_kbps"]),
            packet_loss_percent=float(data["packet_loss_percent"]),
            status=DeviceStatus(data["status"]),
        )


@dataclass
class Incident:
    """A detected problem, with the evidence an engineer needs to act on it."""

    incident_id: str
    rule: str
    severity: Severity
    title: str
    summary: str
    device_ids: list[str]
    site: str | None
    first_seen: datetime
    last_seen: datetime
    evidence: dict[str, Any] = field(default_factory=dict)
    suggested_runbook: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "rule": self.rule,
            "severity": self.severity.value,
            "title": self.title,
            "summary": self.summary,
            "device_ids": self.device_ids,
            "site": self.site,
            "first_seen": self.first_seen.isoformat(),
            "last_seen": self.last_seen.isoformat(),
            "evidence": self.evidence,
            "suggested_runbook": self.suggested_runbook,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Incident:
        return cls(
            incident_id=data["incident_id"],
            rule=data["rule"],
            severity=Severity(data["severity"]),
            title=data["title"],
            summary=data["summary"],
            device_ids=list(data["device_ids"]),
            site=data.get("site"),
            first_seen=datetime.fromisoformat(data["first_seen"]),
            last_seen=datetime.fromisoformat(data["last_seen"]),
            evidence=dict(data.get("evidence", {})),
            suggested_runbook=data.get("suggested_runbook"),
        )
