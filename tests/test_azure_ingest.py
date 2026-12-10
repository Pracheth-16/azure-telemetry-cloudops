from __future__ import annotations

import gzip
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from azure.core.exceptions import ClientAuthenticationError

from cloudops.azure_ingest import (
    AZURE_MONITOR_SCOPE,
    AzureIngestError,
    AzureLogsIngestor,
    chunk_records,
    reading_to_log_record,
)
from cloudops.cli import main
from cloudops.config import AzureIngestConfig, ConfigError
from cloudops.models import DeviceStatus
from cloudops.simulator import TelemetrySimulator, write_jsonl
from tests.conftest import reading


def _config(batch_size: int = 500) -> AzureIngestConfig:
    return AzureIngestConfig(
        dce_endpoint="https://dce-telemetry-dev.indiasouthcentral-1.ingest.monitor.azure.com",
        dcr_immutable_id="dcr-0123456789abcdef0123456789abcdef",
        stream_name="Custom-DeviceTelemetry_CL",
        batch_size=batch_size,
        timeout_seconds=15,
    )


def _fake_credential(token: str = "fake-bearer-token") -> MagicMock:
    cred = MagicMock()
    cred.get_token.return_value = SimpleNamespace(token=token)
    return cred


def test_azure_config_from_env_validates_required_vars(monkeypatch):
    monkeypatch.delenv("AZURE_DCE_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_DCR_IMMUTABLE_ID", raising=False)
    with pytest.raises(ConfigError, match="AZURE_DCE_ENDPOINT"):
        AzureIngestConfig.from_env()

    monkeypatch.setenv("AZURE_DCE_ENDPOINT", "http://not-https.example.com")
    monkeypatch.setenv("AZURE_DCR_IMMUTABLE_ID", "dcr-123")
    with pytest.raises(ConfigError, match="https://"):
        AzureIngestConfig.from_env()

    monkeypatch.setenv("AZURE_DCE_ENDPOINT", "https://dce.example.com/")
    monkeypatch.delenv("AZURE_DCR_IMMUTABLE_ID", raising=False)
    with pytest.raises(ConfigError, match="AZURE_DCR_IMMUTABLE_ID"):
        AzureIngestConfig.from_env()

    monkeypatch.setenv("AZURE_DCR_IMMUTABLE_ID", "dcr-123")
    cfg = AzureIngestConfig.from_env()
    assert cfg.dce_endpoint == "https://dce.example.com"
    assert cfg.dcr_immutable_id == "dcr-123"
    assert cfg.stream_name == "Custom-DeviceTelemetry_CL"


def test_reading_to_log_record_matches_custom_table_schema():
    item = reading("dev-0007", 2, cpu=91.5, status=DeviceStatus.DEGRADED)
    record = reading_to_log_record(item)
    assert record == {
        "TimeGenerated": "2026-12-10T09:02:00+00:00",
        "device_id": "dev-0007",
        "site": "BLR-HQ",
        "device_type": "control-processor",
        "cpu_percent": 91.5,
        "memory_percent": 50.0,
        "temperature_c": 45.0,
        "network_kbps": 800.0,
        "packet_loss_percent": 0.2,
        "status": "degraded",
    }


def test_chunk_records_splits_by_count_and_bytes():
    records = [{"id": i, "payload": "x" * 20} for i in range(5)]
    by_count = list(chunk_records(records, max_records=2, max_bytes=10_000))
    assert [len(b) for b in by_count] == [2, 2, 1]

    by_bytes = list(chunk_records(records, max_records=100, max_bytes=80))
    assert len(by_bytes) >= 3
    assert sum(len(b) for b in by_bytes) == 5


def test_ingestor_sends_gzipped_json_with_bearer_token():
    session = MagicMock()
    response = MagicMock(status_code=204, text="")
    session.post.return_value = response
    credential = _fake_credential("secret-test-token")

    ingestor = AzureLogsIngestor(_config(batch_size=2), credential=credential, session=session)
    readings = [reading("dev-0001", 0), reading("dev-0002", 1), reading("dev-0003", 2)]
    result = ingestor.ingest(readings)

    assert result.records_total == 3
    assert result.records_sent == 3
    assert result.batches_sent == 2
    assert result.dry_run is False
    credential.get_token.assert_called_once_with(AZURE_MONITOR_SCOPE)
    assert session.post.call_count == 2

    first_call = session.post.call_args_list[0]
    assert first_call.args[0] == (
        "https://dce-telemetry-dev.indiasouthcentral-1.ingest.monitor.azure.com"
        "/dataCollectionRules/dcr-0123456789abcdef0123456789abcdef"
        "/streams/Custom-DeviceTelemetry_CL?api-version=2023-01-01"
    )
    assert first_call.kwargs["headers"]["Authorization"] == "Bearer secret-test-token"
    assert first_call.kwargs["headers"]["Content-Encoding"] == "gzip"
    decoded = json.loads(gzip.decompress(first_call.kwargs["data"]).decode("utf-8"))
    assert len(decoded) == 2
    assert decoded[0]["device_id"] == "dev-0001"


