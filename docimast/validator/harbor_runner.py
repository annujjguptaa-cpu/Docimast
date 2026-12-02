"""Subprocess wrapper around the Harbor 0.25.x CLI for task validation."""

from __future__ import annotations

import json
import logging
import math
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

_RESULTS_LINE_RE = re.compile(r"Results written to\s+(.+?)[\\/]result\.json\s*$")
_PYTEST_SUMMARY_RE = re.compile(r"^(PASSED|FAILED|ERROR)\s+(\S+)")


@dataclass
class HarborResult:
    """Structured result of a single ``harbor run`` invocation."""

    reward: float | None
    passed_tests: list[str] = field(default_factory=list)
    failed_tests: list[str] = field(default_factory=list)
    raw_output_path: Path = Path()
    duration: float = 0.0
    return_code: int | None = None
    trial_dir: Path | None = None


def _read_reward(verifier_dir: Path) -> float | None:
    """Read Harbor's reward file from a trial verifier directory."""
    reward_json = verifier_dir / "reward.json"
    if reward_json.is_file():
        try:
            payload = json.loads(reward_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(payload, dict):
            if "reward" in payload and isinstance(payload["reward"], (int, float)):
                val = float(payload["reward"])
                return val if math.isfinite(val) else None
            for value in payload.values():
                if isinstance(value, (int, float)):
                    val = float(value)
                    return val if math.isfinite(val) else None
            return None
        if isinstance(payload, (int, float)):
            val = float(payload)
            return val if math.isfinite(val) else None
        return None

    reward_txt = verifier_dir / "reward.txt"
    if reward_txt.is_file():
        try:
            text = reward_txt.read_text(encoding="utf-8").strip()
            if not text:
                return None
            val = float(text)
            return val if math.isfinite(val) else None
        except (OSError, ValueError):
            return None

    return None


def _classname_to_node_prefix(classname: str) -> str:
    """Convert pytest JUnit XML classname into a relative test file path."""
    parts = [part for part in classname.split(".") if part]
    if not parts:
        return ""
    return "/".join(parts) + ".py"


def _parse_junit_files(verifier_dir: Path) -> tuple[list[str], list[str]] | None:
    """Extract passed and failed test node IDs from JUnit XML reports if present."""
    xml_files = sorted(verifier_dir.glob("*.xml"))
    if not xml_files:
        return None

    passed: list[str] = []
    failed: list[str] = []
    parsed_any = False

    for xml_path in xml_files:
        try:
            tree = ET.parse(xml_path)
        except (ET.ParseError, OSError):
            continue
        parsed_any = True
        for tc in tree.getroot().findall(".//testcase"):
            classname = tc.attrib.get("classname", "")
            name = tc.attrib.get("name", "")
            prefix = _classname_to_node_prefix(classname)
            node_id = f"{prefix}::{name}" if prefix else name
            if tc.find("failure") is not None or tc.find("error") is not None:
                failed.append(node_id)
            elif tc.find("skipped") is not None:
                failed.append(node_id)
            else:
                passed.append(node_id)

    if not parsed_any:
        return None
    return passed, failed


def _normalize_stdout_node_id(raw_node: str) -> str:
    """Normalize pytest -rA node IDs (e.g. strip leading ../tests/ or /tests/)."""
    node = raw_node.strip()
    for prefix in ("../tests/", "/tests/"):
        if node.startswith(prefix):
            return node[len(prefix) :]
    return node


def _parse_test_stdout(stdout_path: Path) -> tuple[list[str], list[str]]:
    """Fallback parser extracting PASSED/FAILED/ERROR lines from pytest -rA output."""
    if not stdout_path.is_file():
        return [], []

    passed: list[str] = []
    failed: list[str] = []
    try:
        lines = stdout_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], []

    for line in lines:
        match = _PYTEST_SUMMARY_RE.match(line.strip())
        if not match:
            continue
        status, raw_node = match.groups()
        node_id = _normalize_stdout_node_id(raw_node)
        if status == "PASSED":
            if node_id not in passed:
                passed.append(node_id)
        else:
            if node_id not in failed:
                failed.append(node_id)

    return passed, failed


def _find_job_dir(out_dir: Path, stdout: str, before_dirs: set[Path]) -> Path | None:
    """Locate the job directory produced by a ``harbor run`` invocation."""
    for line in stdout.splitlines():
        match = _RESULTS_LINE_RE.search(line.strip())
        if match:
            candidate = Path(match.group(1))
            if not candidate.is_absolute():
                candidate = (Path.cwd() / candidate).resolve()
            if candidate.is_dir():
                return candidate

    after_dirs = {p.resolve() for p in out_dir.iterdir() if p.is_dir()} if out_dir.is_dir() else set()
    new_dirs = sorted(after_dirs - before_dirs, key=lambda p: p.stat().st_mtime, reverse=True)
    if new_dirs:
        return new_dirs[0]

    existing = sorted(after_dirs, key=lambda p: p.stat().st_mtime, reverse=True)
    return existing[0] if existing else None


