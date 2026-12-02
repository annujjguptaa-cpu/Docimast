"""Individual validation checks for Harbor task packages."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from docimast.validator.harbor_runner import HarborResult, run_harbor

logger = logging.getLogger(__name__)

HarborRunner = Callable[[Path, str, Path, float], HarborResult]


@dataclass
class CheckResult:
    """Outcome of a single validator check."""

    name: str
    passed: bool
    reason_code: str | None
    details: str


def _load_test_lists(task_dir: Path) -> tuple[list[str], list[str]]:
    """Load fail_to_pass and pass_to_pass test node lists from ``task_dir/tests``."""
    tests_dir = Path(task_dir) / "tests"
    f2p = json.loads((tests_dir / "fail_to_pass.json").read_text(encoding="utf-8"))
    p2p = json.loads((tests_dir / "pass_to_pass.json").read_text(encoding="utf-8"))
    return list(f2p), list(p2p)


def _signature(result: HarborResult) -> tuple[float | None, tuple[str, ...], tuple[str, ...]]:
    """Canonical comparable signature for repeatability checks."""
    return (
        result.reward,
        tuple(sorted(result.passed_tests)),
        tuple(sorted(result.failed_tests)),
    )


def nop_check(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    result: HarborResult | None = None,
) -> CheckResult:
    """Verify nop gives reward 0.0, every fail_to_pass test fails, and every pass_to_pass passes."""
    res = result if result is not None else runner(task_dir, "nop", out_dir, timeout)
    if res.reward is None:
        return CheckResult(
            name="nop_check",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor nop run crashed or produced no reward (log: {res.raw_output_path})",
        )

    f2p, p2p = _load_test_lists(task_dir)
    passed_set = set(res.passed_tests)
    failed_set = set(res.failed_tests)

    unexpected_f2p_pass = [t for t in f2p if t in passed_set or t not in failed_set]
    unexpected_p2p_fail = [t for t in p2p if t in failed_set or t not in passed_set]

    if res.reward != 0.0 or unexpected_f2p_pass or unexpected_p2p_fail:
        problems: list[str] = []
        if res.reward != 0.0:
            problems.append(f"reward={res.reward} (expected 0.0)")
        if unexpected_f2p_pass:
            problems.append(
                f"fail_to_pass tests did not fail ({len(unexpected_f2p_pass)}): {unexpected_f2p_pass[:3]}"
            )
        if unexpected_p2p_fail:
            problems.append(
                f"pass_to_pass tests did not pass ({len(unexpected_p2p_fail)}): {unexpected_p2p_fail[:3]}"
            )
        return CheckResult(
            name="nop_check",
            passed=False,
            reason_code="NOP_NOT_ZERO",
            details="; ".join(problems),
        )

    return CheckResult(
        name="nop_check",
        passed=True,
        reason_code=None,
        details=f"nop reward=0.0; {len(f2p)} feature tests failed, {len(p2p)} regression tests passed",
    )


def oracle_check(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    result: HarborResult | None = None,
) -> CheckResult:
    """Verify oracle achieves reward 1.0 with zero failed tests."""
    res = result if result is not None else runner(task_dir, "oracle", out_dir, timeout)
    if res.reward is None:
        return CheckResult(
            name="oracle_check",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor oracle run crashed or produced no reward (log: {res.raw_output_path})",
        )

    if res.reward != 1.0 or res.failed_tests:
        return CheckResult(
            name="oracle_check",
            passed=False,
            reason_code="ORACLE_NOT_ONE",
            details=(
                f"oracle reward={res.reward} (expected 1.0), "
                f"failed_tests={res.failed_tests[:5]}"
            ),
        )

    return CheckResult(
        name="oracle_check",
        passed=True,
        reason_code=None,
        details=f"oracle reward=1.0; {len(res.passed_tests)} tests passed",
    )


def regression_integrity(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    nop_result: HarborResult | None = None,
    oracle_result: HarborResult | None = None,
) -> CheckResult:
    """Verify every pass_to_pass test passes under BOTH nop and oracle."""
    nop_res = nop_result if nop_result is not None else runner(task_dir, "nop", out_dir / "nop", timeout)
    if nop_res.reward is None:
        return CheckResult(
            name="regression_integrity",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor nop run crashed (log: {nop_res.raw_output_path})",
        )

    oracle_res = oracle_result if oracle_result is not None else runner(task_dir, "oracle", out_dir / "oracle", timeout)
    if oracle_res.reward is None:
        return CheckResult(
            name="regression_integrity",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor oracle run crashed (log: {oracle_res.raw_output_path})",
        )

    _, p2p = _load_test_lists(task_dir)

    nop_passed, nop_failed = set(nop_res.passed_tests), set(nop_res.failed_tests)
    ora_passed, ora_failed = set(oracle_res.passed_tests), set(oracle_res.failed_tests)

    nop_bad = [t for t in p2p if t in nop_failed or t not in nop_passed]
    ora_bad = [t for t in p2p if t in ora_failed or t not in ora_passed]

    if nop_bad or ora_bad:
        parts: list[str] = []
        if nop_bad:
            parts.append(f"nop failed/missing ({len(nop_bad)}): {nop_bad[:3]}")
        if ora_bad:
            parts.append(f"oracle failed/missing ({len(ora_bad)}): {ora_bad[:3]}")
        return CheckResult(
            name="regression_integrity",
            passed=False,
            reason_code="REGRESSION",
            details="; ".join(parts),
        )

    return CheckResult(
        name="regression_integrity",
        passed=True,
        reason_code=None,
        details=f"All {len(p2p)} pass_to_pass tests passed under both nop and oracle",
    )


def repeatability(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    repeats: int = 3,
    initial_nop: HarborResult | None = None,
    initial_oracle: HarborResult | None = None,
) -> CheckResult:
    """Run nop and oracle ``repeats`` times each and verify identical rewards and test outcomes."""
    nop_runs: list[HarborResult] = []
    oracle_runs: list[HarborResult] = []

    if initial_nop is not None:
        nop_runs.append(initial_nop)
    for idx in range(len(nop_runs) + 1, repeats + 1):
        nop_runs.append(runner(task_dir, "nop", out_dir / f"nop_{idx}", timeout))

    for idx, res in enumerate(nop_runs, start=1):
        if res.reward is None:
            return CheckResult(
                name="repeatability",
                passed=False,
                reason_code="ENV_CRASH",
                details=f"Harbor nop run #{idx} crashed (log: {res.raw_output_path})",
            )

    if initial_oracle is not None:
        oracle_runs.append(initial_oracle)
    for idx in range(len(oracle_runs) + 1, repeats + 1):
        oracle_runs.append(runner(task_dir, "oracle", out_dir / f"oracle_{idx}", timeout))

    for idx, res in enumerate(oracle_runs, start=1):
        if res.reward is None:
            return CheckResult(
                name="repeatability",
                passed=False,
                reason_code="ENV_CRASH",
                details=f"Harbor oracle run #{idx} crashed (log: {res.raw_output_path})",
            )

    nop_sigs = {_signature(r) for r in nop_runs}
    oracle_sigs = {_signature(r) for r in oracle_runs}

    if len(nop_sigs) > 1 or len(oracle_sigs) > 1:
        parts: list[str] = []
        if len(nop_sigs) > 1:
            rewards = [r.reward for r in nop_runs]
            parts.append(f"nop results differed across {repeats} runs (rewards={rewards})")
        if len(oracle_sigs) > 1:
            rewards = [r.reward for r in oracle_runs]
            parts.append(f"oracle results differed across {repeats} runs (rewards={rewards})")
        return CheckResult(
            name="repeatability",
            passed=False,
            reason_code="NOT_REPEATABLE",
            details="; ".join(parts),
        )

    return CheckResult(
        name="repeatability",
        passed=True,
        reason_code=None,
        details=(
            f"Identical results across {repeats} nop runs (reward={nop_runs[0].reward}) "
            f"and {repeats} oracle runs (reward={oracle_runs[0].reward})"
        ),
    )