def test_ingestor_dry_run_skips_auth_and_http():
    session = MagicMock()
    credential = _fake_credential()
    ingestor = AzureLogsIngestor(_config(), credential=credential, session=session)

    result = ingestor.ingest([reading("dev-0001", 0)], dry_run=True)

    assert result.records_total == 1
    assert result.records_sent == 0
    assert result.batches_sent == 0
    assert result.bytes_compressed > 0
    credential.get_token.assert_not_called()
    session.post.assert_not_called()


def test_ingestor_403_mentions_monitoring_metrics_publisher():
    session = MagicMock()
    session.post.return_value = MagicMock(status_code=403, text="Forbidden")
    ingestor = AzureLogsIngestor(_config(), credential=_fake_credential(), session=session)

    with pytest.raises(AzureIngestError, match="Monitoring Metrics Publisher"):
        ingestor.ingest([reading("dev-0001", 0)])


def test_ingestor_auth_error_suggests_az_login():
    credential = MagicMock()
    credential.get_token.side_effect = ClientAuthenticationError("no token")
    ingestor = AzureLogsIngestor(_config(), credential=credential, session=MagicMock())

    with pytest.raises(AzureIngestError, match="az login"):
        ingestor.ingest([reading("dev-0001", 0)])


def test_ingestor_network_error_wraps_requests_exception():
    session = MagicMock()
    session.post.side_effect = requests.Timeout("timed out")
    ingestor = AzureLogsIngestor(_config(), credential=_fake_credential(), session=session)

    with pytest.raises(AzureIngestError, match="Logs Ingestion API request failed"):
        ingestor.ingest([reading("dev-0001", 0)])


def test_cli_upload_dry_run_and_live(tmp_path, monkeypatch, capsys):
    telemetry = tmp_path / "telemetry.jsonl"
    readings = list(TelemetrySimulator(device_count=20, ticks=2, scenario="normal").generate())
    write_jsonl(readings, telemetry)

    monkeypatch.setenv("AZURE_DCE_ENDPOINT", "https://dce.example.com")
    monkeypatch.setenv("AZURE_DCR_IMMUTABLE_ID", "dcr-abc")

    assert main(["upload", "--input", str(telemetry), "--limit", "5", "--dry-run"]) == 0
    assert "Dry run: validated 5 readings" in capsys.readouterr().out

    fake_result = SimpleNamespace(records_sent=5, batches_sent=1, bytes_compressed=250)
    mock_ingest = MagicMock(return_value=fake_result)
    monkeypatch.setattr(AzureLogsIngestor, "ingest", mock_ingest)

    assert main(["upload", "--input", str(telemetry), "--limit", "5"]) == 0
    assert "Uploaded 5 readings in 1 batch(es)" in capsys.readouterr().out
    mock_ingest.assert_called_once()


def test_cli_simulate_with_upload_flag(tmp_path, monkeypatch, capsys):
    telemetry = tmp_path / "sim.jsonl"
    monkeypatch.setenv("AZURE_DCE_ENDPOINT", "https://dce.example.com")
    monkeypatch.setenv("AZURE_DCR_IMMUTABLE_ID", "dcr-abc")

    captured = {}

    def fake_ingest(self, readings, *, dry_run=False):
        items = list(readings)
        captured["count"] = len(items)
        return SimpleNamespace(records_sent=len(items), batches_sent=1, bytes_compressed=400)

    monkeypatch.setattr(AzureLogsIngestor, "ingest", fake_ingest)

    assert (
        main(
            [
                "simulate",
                "--devices",
                "15",
                "--ticks",
                "2",
                "--scenario",
                "normal",
                "--out",
                str(telemetry),
                "--upload",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Generated 30 readings" in out
    assert "Uploaded 30 readings in 1 batch(es)" in out
    assert captured["count"] == 30
