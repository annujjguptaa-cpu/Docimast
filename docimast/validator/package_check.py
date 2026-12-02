"""Static structural validation of a Harbor task package."""

from __future__ import annotations

import json
import logging
import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

from docimast.validator.checks import CheckResult

logger = logging.getLogger(__name__)

DEFAULT_TARGET_CONFIG = Path(__file__).resolve().parents[2] / "config" / "target.yaml"
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_CANARY_RE = re.compile(r"^(<!--.*canary.*-->|#.*canary.*)$", re.IGNORECASE)


def _strip_canary(text: str) -> str:
    """Remove leading Harbor canary comments before checking instruction content."""
    lines = text.splitlines()
    idx = 0
    while idx < len(lines) and _CANARY_RE.match(lines[idx].strip()):
        idx += 1
    return "\n".join(lines[idx:]).strip()


def _load_target_base_commit(target_config_path: Path) -> str | None:
    """Read ``base_commit`` from ``config/target.yaml`` if available."""
    if not target_config_path.is_file():
        return None
    try:
        data = yaml.safe_load(target_config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if isinstance(data, dict):
        commit = data.get("base_commit")
        return str(commit) if commit is not None else None
    return None


def _validate_test_manifest(path: Path, label: str) -> tuple[list[str] | None, str | None]:
    """Validate that a JSON manifest exists and is a non-empty list of strings."""
    if not path.is_file():
        return None, f"Missing {label}: {path}"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"Invalid JSON in {label} ({path}): {exc}"
    if not isinstance(raw, list) or not raw:
        return None, f"{label} must be a non-empty JSON list: {path}"
    if not all(isinstance(item, str) and item.strip() for item in raw):
        return None, f"{label} must contain only non-empty strings: {path}"
    return raw, None


def check_package(
    task_dir: Path,
    target_config_path: Path | None = None,
) -> CheckResult:
    """Validate task package layout, manifests, instruction, Dockerfile, and base_commit.

    Returns ``CheckResult`` with ``reason_code`` ``BAD_PACKAGE`` or ``BAD_COMMIT`` on failure.
    """
    root = Path(task_dir).resolve()
    if not root.is_dir():
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details=f"Task directory does not exist: {root}",
        )

    instruction_path = root / "instruction.md"
    toml_path = root / "task.toml"
    env_dir = root / "environment"
    dockerfile_path = env_dir / "Dockerfile"
    solution_dir = root / "solution"
    tests_dir = root / "tests"

    required_dirs = [env_dir, solution_dir, tests_dir]
    missing_dirs = [d.name for d in required_dirs if not d.is_dir()]
    if missing_dirs:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details=f"Missing required task directories: {', '.join(missing_dirs)}",
        )

    if not instruction_path.is_file():
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details="Missing instruction.md",
        )
    if not _strip_canary(instruction_path.read_text(encoding="utf-8", errors="replace")):
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details="instruction.md is empty",
        )

    if not dockerfile_path.is_file() or not dockerfile_path.read_text(encoding="utf-8", errors="replace").strip():
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details="Missing or empty environment/Dockerfile",
        )

    has_solve = any((solution_dir / name).is_file() for name in ("solve.sh", "solve.bat"))
    if not has_solve:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details="Missing solution script (solution/solve.sh or solution/solve.bat)",
        )

    has_test_runner = any((tests_dir / name).is_file() for name in ("test.sh", "test.bat"))
    if not has_test_runner:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details="Missing test runner script (tests/test.sh or tests/test.bat)",
        )

    f2p_list, f2p_err = _validate_test_manifest(tests_dir / "fail_to_pass.json", "fail_to_pass.json")
    if f2p_err is not None or f2p_list is None:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details=f2p_err or "Invalid fail_to_pass.json",
        )

    p2p_list, p2p_err = _validate_test_manifest(tests_dir / "pass_to_pass.json", "pass_to_pass.json")
    if p2p_err is not None or p2p_list is None:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details=p2p_err or "Invalid pass_to_pass.json",
        )

    overlap = sorted(set(f2p_list) & set(p2p_list))
    if overlap:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details=f"fail_to_pass.json and pass_to_pass.json overlap: {overlap[:5]}",
        )

    if not toml_path.is_file():
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details="Missing task.toml",
        )

    try:
        raw_toml: dict[str, Any] = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details=f"Invalid or truncated task.toml: {exc}",
        )

    required_sections = ("metadata", "verifier", "environment")
    missing_sections = [sec for sec in required_sections if not isinstance(raw_toml.get(sec), dict)]
    if "schema_version" not in raw_toml and "version" not in raw_toml:
        missing_sections.append("schema_version")
    if missing_sections:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_PACKAGE",
            details=f"Incomplete task.toml; missing sections/fields: {', '.join(missing_sections)}",
        )

    metadata = raw_toml.get("metadata", {})
    base_commit = metadata.get("base_commit", raw_toml.get("base_commit"))
    if not isinstance(base_commit, str) or not _HEX40_RE.match(base_commit):
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_COMMIT",
            details=f"task.toml base_commit must be 40 hex characters; got {base_commit!r}",
        )

    cfg_path = Path(target_config_path) if target_config_path is not None else DEFAULT_TARGET_CONFIG
    expected_commit = _load_target_base_commit(cfg_path)
    if expected_commit is None:
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_COMMIT",
            details=f"Could not read target base_commit from {cfg_path}",
        )
    if base_commit.lower() != expected_commit.lower():
        return CheckResult(
            name="package_check",
            passed=False,
            reason_code="BAD_COMMIT",
            details=f"task.toml base_commit {base_commit} does not match target.yaml {expected_commit}",
        )

    logger.debug("package_check passed for %s", root)
    return CheckResult(
        name="package_check",
        passed=True,
        reason_code=None,
        details=f"Valid task package at base_commit {base_commit}",
    )
