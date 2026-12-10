"""Azure Monitor Logs Ingestion API client (DCE + DCR + DefaultAzureCredential)."""

from __future__ import annotations

import gzip
import json
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC
from typing import Any, Protocol

import requests
from azure.core.exceptions import ClientAuthenticationError
from azure.identity import DefaultAzureCredential

from .config import AzureIngestConfig
from .models import TelemetryReading

logger = logging.getLogger(__name__)

AZURE_MONITOR_SCOPE = "https://monitor.azure.com/.default"
LOGS_INGESTION_API_VERSION = "2023-01-01"
# Azure Logs Ingestion API limits each request body to 1 MB; stay safely under it.
MAX_BATCH_BYTES = 900_000


class AzureIngestError(RuntimeError):
    """Raised when authenticating or posting telemetry to Azure Monitor fails."""


class TokenProvider(Protocol):
    """Minimal credential protocol satisfied by azure.identity credentials."""

    def get_token(self, *scopes: str, **kwargs: Any) -> Any: ...


@dataclass(frozen=True)
class IngestResult:
    """Summary returned after uploading (or dry-run validating) telemetry batches."""

    records_total: int
    records_sent: int
    batches_sent: int
    bytes_compressed: int
    dry_run: bool
    endpoint_url: str


def reading_to_log_record(reading: TelemetryReading) -> dict[str, Any]:
    """Map a TelemetryReading to the Custom-DeviceTelemetry_CL stream schema."""
    return {
        "TimeGenerated": reading.timestamp.astimezone(UTC).isoformat(),
        "device_id": reading.device_id,
        "site": reading.site,
        "device_type": reading.device_type,
        "cpu_percent": reading.cpu_percent,
        "memory_percent": reading.memory_percent,
        "temperature_c": reading.temperature_c,
        "network_kbps": reading.network_kbps,
        "packet_loss_percent": reading.packet_loss_percent,
        "status": reading.status.value,
    }


def chunk_records(
    records: Iterable[dict[str, Any]],
    max_records: int,
    max_bytes: int = MAX_BATCH_BYTES,
) -> Iterator[list[dict[str, Any]]]:
    """Group records into batches respecting both record count and payload byte limits."""
    if max_records < 1:
        raise ValueError("max_records must be >= 1")
    batch: list[dict[str, Any]] = []
    batch_bytes = 2  # JSON array brackets "[]"

    for record in records:
        encoded_size = len(json.dumps(record, separators=(",", ":")).encode("utf-8"))
        if encoded_size + 2 > max_bytes:
            raise AzureIngestError(
                f"Single telemetry record ({encoded_size} bytes) exceeds max batch size {max_bytes}"
            )
        projected = batch_bytes + encoded_size + (1 if batch else 0)
        if batch and (len(batch) >= max_records or projected > max_bytes):
            yield batch
            batch = []
            batch_bytes = 2

        batch.append(record)
        batch_bytes += encoded_size + (1 if len(batch) > 1 else 0)

    if batch:
        yield batch


class AzureLogsIngestor:
    """Uploads telemetry batches to Azure Log Analytics via a DCE and DCR."""

    def __init__(
        self,
        config: AzureIngestConfig,
        *,
        credential: TokenProvider | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self._credential = credential
        self._session = session or requests.Session()

    @property
    def ingest_url(self) -> str:
        return (
            f"{self.config.dce_endpoint.rstrip('/')}"
            f"/dataCollectionRules/{self.config.dcr_immutable_id}"
            f"/streams/{self.config.stream_name}"
            f"?api-version={LOGS_INGESTION_API_VERSION}"
        )

    def _get_token(self) -> str:
        credential = self._credential or DefaultAzureCredential(
            exclude_interactive_browser_credential=True
        )
        try:
            token = credential.get_token(AZURE_MONITOR_SCOPE)
        except ClientAuthenticationError as exc:
            raise AzureIngestError(
                "Azure authentication failed. Run `az login` or configure service principal "
                "environment variables "
                f"(AZURE_CLIENT_ID/AZURE_TENANT_ID/AZURE_CLIENT_SECRET): {exc}"
            ) from exc
        except Exception as exc:  # pragma: no cover - defensive wrapper for SDK errors
            raise AzureIngestError(f"Azure authentication failed: {exc}") from exc
        if not getattr(token, "token", None):
            raise AzureIngestError("Azure credential returned an empty access token")
        return str(token.token)

    def ingest(
        self, readings: Iterable[TelemetryReading], *, dry_run: bool = False
    ) -> IngestResult:
        """Send readings to the Logs Ingestion API (or validate/count when dry_run=True)."""
        records = [reading_to_log_record(reading) for reading in readings]
        if not records:
            return IngestResult(
                records_total=0,
                records_sent=0,
                batches_sent=0,
                bytes_compressed=0,
                dry_run=dry_run,
                endpoint_url=self.ingest_url,
            )

        batches = list(chunk_records(records, max_records=self.config.batch_size))
        total_compressed = 0
        token = None if dry_run else self._get_token()

        for batch_index, batch in enumerate(batches, start=1):
            payload = gzip.compress(json.dumps(batch, separators=(",", ":")).encode("utf-8"))
            total_compressed += len(payload)
            if dry_run:
                continue

            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            }
            try:
                response = self._session.post(
                    self.ingest_url,
                    data=payload,
                    headers=headers,
                    timeout=self.config.timeout_seconds,
                )
            except requests.RequestException as exc:
                raise AzureIngestError(
                    f"Logs Ingestion API request failed on batch {batch_index}/{len(batches)}: "
                    f"{exc}"
                ) from exc

            if not 200 <= response.status_code < 300:
                detail = response.text.strip()[:300]
                hint = ""
                if response.status_code == 403:
                    hint = (
                        " (ensure your identity has the 'Monitoring Metrics Publisher' role "
                        "on the Data Collection Rule)"
                    )
                raise AzureIngestError(
                    f"Logs Ingestion API returned HTTP {response.status_code} on batch "
                    f"{batch_index}/{len(batches)}{hint}: {detail}"
                )
            logger.info(
                "Uploaded batch %d/%d (%d records, %d bytes gzipped)",
                batch_index,
                len(batches),
                len(batch),
                len(payload),
            )

        return IngestResult(
            records_total=len(records),
            records_sent=0 if dry_run else len(records),
            batches_sent=0 if dry_run else len(batches),
            bytes_compressed=total_compressed,
            dry_run=dry_run,
            endpoint_url=self.ingest_url,
        )
