"""Configuration read from environment variables.

Nothing secret lives in code. Every setting has a safe default so the project
runs on a laptop with no configuration at all.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """Raised when an environment variable holds an invalid value."""


def _env_int(name: str, default: int, minimum: int = 0, maximum: int | None = None) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum or (maximum is not None and value > maximum):
        raise ConfigError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


@dataclass(frozen=True)
class Thresholds:
    """Detection thresholds. 'Sustained' means N consecutive readings."""

    offline_after_seconds: int = 180
    cpu_high_percent: int = 90
    memory_high_percent: int = 90
    temp_warning_c: int = 70
    temp_critical_c: int = 80
    packet_loss_percent: int = 5
    sustained_readings: int = 3
    fleet_offline_critical_percent: int = 10

    @classmethod
    def from_env(cls) -> Thresholds:
        thresholds = cls(
            offline_after_seconds=_env_int("OFFLINE_AFTER_SECONDS", 180, minimum=1),
            cpu_high_percent=_env_int("CPU_HIGH_PERCENT", 90, 1, 100),
            memory_high_percent=_env_int("MEMORY_HIGH_PERCENT", 90, 1, 100),
            temp_warning_c=_env_int("TEMP_WARNING_C", 70, 1, 150),
            temp_critical_c=_env_int("TEMP_CRITICAL_C", 80, 1, 150),
            packet_loss_percent=_env_int("PACKET_LOSS_PERCENT", 5, 1, 100),
            sustained_readings=_env_int("SUSTAINED_READINGS", 3, 1, 100),
            fleet_offline_critical_percent=_env_int("FLEET_OFFLINE_CRITICAL_PERCENT", 10, 1, 100),
        )
        if thresholds.temp_warning_c >= thresholds.temp_critical_c:
            raise ConfigError("TEMP_WARNING_C must be lower than TEMP_CRITICAL_C")
        return thresholds


@dataclass(frozen=True)
class AIConfig:
    provider: str = "auto"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2:3b"
    timeout_seconds: int = 60

    @classmethod
    def from_env(cls) -> AIConfig:
        provider = os.environ.get("AI_PROVIDER", "auto").strip().lower()
        if provider not in {"auto", "ollama", "mock"}:
            raise ConfigError(f"AI_PROVIDER must be auto, ollama or mock, got {provider!r}")
        return cls(
            provider=provider,
            ollama_base_url=os.environ.get("OLLAMA_BASE_URL", cls.ollama_base_url).rstrip("/"),
            ollama_model=os.environ.get("OLLAMA_MODEL", cls.ollama_model),
            timeout_seconds=_env_int("OLLAMA_TIMEOUT_SECONDS", 60, 1, 600),
        )


def data_dir() -> Path:
    """Folder for generated files. Created on demand."""
    path = Path(os.environ.get("CLOUDOPS_DATA_DIR", "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path
