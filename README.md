# Azure Telemetry CloudOps

A cloud operations MVP for an IoT device fleet: a Python telemetry simulator, rule-based incident
detection with severity levels, an approval-gated recovery workflow, a read-only AI incident
assistant (local Ollama model, with a rule-based fallback), Terraform for Azure, and GitHub Actions CI.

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
    DET -->|incidents.json| AI["AI incident assistant<br/>read-only"]
    AI -->|root causes + suggested actions| ENG["On-call engineer"]
    ENG -->|approves| ACT["Recovery actions<br/>allow-list, dry-run default"]
    ACT --> AUD[("Audit log")]
    AI -.->|local HTTP| OLL["Ollama model"]
    TF["Terraform"] -->|provisions| AZ["Azure resource group<br/>(+ optional Log Analytics)"]
    GHA["GitHub Actions"] -->|tests, lint, fmt, validate| REPO["This repository"]
```

| Component | File | What it does |
|---|---|---|
| Simulator | `src/cloudops/simulator.py` | Generates CPU, memory, temperature, network and packet-loss telemetry for a fleet across 4 sites, with injected faults. Seeded, so runs are reproducible. |
| Detector | `src/cloudops/detector.py` | Turns telemetry into incidents: offline devices, sustained high CPU/memory, overheating, network degradation. Groups mass outages into one critical incident. |
| Reports | `src/cloudops/reporting.py` | Writes a structured JSON incident report and prints an on-call table. |
| AI assistant | `src/cloudops/assistant.py` | Sends one incident at a time to a local Ollama model and returns probable root causes, investigation steps and recommended actions. |
| Recovery actions | `src/cloudops/actions.py` | A fixed allow-list of recovery actions. Each needs explicit human approval, runs as a dry-run by default and is written to an audit log. |
| CLI | `src/cloudops/cli.py` | `cloudops simulate / detect / analyse / remediate / actions / demo` |
| Terraform | `terraform/` | Azure provider, a resource group, an optional Log Analytics workspace, variables, outputs, dev/prod variable files. |
| CI | `.github/workflows/ci.yml` | Ruff lint, pytest on Python 3.11 and 3.12, a demo smoke test, `terraform fmt` and `terraform validate`. |

## Technology stack

Python 3.11+ (standard library plus `requests`), pytest, Ruff, Terraform with the `azurerm` 4.x
provider, Microsoft Azure, GitHub Actions, Ollama for local LLM inference.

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

What it creates: one resource group (free) and, only if `enable_log_analytics = true`, a Log
Analytics workspace with a daily ingestion cap.

**Cost.** A resource group has no charge. Log Analytics bills per GB ingested; the first 5 GB per
billing account per month and 31 days of retention are included in the price. The workspace is
off by default and capped at 0.1 GB/day if you enable it. Check the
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

## Tests

```bash
pytest -v              # 54 tests
ruff check . && ruff format --check .
```

The tests cover: simulator volume, ranges, reproducibility, fault injection and malformed input;
every detection rule including thresholds, the sustained-breach window, recovery, severity
ordering and mass-outage grouping; the allow-list, approval, dry-run and audit log; the assistant's
action filtering, fallback, confidence handling and every Ollama error path (with HTTP mocked); and
the CLI end to end.

## Security decisions

* No credentials in code or git: configuration comes from environment variables, `.env` and
  Terraform state are git-ignored, and the Azure subscription ID is read from `ARM_SUBSCRIPTION_ID`.
* CI has read-only repository permissions and never logs in to Azure.
* The AI model cannot act: suggestions are filtered against an allow-list, and execution needs a
  human `yes`, defaults to dry-run and is audited.
* Bad telemetry lines are skipped and counted, not allowed to crash detection.

## Project status

| Item | Status |
|---|---|
| Simulator, detection, reports, CLI | **Verified**: 54 tests pass; demo run shown above |
| Recovery approval flow and audit log | **Verified** by tests and a manual run |
| Assistant with mock provider | **Verified** |
| Assistant with a live Ollama model | **Pending**: HTTP calls tested with mocks; run `cloudops analyse --provider ollama` on a machine with Ollama |
| Terraform syntax | **Verified** with an HCL parser |
| `terraform fmt` / `validate` | **Pending** until the first GitHub Actions run |
| `terraform plan` / `apply` against Azure | **Pending**: needs `az login` on your machine |
| GitHub Actions run | **Pending** until pushed |

## Screenshots to capture

1. `cloudops detect` table for the `incident` scenario.
2. `cloudops detect` for `site-outage` showing one critical incident.
3. `cloudops analyse --provider ollama` output from a real model.
4. A `cloudops remediate` approval prompt and the audit log entry.
5. The green GitHub Actions run.
6. `terraform plan` output and the resource group in the Azure portal.

Save them in `docs/screenshots/` and link them here.

## Limitations

* Telemetry is simulated and processed from files; there is no live ingestion endpoint yet.
* Recovery actions are recorded, not sent to real devices.
* Detection rules are threshold-based; there is no anomaly detection or trend forecasting.
* Azure resources are minimal (resource group, optional workspace); telemetry is not yet shipped to
  Azure Monitor, so there are no KQL alert rules in Azure yet.

## Roadmap

1. Ship telemetry to Log Analytics (Data Collection Rule + Logs Ingestion API) and add KQL queries.
2. Create Azure Monitor alert rules and an action group with Terraform.
3. Remote Terraform state in Azure Storage, and a scheduled drift-detection workflow.
4. GitHub Actions OIDC login to Azure for `plan` on pull requests and gated `apply`.
5. PowerShell (Az module) versions of the operational scripts.
6. Give the assistant read-only tools (KQL queries, resource health) behind the same approval gate.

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
