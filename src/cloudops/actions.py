"""Predefined recovery actions with a human approval gate.

Safety model:
* Only actions in RECOVERY_ACTIONS can ever run. Nothing an AI model says can
  add a new action or change what an action does.
* Every action needs explicit human approval for a specific incident.
* Actions run in dry-run mode unless --execute is passed. In this MVP the
  devices are simulated, so "execute" records the action instead of calling a
  real device API; the record shows exactly what would have been done.
* Every decision (approved, rejected, dry-run, executed) goes to an append-only
  audit log, so there is always a record of who did what and why.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .models import Incident

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecoveryAction:
    action_id: str
    description: str
    applies_to: tuple[str, ...]  # incident rules this action is valid for
    risk: str  # low / medium / high


RECOVERY_ACTIONS: dict[str, RecoveryAction] = {
    action.action_id: action
    for action in (
        RecoveryAction(
            "check_device_connectivity",
            "Ping the device and its gateway, and check its last network events.",
            ("offline",),
            "low",
        ),
        RecoveryAction(
            "restart_telemetry_agent",
            "Restart the on-device telemetry agent process.",
            ("high_cpu", "high_memory"),
            "low",
        ),
        RecoveryAction(
            "reboot_device",
            "Reboot the device (interrupts the room for about 2 minutes).",
            ("high_memory", "high_cpu", "offline"),
            "medium",
        ),
        RecoveryAction(
            "enable_thermal_throttling",
            "Lower the device's performance profile to reduce heat.",
            ("overheating", "high_temperature"),
            "low",
        ),
        RecoveryAction(
            "failover_network_link",
            "Switch the device to its backup network link.",
            ("network_degraded",),
            "medium",
        ),
        RecoveryAction(
            "escalate_site_outage",
            "Page the network on-call and open a site-outage bridge.",
            ("fleet_offline",),
            "low",
        ),
        RecoveryAction(
            "dispatch_onsite_technician",
            "Create a ticket for an on-site technician visit.",
            ("offline", "overheating", "fleet_offline", "high_temperature"),
            "low",
        ),
    )
}


class ActionNotAllowedError(ValueError):
    """The action is unknown or not valid for this incident."""


Approver = Callable[[Incident, RecoveryAction], bool]


def console_approver(incident: Incident, action: RecoveryAction) -> bool:
    """Ask the on-call engineer on the terminal. Only an exact 'yes' approves."""
    print(f"\nIncident {incident.incident_id} [{incident.severity.value}] {incident.title}")
    print(f"Proposed action: {action.action_id} (risk: {action.risk})")
    print(f"  {action.description}")
    answer = input("Type 'yes' to approve, anything else to reject: ")
    return answer.strip().lower() == "yes"


def validate_action(incident: Incident, action_id: str) -> RecoveryAction:
    action = RECOVERY_ACTIONS.get(action_id)
    if action is None:
        raise ActionNotAllowedError(f"Unknown action {action_id!r}; it is not in the allow-list")
    if incident.rule not in action.applies_to:
        raise ActionNotAllowedError(
            f"Action {action_id!r} is not valid for {incident.rule!r} incidents"
        )
    return action


def _audit(path: Path, record: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def run_action(
    incident: Incident,
    action_id: str,
    approver: Approver,
    audit_log: Path,
    execute: bool = False,
    operator: str | None = None,
) -> dict[str, object]:
    """Validate, ask for approval, then dry-run or execute. Returns the audit record."""
    action = validate_action(incident, action_id)
    approved = approver(incident, action)
    record: dict[str, object] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "incident_id": incident.incident_id,
        "rule": incident.rule,
        "action_id": action.action_id,
        "device_ids": incident.device_ids,
        "operator": operator or os.environ.get("USER", "unknown"),
        "approved": approved,
        "mode": "execute" if execute else "dry-run",
    }
    if not approved:
        record["outcome"] = "rejected by operator"
        logger.warning("Action %s for %s was rejected", action_id, incident.incident_id)
    elif execute:
        # Simulated devices: record the change instead of calling a device API.
        record["outcome"] = f"executed (simulated) on {len(incident.device_ids)} device(s)"
        logger.info("Executed %s for %s", action_id, incident.incident_id)
    else:
        record["outcome"] = "dry-run: no change made"
        logger.info("Dry-run of %s for %s", action_id, incident.incident_id)
    _audit(audit_log, record)
    return record
