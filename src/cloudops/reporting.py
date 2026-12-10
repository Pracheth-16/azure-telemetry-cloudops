"""Structured incident reports (JSON for tools, text for people)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .detector import DetectionResult
from .models import Incident

logger = logging.getLogger(__name__)


def build_report(result: DetectionResult, source: str, rejected_lines: int = 0) -> dict[str, Any]:
    return {
        "report_type": "incident_report",
        "generated_at": datetime.now(UTC).isoformat(),
        "source": source,
        "reference_time": result.reference_time.isoformat() if result.reference_time else None,
        "devices_seen": result.devices_seen,
        "readings_analysed": result.readings_analysed,
        "rejected_lines": rejected_lines,
        "incident_count": len(result.incidents),
        "severity_counts": result.severity_counts(),
        "incidents": [incident.to_dict() for incident in result.incidents],
    }


def write_report(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    logger.info("Incident report written to %s", path)


def load_incidents(path: Path) -> list[Incident]:
    if not path.exists():
        raise FileNotFoundError(f"Incident report not found: {path}. Run 'cloudops detect' first.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [Incident.from_dict(item) for item in data["incidents"]]
    except (json.JSONDecodeError, KeyError, ValueError) as exc:
        raise ValueError(f"{path} is not a valid incident report: {exc}") from exc


def render_table(report: dict[str, Any]) -> str:
    """A compact on-call view: one incident per line, most severe first."""
    counts = report["severity_counts"]
    lines = [
        f"Devices seen: {report['devices_seen']}   Readings: {report['readings_analysed']}   "
        f"Rejected lines: {report['rejected_lines']}",
        "Incidents: "
        + ", ".join(f"{name} {count}" for name, count in counts.items())
        + f"  (total {report['incident_count']})",
        "",
        f"{'ID':<13} {'SEVERITY':<9} {'RULE':<17} TITLE",
        "-" * 78,
    ]
    for item in report["incidents"]:
        lines.append(
            f"{item['incident_id']:<13} {item['severity']:<9} {item['rule']:<17} {item['title']}"
        )
    if not report["incidents"]:
        lines.append("No incidents. All devices healthy.")
    return "\n".join(lines)
