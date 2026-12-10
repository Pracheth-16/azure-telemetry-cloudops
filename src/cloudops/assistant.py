"""Read-only AI incident assistant.

The assistant receives incident summaries and returns probable root causes and
recommended actions. It has no credentials and no tools that change anything:
its output is advice. Recommended actions are filtered against the recovery
allow-list, and running any of them still needs human approval
(see actions.py).

Providers:
* OllamaProvider - a local model served by Ollama (http://localhost:11434).
* MockProvider   - deterministic, rule-based answers for tests and offline demos.

With AI_PROVIDER=auto the assistant tries Ollama and, if it is unreachable,
uses the mock provider. The output always says which provider produced it, so
a mock answer is never mistaken for a model answer.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import requests

from .actions import RECOVERY_ACTIONS
from .config import AIConfig
from .models import Incident

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a cloud operations incident analyst for an IoT device fleet.
You are read-only: you cannot run commands, change systems or approve actions.
Use only the incident data provided. If the data is not enough, say so.
Reply with JSON only, in exactly this shape:
{"summary": "<one sentence>",
 "probable_root_causes": ["<cause>", "..."],
 "recommended_actions": ["<action_id from the allowed list>", "..."],
 "investigation_steps": ["<step>", "..."],
 "confidence": "low" | "medium" | "high"}
Only use action IDs from the allowed list. A human will review everything you suggest."""

MOCK_KNOWLEDGE: dict[str, dict[str, list[str]]] = {
    "offline": {
        "causes": [
            "Device lost network connectivity (switch port, Wi-Fi or VLAN change)",
            "Device lost power or is rebooting in a loop",
            "Telemetry agent crashed while the device stayed up",
        ],
        "steps": [
            "Check the device's last telemetry and status before it went silent",
            "Check whether other devices at the same site are also silent",
            "Check switch or access-point logs for the device's port",
        ],
    },
    "fleet_offline": {
        "causes": [
            "Site-level network or internet outage",
            "Site power outage",
            "Upstream ingestion endpoint unavailable (if devices across sites are affected)",
        ],
        "steps": [
            "Check whether all silent devices share one site or gateway",
            "Check the site's internet circuit and firewall status",
            "Check the cloud ingestion endpoint's health and recent deployments",
        ],
    },
    "high_cpu": {
        "causes": [
            "Runaway process or stuck loop in the telemetry agent or firmware",
            "Unexpectedly heavy workload on the device",
        ],
        "steps": [
            "Compare CPU with memory and network on the same device",
            "Check for a recent firmware or configuration change",
        ],
    },
    "high_memory": {
        "causes": [
            "Memory leak in the agent or firmware (memory rises steadily over time)",
            "Cache or buffer growth because data cannot be sent upstream",
        ],
        "steps": [
            "Check whether memory rose steadily (leak) or jumped once (load)",
            "Check packet loss: a blocked uplink can make buffers grow",
        ],
    },
    "overheating": {
        "causes": [
            "Blocked ventilation or failed fan",
            "High ambient temperature in the equipment rack or room",
        ],
        "steps": [
            "Check other devices in the same rack or room for rising temperature",
            "Check whether CPU load is also high (heat from work, not environment)",
        ],
    },
    "high_temperature": {
        "causes": ["Rising ambient temperature", "Reduced airflow"],
        "steps": ["Track the trend; escalate if it reaches the critical threshold"],
    },
    "network_degraded": {
        "causes": [
            "Wi-Fi interference or weak signal",
            "Faulty cable or switch port",
            "Congested site uplink",
        ],
        "steps": [
            "Check whether other devices on the same site show packet loss",
            "Check interface error counters on the switch port",
        ],
    },
    "degraded": {
        "causes": ["Transient spike that has not persisted"],
        "steps": ["Keep watching; no action until a metric breach is sustained"],
    },
}


@dataclass
class Analysis:
    incident_id: str
    provider: str
    model: str
    summary: str
    probable_root_causes: list[str]
    recommended_actions: list[str]
    investigation_steps: list[str]
    confidence: str
    rejected_actions: list[str] = field(default_factory=list)
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class ProviderUnavailableError(RuntimeError):
    """The model server could not be reached or returned an unusable answer."""


