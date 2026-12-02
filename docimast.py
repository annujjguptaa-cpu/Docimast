"""Docimast CLI entry point."""

from __future__ import annotations

import argparse
import sys


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="docimast",
        description="Docimast: automated Harbor 0.25.x feature-development task factory for pallets/click.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for cmd in ("run", "validate", "report", "reproduce"):
        subparsers.add_parser(cmd, help=f"Execute the '{cmd}' pipeline command.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the Docimast CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    print(f"docimast command '{args.command}' is not implemented yet.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
