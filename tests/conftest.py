"""Pytest configuration for Docimast unit tests."""

from __future__ import annotations

# Fixture task packages under tests/fixtures/ are Harbor task inputs, not host unit tests.
collect_ignore = ["fixtures"]