class Provider(Protocol):
    name: str
    model: str

    def complete(self, system: str, prompt: str) -> str: ...


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str, model: str, timeout_seconds: int = 60) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout_seconds

    def complete(self, system: str, prompt: str) -> str:
        url = f"{self.base_url}/api/chat"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.1},
        }
        try:
            response = requests.post(url, json=payload, timeout=self.timeout)
        except requests.ConnectionError as exc:
            raise ProviderUnavailableError(
                f"Ollama is not reachable at {self.base_url}. Start it with 'ollama serve'."
            ) from exc
        except requests.Timeout as exc:
            raise ProviderUnavailableError(f"Ollama timed out after {self.timeout}s") from exc
        if response.status_code == 404:
            raise ProviderUnavailableError(
                f"Model {self.model!r} not found. Pull it with 'ollama pull {self.model}'."
            )
        if response.status_code >= 400:
            raise ProviderUnavailableError(f"Ollama returned HTTP {response.status_code}")
        try:
            return str(response.json()["message"]["content"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderUnavailableError("Unexpected response format from Ollama") from exc


class MockProvider:
    """Deterministic answers based on the incident rule. No model involved."""

    name = "mock"
    model = "rule-based"

    def complete(self, system: str, prompt: str) -> str:
        incident = json.loads(prompt.split("INCIDENT:\n", 1)[1].split("\n\nALLOWED", 1)[0])
        knowledge = MOCK_KNOWLEDGE.get(incident["rule"], MOCK_KNOWLEDGE["degraded"])
        runbook = incident.get("suggested_runbook")
        return json.dumps(
            {
                "summary": f"Rule-based analysis of: {incident['title']}",
                "probable_root_causes": knowledge["causes"],
                "recommended_actions": [runbook] if runbook else [],
                "investigation_steps": knowledge["steps"],
                "confidence": "low",
            }
        )


def build_prompt(incident: Incident) -> str:
    allowed = {
        action_id: action.description
        for action_id, action in RECOVERY_ACTIONS.items()
        if incident.rule in action.applies_to
    }
    return (
        "INCIDENT:\n"
        + json.dumps(incident.to_dict(), indent=2)
        + "\n\nALLOWED ACTIONS:\n"
        + json.dumps(allowed, indent=2)
    )


class IncidentAssistant:
    def __init__(self, provider: Provider, fallback: Provider | None = None) -> None:
        self.provider = provider
        self.fallback = fallback

    @classmethod
    def from_config(cls, config: AIConfig) -> IncidentAssistant:
        if config.provider == "mock":
            return cls(MockProvider())
        ollama = OllamaProvider(config.ollama_base_url, config.ollama_model, config.timeout_seconds)
        fallback = MockProvider() if config.provider == "auto" else None
        return cls(ollama, fallback)

    def analyse(self, incident: Incident) -> Analysis:
        prompt = build_prompt(incident)
        provider: Provider = self.provider
        note = None
        try:
            raw = provider.complete(SYSTEM_PROMPT, prompt)
            parsed = _parse_json(raw)
        except ProviderUnavailableError as exc:
            if self.fallback is None:
                raise
            logger.warning("%s; using the mock provider instead", exc)
            note = f"Fallback to mock provider: {exc}"
            provider = self.fallback
            parsed = _parse_json(provider.complete(SYSTEM_PROMPT, prompt))
        return _to_analysis(incident, provider, parsed, note)


def _parse_json(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderUnavailableError("Model did not return valid JSON") from exc
    if not isinstance(data, dict):
        raise ProviderUnavailableError("Model returned JSON that is not an object")
    return data


def _str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()][:10]
    if isinstance(value, str) and value.strip():
        return [value]
    return []


def _to_analysis(
    incident: Incident, provider: Provider, data: dict[str, Any], note: str | None
) -> Analysis:
    proposed = _str_list(data.get("recommended_actions"))
    allowed = [
        a
        for a in proposed
        if a in RECOVERY_ACTIONS and incident.rule in RECOVERY_ACTIONS[a].applies_to
    ]
    rejected = [a for a in proposed if a not in allowed]
    if rejected:
        logger.warning(
            "Dropped actions outside the allow-list for %s: %s", incident.incident_id, rejected
        )
    confidence = str(data.get("confidence", "low")).lower()
    return Analysis(
        incident_id=incident.incident_id,
        provider=provider.name,
        model=provider.model,
        summary=str(data.get("summary", "")).strip() or incident.title,
        probable_root_causes=_str_list(data.get("probable_root_causes")),
        recommended_actions=allowed,
        investigation_steps=_str_list(data.get("investigation_steps")),
        confidence=confidence if confidence in {"low", "medium", "high"} else "low",
        rejected_actions=rejected,
        note=note,
    )