def _find_trial_dir(job_dir: Path) -> Path | None:
    """Locate the single trial directory within a Harbor job directory."""
    if not job_dir.is_dir():
        return None
    for child in sorted(job_dir.iterdir()):
        if child.is_dir() and ((child / "verifier").is_dir() or (child / "result.json").is_file()):
            return child
    return None


def _check_trial_exception(trial_dir: Path) -> bool:
    """Return True if Harbor recorded a trial-level exception in result.json."""
    result_path = trial_dir / "result.json"
    if not result_path.is_file():
        return False
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return data.get("exception_info") is not None


def run_harbor(
    task_dir: Path,
    agent: str,
    out_dir: Path,
    timeout: float = 600.0,
) -> HarborResult:
    """Execute Harbor on ``task_dir`` with ``agent`` and parse the resulting reward and tests.

    Runs ``harbor run -p <task_dir> -a <agent> -k 1 -o <out_dir> --no-delete -y``
    via ``subprocess.run(..., shell=False)``. Returns ``reward=None`` on crash/timeout
    or missing reward output (indicating ``ENV_CRASH``).
    """
    resolved_task = Path(task_dir).resolve()
    resolved_out = Path(out_dir).resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)

    before_dirs = {p.resolve() for p in resolved_out.iterdir() if p.is_dir()}
    raw_output_path = resolved_out / f"harbor_{agent}.log"

    cmd = [
        "harbor",
        "run",
        "-p",
        str(resolved_task),
        "-a",
        agent,
        "-k",
        "1",
        "-o",
        str(resolved_out),
        "--no-delete",
        "-y",
    ]
    logger.info("Running Harbor: %s", " ".join(cmd))
    start = time.monotonic()

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        duration = time.monotonic() - start
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        raw_output_path.write_text(
            f"COMMAND: {' '.join(cmd)}\nRETURN_CODE: {proc.returncode}\n\n"
            f"=== STDOUT ===\n{stdout}\n\n=== STDERR ===\n{stderr}\n",
            encoding="utf-8",
        )
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - start
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        raw_output_path.write_text(
            f"COMMAND: {' '.join(cmd)}\nTIMEOUT after {timeout}s\n\n"
            f"=== STDOUT ===\n{stdout}\n\n=== STDERR ===\n{stderr}\n",
            encoding="utf-8",
        )
        logger.error("Harbor timed out after %.1fs for agent=%s", duration, agent)
        return HarborResult(
            reward=None,
            passed_tests=[],
            failed_tests=[],
            raw_output_path=raw_output_path,
            duration=duration,
            return_code=None,
            trial_dir=None,
        )
    except OSError as exc:
        duration = time.monotonic() - start
        raw_output_path.write_text(
            f"COMMAND: {' '.join(cmd)}\nOS_ERROR: {exc}\n",
            encoding="utf-8",
        )
        logger.error("Failed to launch Harbor for agent=%s: %s", agent, exc)
        return HarborResult(
            reward=None,
            passed_tests=[],
            failed_tests=[],
            raw_output_path=raw_output_path,
            duration=duration,
            return_code=None,
            trial_dir=None,
        )

    job_dir = _find_job_dir(resolved_out, stdout, before_dirs)
    trial_dir = _find_trial_dir(job_dir) if job_dir is not None else None
    if trial_dir is None:
        logger.error("Could not locate Harbor trial directory under %s", resolved_out)
        return HarborResult(
            reward=None,
            passed_tests=[],
            failed_tests=[],
            raw_output_path=raw_output_path,
            duration=duration,
            return_code=proc.returncode,
            trial_dir=None,
        )

    if _check_trial_exception(trial_dir):
        logger.error("Harbor trial recorded an exception in %s", trial_dir)
        return HarborResult(
            reward=None,
            passed_tests=[],
            failed_tests=[],
            raw_output_path=raw_output_path,
            duration=duration,
            return_code=proc.returncode,
            trial_dir=trial_dir,
        )

    verifier_dir = trial_dir / "verifier"
    reward = _read_reward(verifier_dir) if verifier_dir.is_dir() else None
    parsed = _parse_junit_files(verifier_dir) if verifier_dir.is_dir() else None
    if parsed is not None:
        passed_tests, failed_tests = parsed
    else:
        passed_tests, failed_tests = _parse_test_stdout(verifier_dir / "test-stdout.txt")

    if proc.returncode != 0 and reward is None:
        logger.error("Harbor failed (rc=%s) without reward in %s", proc.returncode, trial_dir)

    return HarborResult(
        reward=reward,
        passed_tests=passed_tests,
        failed_tests=failed_tests,
        raw_output_path=raw_output_path,
        duration=duration,
        return_code=proc.returncode,
        trial_dir=trial_dir,
    )
