# Azure Telemetry CloudOps

A cloud operations MVP for an IoT device fleet: a Python telemetry simulator, Azure Monitor Logs
Ingestion API integration (DCE + DCR + custom `DeviceTelemetry_CL` table), KQL operational
queries, rule-based incident detection with severity levels, an approval-gated recovery workflow,
a read-only AI incident assistant (local Ollama model, with a rule-based fallback), Terraform for
Azure, and GitHub Actions CI.

> Status: MVP. Everything below marked **Verified** was run and tested. Items marked **Pending**
> are written but not yet run in the stated environment. See [Project status](#project-status).

## Problem

Large IoT fleets (conference-room controllers, touch panels, video codecs, sensors) send a constant
stream of telemetry to the cloud. An operations team has to notice when a device goes silent,
overheats or runs out of memory, decide how urgent it is, find the likely cause and recover it
safely, at any hour. Doing that by eye over thousands of devices does not scale.

This project automates the first three steps (detect, prioritise, explain) and keeps a human in
control of the fourth (recover).

## Architecture

```mermaid
flowchart LR
    SIM["Device simulator<br/>100 devices, 5 fault types"] -->|JSONL telemetry| DET["Incident detector<br/>rules + severity"]
    SIM -->|cloudops upload / --upload<br/>DefaultAzureCredential| DCE["Azure Monitor DCE<br/>Logs Ingestion API"]
    DCE --> DCR["Data Collection Rule<br/>Custom-DeviceTelemetry_CL"]
    DCR --> LAW[("Log Analytics<br/>DeviceTelemetry_CL")]
    LAW -->|KQL queries| KQL["Health, offline, thermal,<br/>CPU/memory, network"]
    DET -->|incidents.json| AI["AI incident assistant<br/>read-only"]
    AI -->|root causes + suggested actions| ENG["On-call engineer"]
    ENG -->|approves| ACT["Recovery actions<br/>allow-list, dry-run default"]
    ACT --> AUD[("Audit log")]
    AI -.->|local HTTP| OLL["Ollama model"]
    TF["Terraform"] -->|provisions| AZ["Azure RG, Workspace,<br/>DCE, DCR, Table, RBAC"]
    GHA["GitHub Actions"] -->|tests, lint, fmt, validate| REPO["This repository"]
```

| Component | File | What it does |
|---|---|---|
| Simulator | `src/cloudops/simulator.py` | Generates CPU, memory, temperature, network and packet-loss telemetry for a fleet across 4 sites, with injected faults. Seeded, so runs are reproducible. |
| Azure Ingestion | `src/cloudops/azure_ingest.py` | Authenticates with `DefaultAzureCredential` and uploads gzip-compressed telemetry batches to the Azure Monitor Logs Ingestion API (DCE + DCR). |
| Detector | `src/cloudops/detector.py` | Turns telemetry into incidents: offline devices, sustained high CPU/memory, overheating, network degradation. Groups mass outages into one critical incident. |
| Reports | `src/cloudops/reporting.py` | Writes a structured JSON incident report and prints an on-call table. |
| AI assistant | `src/cloudops/assistant.py` | Sends one incident at a time to a local Ollama model and returns probable root causes, investigation steps and recommended actions. |
| Recovery actions | `src/cloudops/actions.py` | A fixed allow-list of recovery actions. Each needs explicit human approval, runs as a dry-run by default and is written to an audit log. |
| CLI | `src/cloudops/cli.py` | `cloudops simulate / upload / detect / analyse / remediate / actions / demo` |
| KQL queries | `kql/*.kql` | Operational Log Analytics queries for fleet health, offline devices, overheating, CPU/memory pressure, network degradation and site summaries. |
| Terraform | `terraform/` | Azure provider, resource group, optional Log Analytics workspace, `DeviceTelemetry_CL` custom table, DCE, DCR and `Monitoring Metrics Publisher` RBAC. |
| CI | `.github/workflows/ci.yml` | Ruff lint, pytest on Python 3.11 and 3.12, demo + upload dry-run smoke tests, `terraform fmt` and `terraform validate`. |

## Technology stack

Python 3.11+ (`requests`, `azure-identity`), pytest, Ruff, Terraform with the `azurerm` 4.x
provider, Microsoft Azure (Log Analytics, Data Collection Endpoint, Data Collection Rule, KQL),
GitHub Actions, Ollama for local LLM inference.

## Quick start

```bash
git clone https://github.com/Pracheth-16/azure-telemetry-cloudops.git
cd azure-telemetry-cloudops
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

cloudops demo --provider mock      # simulate + detect + analyse, no model needed
```

Generated files go to `data/` (git-ignored): `telemetry.jsonl`, `incidents.json`,
`analysis.json`, `actions_audit.jsonl`.

## Commands

```bash
cloudops simulate --devices 100 --scenario incident     # or: normal, site-outage
cloudops simulate --devices 100 --upload                # simulate and upload to Azure
cloudops upload --input data/telemetry.jsonl --dry-run  # validate Azure payload locally
cloudops upload --input data/telemetry.jsonl            # upload via Azure Logs Ingestion API
cloudops detect                                         # report + table
cloudops detect --fail-on-critical                      # exit code 2 if any critical incident
cloudops analyse --provider auto --limit 5              # Ollama, else rule-based fallback
cloudops actions                                        # list allow-listed recovery actions
cloudops remediate --incident <ID> --action <ACTION>    # asks for approval, dry-run
cloudops remediate --incident <ID> --action <ACTION> --execute
```

Configuration comes from environment variables (see `.env.example`). Nothing secret is needed.
To load a `.env` file into your shell: `set -a; source .env; set +a`.

## Incident scenarios

| Scenario | What is injected | What detection reports |
|---|---|---|
| `normal` | Nothing | 0 incidents |
| `incident` | 3 offline, 4 CPU spike, 2 memory leak, 2 overheating, 3 network degraded | 14 incidents: 2 critical, 9 high, 3 medium |
| `site-outage` | All 25 devices at one site stop reporting | 1 critical incident naming the site, instead of 25 separate pages |

Faults start a third of the way into the run, so each faulty device first shows a healthy baseline.

### Detection rules and severity

| Rule | Condition (defaults, configurable) | Severity | Suggested action |
|---|---|---|---|
| `fleet_offline` | ≥10% of devices silent | critical | `escalate_site_outage` |
| `overheating` | ≥80 °C for 3 consecutive readings | critical | `enable_thermal_throttling` |
| `offline` | no telemetry for >180 s | high | `check_device_connectivity` |
| `high_cpu` | ≥90% for 3 consecutive readings | high | `restart_telemetry_agent` |
| `high_memory` | ≥90% for 3 consecutive readings | high | `reboot_device` |
| `high_temperature` | ≥70 °C for 3 consecutive readings | medium | `enable_thermal_throttling` |
| `network_degraded` | packet loss ≥5% for 3 consecutive readings | medium | `failover_network_link` |
| `degraded` | device self-reports degraded, no sustained breach | low | none (watch) |

"Sustained" works like an Azure Monitor alert evaluation window: a single spike is not paged.

## Sample output (real run)

```text
$ cloudops simulate
Generated 979 readings from 100 devices -> data/telemetry.jsonl

$ cloudops detect
Devices seen: 100   Readings: 979   Rejected lines: 0
Incidents: critical 2, high 9, medium 3, low 0  (total 14)

ID            SEVERITY  RULE              TITLE
------------------------------------------------------------------------------
INC-03875054  critical  overheating       Critical temperature on dev-0070
INC-3EAF4C2F  critical  overheating       Critical temperature on dev-0087
INC-26DF91E2  high      offline           Device dev-0082 is offline
INC-2F601329  high      offline           Device dev-0004 is offline
...

$ cloudops detect --input data/outage.jsonl     # site-outage scenario
INC-4EF06D68  critical  fleet_offline     Site outage: 25 devices offline at HYD-DC
```

Incident IDs depend on the run's timestamps, so yours will differ. The incident counts will not.

## The AI incident assistant

The assistant is deliberately limited:

* **Read-only.** It receives one incident's data and returns text. It has no credentials and no
  tool that changes anything.
* **Allow-listed suggestions.** The prompt lists only the recovery actions valid for that incident.
  Anything else the model suggests is dropped and logged as `rejected_actions`.
* **Human approval.** Running any action is a separate command that asks the engineer to type
  `yes`, defaults to a dry-run and writes an audit record.
* **Explicit fallback.** With `AI_PROVIDER=auto`, if Ollama is not reachable or returns invalid
  JSON, a rule-based mock answers instead, and the output says so (`provider: mock`, plus a note).
  Use `AI_PROVIDER=ollama` to fail instead of falling back.

### Run it with Ollama (local, free)

```bash
ollama pull llama3.2:3b      # about 2 GB download, once
ollama serve                 # if the Ollama app is not already running
cloudops analyse --provider ollama --limit 3
```

## Terraform (Azure)

What it creates: one resource group (free) and, when `enable_log_analytics = true`, a Log
Analytics workspace with a daily ingestion cap, the `DeviceTelemetry_CL` custom table, a Data
Collection Endpoint (`dce-telemetry-<env>`), a Data Collection Rule (`dcr-telemetry-<env>`), and a
`Monitoring Metrics Publisher` RBAC assignment on the DCR for the ingestion principal.

**Cost.** A resource group, DCE, DCR, custom table definition and RBAC assignment have no
standalone charge. Log Analytics bills per GB ingested; the first 5 GB per billing account per
month and 31 days of retention are included in the price. The workspace is off by default in
`prod.tfvars` and capped at 0.1 GB/day when enabled in `dev.tfvars`. Check the
[Azure Monitor pricing page](https://azure.microsoft.com/pricing/details/monitor/) before enabling it.

**Azure for Students regions.** Student subscriptions can only deploy to a few regions, and the
list differs per subscription. Find yours in the portal: Policy > Assignments > *Allowed resource
deployment regions*. Put one of those in `terraform/environments/dev.tfvars`.

```bash
brew install terraform azure-cli      # macOS
az login
export ARM_SUBSCRIPTION_ID=$(az account show --query id -o tsv)

cd terraform
terraform init
terraform fmt -check
terraform validate
terraform plan  -var-file=environments/dev.tfvars -out=dev.tfplan
terraform apply dev.tfplan            # creates the resource group
terraform output
```

**Lifecycle.** `init` downloads the provider; `plan` compares your code with the state file and
Azure, and shows the difference; `apply` makes Azure match the code and records the result in
`terraform.tfstate`; `destroy` removes everything the state file tracks. The state file is the
record of what Terraform manages. It is git-ignored because it can contain sensitive values. For
shared use, move it to Azure Storage with `backend.tf.example`.

**Cleanup.**

```bash
terraform destroy -var-file=environments/dev.tfvars
# or, if state was lost:
az group delete --name rg-telemetry-dev --yes
```

**Separate environments.** dev and prod use separate variable files. Keep separate state per
environment, for example with workspaces: `terraform workspace new prod`, then plan with
`-var-file=environments/prod.tfvars`.

## Azure Log Analytics & KQL

Telemetry is ingested into the custom `DeviceTelemetry_CL` table in `log-telemetry-dev` using
Azure Monitor's Logs Ingestion API (`DefaultAzureCredential` → Data Collection Endpoint
`dce-telemetry-dev` → Data Collection Rule `dcr-telemetry-dev` → `DeviceTelemetry_CL`).

Configure the ingestion settings from Terraform outputs (never commit `.env`):

```bash
cd terraform
export AZURE_DCE_ENDPOINT=$(terraform output -raw logs_ingestion_endpoint)
export AZURE_DCR_IMMUTABLE_ID=$(terraform output -raw data_collection_rule_immutable_id)
export AZURE_DCR_STREAM_NAME=$(terraform output -raw dcr_stream_name)
export AZURE_WORKSPACE_ID=$(terraform output -raw log_analytics_workspace_customer_id)
cd ..

cloudops simulate --devices 100 --scenario incident --out data/telemetry.jsonl
cloudops upload --input data/telemetry.jsonl
```

### Verified live ingestion & KQL queries

All 6 operational queries in `kql/` were executed against `log-telemetry-dev` after uploading **979**
readings from the 100-device `incident` scenario (**979** records verified in `DeviceTelemetry_CL`):

| Query file | Purpose | Verified live result |
|---|---|---|
| `kql/01_device_health_overview.kql` | Latest per-device health snapshot across the fleet | 100 devices returned |
| `kql/02_offline_devices.kql` | Devices silent > 180 s relative to latest heartbeat | 3 offline devices (`dev-0004`, `dev-0015`, `dev-0082`) |
| `kql/03_overheating_devices.kql` | Sustained temperature ≥ 70 °C (critical ≥ 80 °C) | 2 critical devices (`dev-0070`, `dev-0087`) |
| `kql/04_cpu_and_memory_issues.kql` | Sustained CPU ≥ 90% or memory ≥ 90% (3+ readings) | 6 devices (4 CPU spike, 2 memory leak) |
| `kql/05_network_degradation.kql` | Sustained packet loss ≥ 5% (3+ readings) | 3 devices (`dev-0012`, `dev-0055`, `dev-0076`) |
| `kql/06_site_summary.kql` | Per-site health, averages and critical/degraded counts | 4 sites (`PUN-OFFICE`, `CHN-LAB`, `BLR-HQ`, `HYD-DC`) |

> **Tip for querying in Azure Portal / CLI:** In the Azure Portal **Logs** blade for
> `log-telemetry-dev`, switch the query editor from **Simple mode** to **KQL mode**, set the time
> range to **Last 24 hours**, and run any file from `kql/`. From the CLI, use the Log Analytics
> REST API directly (`az rest --method post --url "https://api.loganalytics.io/v1/workspaces/$AZURE_WORKSPACE_ID/query" --resource "https://api.loganalytics.io" --body '{"query": "DeviceTelemetry_CL | count"}'`)
> or install the CLI extension first with `az extension add --name log-analytics` before running
> `az monitor log-analytics query`.

## Tests

```bash
pytest -v              # 64 tests
ruff check . && ruff format --check .
```

The tests cover: simulator volume, ranges, reproducibility, fault injection and malformed input;
Azure Logs Ingestion API config validation, `DefaultAzureCredential` token handling, gzipped
batch chunking, HTTP/RBAC error handling, `cloudops upload` and `cloudops simulate --upload`
(with HTTP and credentials mocked); every detection rule including thresholds, the sustained-breach
window, recovery, severity ordering and mass-outage grouping; the allow-list, approval, dry-run
and audit log; the assistant's action filtering, fallback, confidence handling and every Ollama
error path (with HTTP mocked); and the CLI end to end.

## Security decisions

* No credentials in code or git: configuration comes from environment variables, `.env` and
  Terraform state are git-ignored, `ARM_SUBSCRIPTION_ID` is read from the environment, and Azure
  ingestion uses `DefaultAzureCredential` (`az login` locally, Managed Identity / OIDC in Azure).
* CI has read-only repository permissions and never logs in to Azure.
* The AI model cannot act: suggestions are filtered against an allow-list, and execution needs a
  human `yes`, defaults to dry-run and is audited.
* Bad telemetry lines are skipped and counted, not allowed to crash detection.

## Project status

| Item | Status |
|---|---|
| Simulator, detection, reports, CLI | **Verified**: 64 tests pass; demo and incident runs verified |
| Recovery approval flow and audit log | **Verified** by tests and a manual run |
| Assistant with mock provider | **Verified** |
| Assistant with a live Ollama model | **Pending**: HTTP calls tested with mocks; run `cloudops analyse --provider ollama` on a machine with Ollama |
| `terraform fmt` / `validate` | **Verified** locally (`Success! The configuration is valid.`) |
| `terraform plan` / `apply` against Azure (`dev`) | **Verified**: `rg-telemetry-dev`, `log-telemetry-dev`, `DeviceTelemetry_CL`, `dce-telemetry-dev`, `dcr-telemetry-dev` and DCR RBAC deployed in `indiasouthcentral` |
| Live Azure Logs Ingestion & 6 KQL queries | **Verified**: 979/979 simulated readings uploaded via `AzureCliCredential` and queried across all 6 KQL queries in `log-telemetry-dev` |
| GitHub Actions CI | **Verified** on commit `c4e2078` (run `48545680646` passed); **Pending** push for the new Azure ingestion, KQL and Terraform updates |
| Screenshots in `docs/screenshots/` | **Pending**: `docs/` is currently empty |

## Screenshots to capture

1. `cloudops detect` table for the `incident` scenario.
2. `cloudops detect` for `site-outage` showing one critical incident.
3. `cloudops analyse --provider ollama` output from a real model.
4. A `cloudops remediate` approval prompt and the audit log entry.
5. The green GitHub Actions run.
6. `terraform plan` output, deployed resources in `rg-telemetry-dev`, and a `DeviceTelemetry_CL` KQL result in the Azure portal.

Save them in `docs/screenshots/` and link them here.

## Limitations

* Telemetry is simulated rather than coming from physical hardware sensors, though it is ingested live into Azure Log Analytics via DCE/DCR.
* Recovery actions are recorded in the local audit log, not dispatched to real devices.
* Detection rules are threshold-based; there is no anomaly detection or trend forecasting.
* Azure Monitor scheduled query alert rules and action groups are not provisioned in Terraform yet (KQL queries are run on demand).

## Roadmap

1. Create Azure Monitor scheduled query alert rules and an action group with Terraform.
2. Remote Terraform state in Azure Storage, and a scheduled drift-detection workflow.
3. GitHub Actions OIDC login to Azure for `plan` on pull requests and gated `apply`.
4. PowerShell (Az module) versions of the operational scripts.
5. Give the assistant read-only tools (KQL queries, resource health) behind the same approval gate.

## Career materials

`career-materials/` holds interview-preparation documents built around this project. They describe
the same features, test counts and pending items as this README:

| File | What it is |
|---|---|
| `Crestron_CloudOps_Resume.pdf` / `.docx` / `.tex` / `.txt` | One-page resume (verified claims only) |
| `Complete_CloudOps_Skills_Handbook.pdf` | Modules 1–9: cloud, Azure, Terraform, Python, Linux/networking, CI/CD, monitoring, agentic AI, projects |
| `Azure_Telemetry_Project_Deep_Dive.pdf` | This project explained file by file, with interview answers |
| `Crestron_CloudOps_Interview_Preparation.pdf` | 204 interview questions with answers |
| `CloudOps_Skills_Readiness_Tracker.xlsx` | Skill-by-skill readiness tracker |
