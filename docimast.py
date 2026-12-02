"""Docimast CLI entry point."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from docimast.pipeline import run_pipeline
from docimast.report import generate_report, reproduce_run
from docimast.validator.validate import ValidationReport, validate_task


def _configure_logging(verbose: bool = False) -> None:
    """Configure root logger for CLI execution."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="docimast",
        description="Docimast: automated Harbor 0.25.x feature-development task factory for pallets/click.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run the full task generation and validation pipeline.")
    run_parser.add_argument("--count", type=int, default=5, help="Target number of accepted tasks (default: 5).")
    run_parser.add_argument(
        "--max-attempts",
        type=int,
        default=None,
        help="Maximum total attempts before stopping (default: count * 5).",
    )
    run_parser.add_argument("--seed", type=int, default=None, help="Optional integer seed for area rotation.")
    run_parser.add_argument(
        "--resume",
        type=Path,
        default=None,
        help="Resume an existing run directory (e.g. runs/run_20261202_183000).",
    )
    run_parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="Per-run Harbor timeout in seconds (default: 600).",
    )

    validate_parser = subparsers.add_parser("validate", help="Validate a Harbor task package.")
    validate_parser.add_argument("task_dir", type=Path, help="Path to the task package directory.")
    validate_parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Optional directory for raw Harbor job outputs (defaults under runs/validate/).",
    )
    validate_parser.add_argument(
        "--target-config",
        type=Path,
        default=None,
        help="Optional path to target.yaml (defaults to config/target.yaml).",
    )
    validate_parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="Per-run Harbor timeout in seconds (default: 600).",
    )

    report_parser = subparsers.add_parser("report", help="Generate report.md and summary.json for a run.")
    report_parser.add_argument("run_dir", type=Path, help="Path to run directory (e.g. runs/run_...).")

    repro_parser = subparsers.add_parser("reproduce", help="Re-run nop and oracle for accepted tasks in a run.")
    repro_parser.add_argument("run_dir", type=Path, help="Path to run directory (e.g. runs/run_...).")
    repro_parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="Per-run Harbor timeout in seconds (default: 600).",
    )
    return parser


def _print_validation_report(report: ValidationReport, validation_json_path: Path) -> None:
    """Print a human-readable summary of a ValidationReport."""
    verdict = "ACCEPTED" if report.accepted else f"REJECTED ({report.reason_code})"
    print(f"Task: {report.task_dir}")
    print(f"Verdict: {verdict}")
    print("Checks:")
    for check in report.checks:
        status = "PASS" if check.passed else f"FAIL [{check.reason_code}]"
        elapsed = report.timings.get(check.name)
        timing_str = f" ({elapsed:.2f}s)" if elapsed is not None else ""
        print(f"  - {check.name}: {status}{timing_str} — {check.details}")
    for agent, entries in report.runs.items():
        rewards = [entry["reward"] for entry in entries]
        print(f"Runs ({agent}): count={len(entries)} rewards={rewards}")
    if report.mutation is not None:
        m = report.mutation
        print(
            f"Mutation: killed={m['killed']}/{m['total']} survived={m['survived']} "
            f"score={m['mutation_score']:.2f} (threshold={m['threshold']:.2f})"
        )
    if "total" in report.timings:
        print(f"Total duration: {report.timings['total']:.2f}s")
    print(f"Saved: {validation_json_path}")


def _print_run_summary(summary: dict[str, object]) -> None:
    """Print a concise summary of a pipeline run."""
    run_dir = summary.get("run_dir") or summary.get("run_id")
    print(f"Run: {run_dir}")
    print(
        f"Status: {summary.get('status')} | "
        f"attempts={summary.get('attempts')} "
        f"accepted={summary.get('accepted')} "
        f"rejected={summary.get('rejected')}"
    )
    reasons = summary.get("rejection_reasons") or {}
    if reasons:
        print(f"Rejection reasons: {reasons}")
    tasks = summary.get("tasks") or []
    for item in tasks:
        if isinstance(item, dict):
            print(
                f"  - {item.get('task_id')} [{item.get('area')}/{item.get('kind')}]: "
                f"nop={item.get('nop_reward')} oracle={item.get('oracle_reward')} "
                f"mutation={item.get('mutation_score')} files={item.get('files_touched')} "
                f"lines+={item.get('lines_added')} time={item.get('wall_time')}s"
            )
    copied = summary.get("copied_tasks") or []
    if copied:
        print(f"Copied accepted tasks: {copied}")


def main(argv: list[str] | None = None) -> int:
    """Run the Docimast CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(verbose=args.verbose)

    if args.command == "run":
        summary = run_pipeline(
            count=args.count,
            max_attempts=args.max_attempts,
            seed=args.seed,
            resume_dir=args.resume,
            harbor_timeout=args.timeout,
        )
        _print_run_summary(summary)
        return 0 if int(summary.get("accepted", 0)) >= args.count else 1

    if args.command == "validate":
        task_dir = args.task_dir.resolve()
        report = validate_task(
            task_dir=task_dir,
            out_dir=args.out_dir,
            target_config_path=args.target_config,
            timeout=args.timeout,
        )
        validation_json_path = task_dir / "validation.json"
        if task_dir.is_dir():
            report.save(validation_json_path)
        _print_validation_report(report, validation_json_path)
        return 0 if report.accepted else 1

    if args.command == "report":
        summary = generate_report(args.run_dir)
        summary["run_dir"] = str(args.run_dir.resolve())
        _print_run_summary(summary)
        print(f"Saved: {args.run_dir.resolve() / 'report.md'}")
        print(f"Saved: {args.run_dir.resolve() / 'summary.json'}")
        return 0

    if args.command == "reproduce":
        repro = reproduce_run(args.run_dir, timeout=args.timeout)
        print(f"Reproduce run: {args.run_dir.resolve()}")
        for row in repro["results"]:
            print(
                f"  - {row['task_id']}: {row['status']} "
                f"(recorded nop={row['recorded_nop']}/oracle={row['recorded_oracle']}, "
                f"rerun nop={row['rerun_nop']}/oracle={row['rerun_oracle']})"
            )
        if not repro["results"]:
            print("No accepted tasks found to reproduce.")
            return 1
        return 0 if repro["all_matched"] else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
