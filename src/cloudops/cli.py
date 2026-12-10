"""Command-line entry point: `cloudops <command>` or `python -m cloudops <command>`.

Commands follow the on-call workflow:
  simulate  -> generate fleet telemetry (JSONL), optionally upload to Azure
  upload    -> upload generated JSONL telemetry to Azure Log Analytics
  detect    -> turn telemetry into an incident report (JSON + table)
  analyse   -> ask the AI assistant for root causes (read-only)
  remediate -> run an allow-listed action after human approval
  demo      -> simulate + detect + analyse in one go
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .actions import RECOVERY_ACTIONS, ActionNotAllowedError, console_approver, run_action
from .assistant import IncidentAssistant, ProviderUnavailableError
from .azure_ingest import AzureIngestError, AzureLogsIngestor
from .config import AIConfig, AzureIngestConfig, ConfigError, Thresholds, data_dir
from .detector import IncidentDetector
from .logging_setup import configure_logging
from .reporting import build_report, load_incidents, render_table, write_report
from .simulator import SCENARIOS, SimulatorError, TelemetrySimulator, read_jsonl, write_jsonl

logger = logging.getLogger("cloudops")


def cmd_simulate(args: argparse.Namespace) -> int:
    simulator = TelemetrySimulator(
        device_count=args.devices,
        ticks=args.ticks,
        interval_seconds=args.interval,
        scenario=args.scenario,
        seed=args.seed,
    )
    if getattr(args, "upload", False):
        config = AzureIngestConfig.from_env()
        readings = list(simulator.generate())
        count = write_jsonl(readings, args.out)
        print(f"Generated {count} readings from {args.devices} devices -> {args.out}")
        result = AzureLogsIngestor(config).ingest(readings)
        print(
            f"Uploaded {result.records_sent} readings in {result.batches_sent} batch(es) "
            f"({result.bytes_compressed} bytes gzipped) -> {config.stream_name}"
        )
        return 0

    count = write_jsonl(simulator.generate(), args.out)
    print(f"Generated {count} readings from {args.devices} devices -> {args.out}")
    return 0


def cmd_upload(args: argparse.Namespace) -> int:
    config = AzureIngestConfig.from_env(batch_size=args.batch_size)
    readings, rejected = read_jsonl(args.input)
    if args.limit is not None:
        if args.limit < 1:
            raise ValueError("--limit must be >= 1")
        readings = readings[: args.limit]
    result = AzureLogsIngestor(config).ingest(readings, dry_run=args.dry_run)
    if args.dry_run:
        print(
            f"Dry run: validated {result.records_total} readings "
            f"({result.bytes_compressed} bytes gzipped) for {config.stream_name} "
            f"[rejected lines: {rejected}]"
        )
    else:
        print(
            f"Uploaded {result.records_sent} readings in {result.batches_sent} batch(es) "
            f"({result.bytes_compressed} bytes gzipped) -> {config.stream_name} "
            f"[rejected lines: {rejected}]"
        )
    return 0


def cmd_detect(args: argparse.Namespace) -> int:
    readings, rejected = read_jsonl(args.input)
    result = IncidentDetector(Thresholds.from_env()).detect(readings)
    report = build_report(result, source=str(args.input), rejected_lines=rejected)
    write_report(report, args.out)
    print(render_table(report))
    print(f"\nReport: {args.out}")
    # Exit code 2 when critical incidents exist, so CI or a scheduler can react.
    return 2 if report["severity_counts"]["critical"] and args.fail_on_critical else 0


def cmd_analyse(args: argparse.Namespace) -> int:
    incidents = load_incidents(args.incidents)
    if args.incident:
        incidents = [i for i in incidents if i.incident_id == args.incident]
        if not incidents:
            print(f"No incident with ID {args.incident}", file=sys.stderr)
            return 1
    incidents = incidents[: args.limit]
    config = AIConfig.from_env()
    if args.provider:
        config = AIConfig(
            args.provider, config.ollama_base_url, config.ollama_model, config.timeout_seconds
        )
    assistant = IncidentAssistant.from_config(config)
    analyses = []
    for incident in incidents:
        analysis = assistant.analyse(incident)
        analyses.append(analysis.to_dict())
        print(f"\n{incident.incident_id} [{incident.severity.value}] {incident.title}")
        print(
            f"  Analysed by: {analysis.provider} ({analysis.model}), "
            f"confidence {analysis.confidence}"
        )
        if analysis.note:
            print(f"  Note: {analysis.note}")
        print("  Probable root causes:")
        for cause in analysis.probable_root_causes:
            print(f"    - {cause}")
        print(
            "  Recommended actions (need human approval): "
            + (", ".join(analysis.recommended_actions) or "none")
        )
        if analysis.rejected_actions:
            print(f"  Ignored (not allow-listed): {', '.join(analysis.rejected_actions)}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(analyses, indent=2) + "\n", encoding="utf-8")
    print(f"\nAnalysis: {args.out}")
    return 0


def cmd_remediate(args: argparse.Namespace) -> int:
    incidents = {i.incident_id: i for i in load_incidents(args.incidents)}
    incident = incidents.get(args.incident)
    if incident is None:
        print(f"No incident with ID {args.incident}", file=sys.stderr)
        return 1
    record = run_action(
        incident,
        args.action,
        approver=console_approver,
        audit_log=args.audit_log,
        execute=args.execute,
    )
    print(json.dumps(record, indent=2))
    return 0 if record["approved"] else 3


def cmd_actions(_: argparse.Namespace) -> int:
    for action in RECOVERY_ACTIONS.values():
        print(f"{action.action_id:<28} risk={action.risk:<6} for {', '.join(action.applies_to)}")
        print(f"{'':<28} {action.description}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    base = args.data_dir
    telemetry, report = base / "telemetry.jsonl", base / "incidents.json"
    analysis = base / "analysis.json"
    ns = argparse.Namespace
    cmd_simulate(
        ns(
            devices=args.devices,
            ticks=10,
            interval=60,
            scenario=args.scenario,
            seed=args.seed,
            out=telemetry,
        )
    )
    print()
    cmd_detect(ns(input=telemetry, out=report, fail_on_critical=False))
    return cmd_analyse(
        ns(incidents=report, incident=None, limit=args.limit, provider=args.provider, out=analysis)
    )


def build_parser() -> argparse.ArgumentParser:
    default_dir = data_dir()
    parser = argparse.ArgumentParser(
        prog="cloudops", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--log-level", help="DEBUG, INFO, WARNING or ERROR")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("simulate", help="generate IoT telemetry")
    p.add_argument("--devices", type=int, default=100)
    p.add_argument("--ticks", type=int, default=10, help="reporting intervals to simulate")
    p.add_argument("--interval", type=int, default=60, help="seconds between readings")
    p.add_argument("--scenario", choices=SCENARIOS, default="incident")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out", type=Path, default=default_dir / "telemetry.jsonl")
    p.add_argument(
        "--upload",
        action="store_true",
        help="also upload generated telemetry to Azure Log Analytics",
    )
    p.set_defaults(func=cmd_simulate)

    p = sub.add_parser(
        "upload", aliases=["ingest"], help="upload telemetry JSONL to Azure Log Analytics"
    )
    p.add_argument("--input", type=Path, default=default_dir / "telemetry.jsonl")
    p.add_argument("--limit", type=int, help="upload at most N readings")
    p.add_argument("--batch-size", type=int, help="records per Ingestion API batch (1-5000)")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="validate configuration and payload without calling Azure",
    )
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("detect", help="detect incidents in telemetry")
    p.add_argument("--input", type=Path, default=default_dir / "telemetry.jsonl")
    p.add_argument("--out", type=Path, default=default_dir / "incidents.json")
    p.add_argument(
        "--fail-on-critical",
        action="store_true",
        help="exit with code 2 if any critical incident is found",
    )
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser("analyse", aliases=["analyze"], help="AI root-cause analysis (read-only)")
    p.add_argument("--incidents", type=Path, default=default_dir / "incidents.json")
    p.add_argument("--incident", help="analyse one incident ID only")
    p.add_argument("--limit", type=int, default=5, help="max incidents to analyse")
    p.add_argument("--provider", choices=["auto", "ollama", "mock"])
    p.add_argument("--out", type=Path, default=default_dir / "analysis.json")
    p.set_defaults(func=cmd_analyse)

    p = sub.add_parser("remediate", help="run an allow-listed action after approval")
    p.add_argument("--incidents", type=Path, default=default_dir / "incidents.json")
    p.add_argument("--incident", required=True)
    p.add_argument("--action", required=True, choices=sorted(RECOVERY_ACTIONS))
    p.add_argument("--execute", action="store_true", help="execute instead of dry-run")
    p.add_argument("--audit-log", type=Path, default=default_dir / "actions_audit.jsonl")
    p.set_defaults(func=cmd_remediate)

    p = sub.add_parser("actions", help="list allow-listed recovery actions")
    p.set_defaults(func=cmd_actions)

    p = sub.add_parser("demo", help="simulate, detect and analyse in one run")
    p.add_argument("--devices", type=int, default=100)
    p.add_argument("--scenario", choices=SCENARIOS, default="incident")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--limit", type=int, default=3)
    p.add_argument("--provider", choices=["auto", "ollama", "mock"])
    p.add_argument("--data-dir", type=Path, default=default_dir)
    p.set_defaults(func=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        configure_logging(args.log_level)
        return int(args.func(args))
    except (ConfigError, SimulatorError, ActionNotAllowedError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except ProviderUnavailableError as exc:
        print(f"AI provider error: {exc}", file=sys.stderr)
        return 4
    except AzureIngestError as exc:
        print(f"Azure ingestion error: {exc}", file=sys.stderr)
        return 5
    except BrokenPipeError:
        # Output was piped into a command that closed early (e.g. `| head`).
        sys.stderr.close()
        return 0
    except KeyboardInterrupt:
        print("\nCancelled", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
