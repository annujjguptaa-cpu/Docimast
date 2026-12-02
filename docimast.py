"""Docimast CLI entry point."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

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

    subparsers.add_parser("run", help="Execute the 'run' pipeline command.")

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

    subparsers.add_parser("report", help="Execute the 'report' pipeline command.")
    subparsers.add_parser("reproduce", help="Execute the 'reproduce' pipeline command.")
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


def main(argv: list[str] | None = None) -> int:
    """Run the Docimast CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(verbose=args.verbose)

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

    print(f"docimast command '{args.command}' is not implemented yet.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
