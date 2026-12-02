"""End-to-end Harbor validation orchestrator for Docimast task packages."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from docimast.validator.checks import (
    CheckResult,
    HarborRunner,
    nop_check,
    oracle_check,
    regression_integrity,
    repeatability,
)
from docimast.validator.harbor_runner import HarborResult, run_harbor
from docimast.validator.package_check import check_package

logger = logging.getLogger(__name__)

DEFAULT_RUNS_DIR = Path(__file__).resolve().parents[2] / "runs" / "validate"


@dataclass
class ValidationReport:
    """Full validation report returned by ``validate_task`` and saved as ``validation.json``."""

    task_dir: str
    accepted: bool
    reason_code: str | None
    checks: list[CheckResult] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    raw_logs: list[str] = field(default_factory=list)
    runs: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report to a JSON-compatible dictionary."""
        return {
            "task_dir": self.task_dir,
            "accepted": self.accepted,
            "reason_code": self.reason_code,
            "checks": [asdict(c) for c in self.checks],
            "timings": self.timings,
            "raw_logs": self.raw_logs,
            "runs": self.runs,
        }

    def save(self, path: Path) -> Path:
        """Write ``validation.json`` to ``path`` and return it."""
        path.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        return path


def _serialize_run(result: HarborResult) -> dict[str, Any]:
    """Convert a ``HarborResult`` into a JSON-serializable summary dict."""
    return {
        "reward": result.reward,
        "passed_tests": result.passed_tests,
        "failed_tests": result.failed_tests,
        "duration": round(result.duration, 3),
        "return_code": result.return_code,
        "raw_output_path": str(result.raw_output_path),
        "trial_dir": str(result.trial_dir) if result.trial_dir is not None else None,
    }


def validate_task(
    task_dir: Path,
    out_dir: Path | None = None,
    target_config_path: Path | None = None,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
) -> ValidationReport:
    """Run all validation checks in order, stopping at the first failure."""
    resolved_task = Path(task_dir).resolve()
    if out_dir is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        work_dir = (DEFAULT_RUNS_DIR / f"{resolved_task.name}_{stamp}").resolve()
    else:
        work_dir = Path(out_dir).resolve()

    checks: list[CheckResult] = []
    timings: dict[str, float] = {}
    raw_logs: list[str] = []
    captured_runs: dict[str, list[HarborResult]] = {"nop": [], "oracle": []}

    def _capturing_runner(t_dir: Path, agent: str, r_out: Path, r_timeout: float) -> HarborResult:
        res = runner(t_dir, agent, r_out, r_timeout)
        captured_runs.setdefault(agent, []).append(res)
        if res.raw_output_path:
            raw_logs.append(str(res.raw_output_path))
        if res.trial_dir is not None:
            test_stdout = res.trial_dir / "verifier" / "test-stdout.txt"
            if test_stdout.is_file():
                raw_logs.append(str(test_stdout))
        return res

    def _build_report(accepted: bool, reason_code: str | None) -> ValidationReport:
        return ValidationReport(
            task_dir=str(resolved_task),
            accepted=accepted,
            reason_code=reason_code,
            checks=checks,
            timings=timings,
            raw_logs=raw_logs,
            runs={
                agent: [_serialize_run(r) for r in items]
                for agent, items in captured_runs.items()
            },
        )

    total_start = time.monotonic()

    # 1. Static package and base_commit check
    t0 = time.monotonic()
    pkg_res = check_package(resolved_task, target_config_path=target_config_path)
    timings["package_check"] = round(time.monotonic() - t0, 3)
    checks.append(pkg_res)
    if not pkg_res.passed:
        timings["total"] = round(time.monotonic() - total_start, 3)
        return _build_report(False, pkg_res.reason_code)

    work_dir.mkdir(parents=True, exist_ok=True)

    # 2. First nop check
    t0 = time.monotonic()
    nop_1 = _capturing_runner(resolved_task, "nop", work_dir / "nop_1", timeout)
    nop_res = nop_check(resolved_task, work_dir / "nop_1", timeout, runner=_capturing_runner, result=nop_1)
    timings["nop_check"] = round(time.monotonic() - t0, 3)
    checks.append(nop_res)
    if not nop_res.passed:
        timings["total"] = round(time.monotonic() - total_start, 3)
        return _build_report(False, nop_res.reason_code)

    # 3. Repeatability (3x nop reusing nop_1 + 3x oracle)
    t0 = time.monotonic()
    rep_res = repeatability(
        resolved_task,
        work_dir,
        timeout,
        runner=_capturing_runner,
        repeats=3,
        initial_nop=nop_1,
    )
    timings["repeatability"] = round(time.monotonic() - t0, 3)
    checks.append(rep_res)
    if not rep_res.passed:
        timings["total"] = round(time.monotonic() - total_start, 3)
        return _build_report(False, rep_res.reason_code)

    oracle_1 = captured_runs["oracle"][0]

    # 4. Regression integrity across both nop and oracle
    t0 = time.monotonic()
    reg_res = regression_integrity(
        resolved_task,
        work_dir,
        timeout,
        runner=_capturing_runner,
        nop_result=nop_1,
        oracle_result=oracle_1,
    )
    timings["regression_integrity"] = round(time.monotonic() - t0, 3)
    checks.append(reg_res)
    if not reg_res.passed:
        timings["total"] = round(time.monotonic() - total_start, 3)
        return _build_report(False, reg_res.reason_code)

    # 5. Oracle check (reward == 1.0)
    t0 = time.monotonic()
    ora_res = oracle_check(
        resolved_task,
        work_dir / "oracle_1",
        timeout,
        runner=_capturing_runner,
        result=oracle_1,
    )
    timings["oracle_check"] = round(time.monotonic() - t0, 3)
    checks.append(ora_res)
    if not ora_res.passed:
        timings["total"] = round(time.monotonic() - total_start, 3)
        return _build_report(False, ora_res.reason_code)

    timings["total"] = round(time.monotonic() - total_start, 3)
    return _build_report(True, None)
