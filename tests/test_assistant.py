from __future__ import annotations

import json

import pytest
import requests

from cloudops.assistant import (
    IncidentAssistant,
    MockProvider,
    OllamaProvider,
    ProviderUnavailableError,
    build_prompt,
)
from cloudops.config import AIConfig

from .test_actions import make_incident


class FakeProvider:
    name = "fake"
    model = "fake-1"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, system: str, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.reply


class DownProvider:
    name = "ollama"
    model = "x"

    def complete(self, system: str, prompt: str) -> str:
        raise ProviderUnavailableError("Ollama is not reachable")


def test_mock_provider_gives_deterministic_analysis():
    analysis = IncidentAssistant(MockProvider()).analyse(make_incident())
    assert analysis.provider == "mock"
    assert analysis.recommended_actions == []  # make_incident has no suggested runbook
    assert analysis.probable_root_causes


def test_prompt_lists_only_actions_valid_for_the_incident():
    prompt = build_prompt(make_incident("high_cpu"))
    assert "restart_telemetry_agent" in prompt
    assert "failover_network_link" not in prompt


def test_actions_outside_the_allow_list_are_dropped():
    reply = json.dumps(
        {
            "summary": "s",
            "probable_root_causes": ["runaway process"],
            "recommended_actions": [
                "restart_telemetry_agent",
                "delete_vm",
                "failover_network_link",
            ],
            "confidence": "high",
        }
    )
    analysis = IncidentAssistant(FakeProvider(reply)).analyse(make_incident("high_cpu"))
    assert analysis.recommended_actions == ["restart_telemetry_agent"]
    assert analysis.rejected_actions == ["delete_vm", "failover_network_link"]


def test_unknown_confidence_defaults_to_low():
    reply = json.dumps({"summary": "s", "confidence": "certain"})
    assert IncidentAssistant(FakeProvider(reply)).analyse(make_incident()).confidence == "low"


def test_invalid_json_from_model_falls_back_to_mock():
    analysis = IncidentAssistant(FakeProvider("not json"), fallback=MockProvider()).analyse(
        make_incident()
    )
    assert analysis.provider == "mock"
    assert "Fallback" in (analysis.note or "")


def test_unreachable_model_without_fallback_raises():
    with pytest.raises(ProviderUnavailableError):
        IncidentAssistant(DownProvider()).analyse(make_incident())


def test_from_config_selects_providers():
    assert IncidentAssistant.from_config(AIConfig(provider="mock")).provider.name == "mock"
    auto = IncidentAssistant.from_config(AIConfig(provider="auto"))
    assert auto.provider.name == "ollama" and auto.fallback is not None
    strict = IncidentAssistant.from_config(AIConfig(provider="ollama"))
    assert strict.fallback is None


class FakeResponse:
    def __init__(self, status: int, body: object) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> object:
        return self._body


def test_ollama_provider_parses_chat_response(monkeypatch):
    sent = {}

    def fake_post(url, json, timeout):  # noqa: A002 - mirrors requests.post
        sent.update(url=url, body=json, timeout=timeout)
        return FakeResponse(200, {"message": {"content": '{"summary": "ok"}'}})

    monkeypatch.setattr(requests, "post", fake_post)
    provider = OllamaProvider("http://localhost:11434/", "llama3.2:3b", 30)
    assert provider.complete("sys", "user") == '{"summary": "ok"}'
    assert sent["url"] == "http://localhost:11434/api/chat"
    assert sent["body"]["stream"] is False and sent["body"]["format"] == "json"
    assert sent["timeout"] == 30


@pytest.mark.parametrize(
    ("behaviour", "message"),
    [
        (requests.ConnectionError(), "not reachable"),
        (requests.Timeout(), "timed out"),
        (FakeResponse(404, {}), "ollama pull"),
        (FakeResponse(500, {}), "HTTP 500"),
        (FakeResponse(200, {"unexpected": True}), "Unexpected response"),
    ],
)
def test_ollama_errors_are_clear(monkeypatch, behaviour, message):
    def fake_post(*args, **kwargs):
        if isinstance(behaviour, Exception):
            raise behaviour
        return behaviour

    monkeypatch.setattr(requests, "post", fake_post)
    with pytest.raises(ProviderUnavailableError, match=message):
        OllamaProvider("http://localhost:11434", "llama3.2:3b").complete("s", "u")
