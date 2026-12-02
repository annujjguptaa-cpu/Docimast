"""End-to-end Harbor validation orchestrator for Docimast task packages."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from docimast.validator.checks import (
    CheckResult,
    HarborRunner,
    ScenarioRunner,
    _default_scenario_runner,
    isolation_check,
    leakage_check,
    nop_check,
    oracle_check,
    regression_integrity,
    repeatability,
    size_and_realism_check,
    wrong_solution_check,
)
from docimast.mutation.engine import MutantRunner, MutationReport, _default_mutant_runner, run_mutation_check
from docimast.validator.harbor_runner import HarborResult, run_harbor
from docimast.validator.package_check import check_package

logger = logging.getLogger(__name__)

DEFAULT_RUNS_DIR = Path(__file__).resolve().parents[2] / "runs" / "validate"
DEFAULT_VALIDATOR_CONFIG = Path(__file__).resolve().parents[2] / "config" / "validator.yaml"


@dataclass
class ValidationConfig:
    """Feature flags and thresholds controlling ``validate_task`` (all checks on by default)."""

    enable_package_check: bool = True
    enable_leakage_check: bool = True
    enable_size_and_realism_check: bool = True
    enable_isolation_check: bool = True
    enable_nop_check: bool = True
    enable_oracle_check: bool = True
    enable_regression_integrity: bool = True
    enable_wrong_solution_check: bool = True
    enable_repeatability_check: bool = True
    enable_mutation_check: bool = True

    leakage_similarity_threshold: float = 0.5
    min_patch_files: int = 1
    max_patch_files: int = 5
    min_patch_added_lines: int = 15
    max_patch_added_lines: int = 300
    min_instruction_words: int = 120
    max_instruction_words: int = 800
    max_mutants: int = 20
    mutation_score_threshold: float = 0.6
    repeatability_runs: int = 3

    @classmethod
    def from_yaml(cls, path: Path | None = None) -> "ValidationConfig":
        """Load validator configuration from YAML, falling back to defaults when absent."""
        cfg_path = path if path is not None else DEFAULT_VALIDATOR_CONFIG
        if not cfg_path.is_file():
            return cls()
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return cls()
        defaults = cls()
        kwargs: dict[str, Any] = {}
        for field_name in defaults.__dataclass_fields__:
            if field_name in raw:
                kwargs[field_name] = raw[field_name]
        return cls(**kwargs)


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
    mutation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report to a JSON-compatible dictionary."""
        payload: dict[str, Any] = {
            "task_dir": self.task_dir,
            "accepted": self.accepted,
            "reason_code": self.reason_code,
            "checks": [asdict(c) for c in self.checks],
            "timings": self.timings,
            "raw_logs": self.raw_logs,
            "runs": self.runs,
        }
        if self.mutation is not None:
            payload["mutation"] = self.mutation
        return payload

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
    config: ValidationConfig | None = None,
    scenario_runner: ScenarioRunner = _default_scenario_runner,
    mutant_runner: MutantRunner = _default_mutant_runner,
    run_isolation_docker: bool = True,
) -> ValidationReport:
    """Run all enabled validation checks in cheap-first order, stopping at the first failure."""
    cfg = config if config is not None else ValidationConfig.from_yaml()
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
    mutation_summary: dict[str, Any] | None = None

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
            mutation=mutation_summary,
        )

    total_start = time.monotonic()

    # 1. Static package and base_commit check
    if cfg.enable_package_check:
        t0 = time.monotonic()
        pkg_res = check_package(resolved_task, target_config_path=target_config_path)
        timings[pkg_res.name] = round(time.monotonic() - t0, 3)
        checks.append(pkg_res)
        if not pkg_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, pkg_res.reason_code)

    # 2. Instruction leakage check
    if cfg.enable_leakage_check:
        t0 = time.monotonic()
        leak_res = leakage_check(resolved_task, similarity_threshold=cfg.leakage_similarity_threshold)
        timings[leak_res.name] = round(time.monotonic() - t0, 3)
        checks.append(leak_res)
        if not leak_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, leak_res.reason_code)

    # 3. Size & realism check
    if cfg.enable_size_and_realism_check:
        t0 = time.monotonic()
        size_res = size_and_realism_check(
            resolved_task,
            min_files=cfg.min_patch_files,
            max_files=cfg.max_patch_files,
            min_added_lines=cfg.min_patch_added_lines,
            max_added_lines=cfg.max_patch_added_lines,
            min_words=cfg.min_instruction_words,
            max_words=cfg.max_instruction_words,
        )
        timings[size_res.name] = round(time.monotonic() - t0, 3)
        checks.append(size_res)
        if not size_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, size_res.reason_code)

    work_dir.mkdir(parents=True, exist_ok=True)

    # 4. Test isolation check (AST + Docker --network none)
    if cfg.enable_isolation_check:
        t0 = time.monotonic()
        iso_res = isolation_check(
            resolved_task,
            work_dir / "isolation",
            docker_runner=scenario_runner,
            run_docker=run_isolation_docker,
        )
        timings[iso_res.name] = round(time.monotonic() - t0, 3)
        checks.append(iso_res)
        if not iso_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, iso_res.reason_code)

    # 5. First nop run via Harbor
    nop_1: HarborResult | None = None
    if cfg.enable_nop_check or cfg.enable_regression_integrity or cfg.enable_repeatability_check:
        t0 = time.monotonic()
        nop_1 = _capturing_runner(resolved_task, "nop", work_dir / "nop_1", timeout)
        if cfg.enable_nop_check:
            nop_res = nop_check(resolved_task, work_dir / "nop_1", timeout, runner=_capturing_runner, result=nop_1)
            timings[nop_res.name] = round(time.monotonic() - t0, 3)
            checks.append(nop_res)
            if not nop_res.passed:
                timings["total"] = round(time.monotonic() - total_start, 3)
                return _build_report(False, nop_res.reason_code)

    # 6. First oracle run via Harbor
    oracle_1: HarborResult | None = None
    if cfg.enable_oracle_check or cfg.enable_regression_integrity or cfg.enable_repeatability_check:
        t0 = time.monotonic()
        oracle_1 = _capturing_runner(resolved_task, "oracle", work_dir / "oracle_1", timeout)
        if cfg.enable_oracle_check:
            ora_res = oracle_check(resolved_task, work_dir / "oracle_1", timeout, runner=_capturing_runner, result=oracle_1)
            timings[ora_res.name] = round(time.monotonic() - t0, 3)
            checks.append(ora_res)
            if not ora_res.passed:
                timings["total"] = round(time.monotonic() - total_start, 3)
                return _build_report(False, ora_res.reason_code)

    # 7. Regression integrity across both nop and oracle
    if cfg.enable_regression_integrity:
        t0 = time.monotonic()
        reg_res = regression_integrity(
            resolved_task,
            work_dir,
            timeout,
            runner=_capturing_runner,
            nop_result=nop_1,
            oracle_result=oracle_1,
        )
        timings[reg_res.name] = round(time.monotonic() - t0, 3)
        checks.append(reg_res)
        if not reg_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, reg_res.reason_code)

    # 8. Wrong-solution check (empty patch + stubs for every changed function)
    if cfg.enable_wrong_solution_check:
        t0 = time.monotonic()
        ws_res = wrong_solution_check(
            resolved_task,
            work_dir / "wrong_solution",
            docker_runner=scenario_runner,
        )
        timings[ws_res.name] = round(time.monotonic() - t0, 3)
        checks.append(ws_res)
        if not ws_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, ws_res.reason_code)

    # 9. Repeatability (reuses nop_1 and oracle_1)
    if cfg.enable_repeatability_check:
        t0 = time.monotonic()
        rep_res = repeatability(
            resolved_task,
            work_dir,
            timeout,
            runner=_capturing_runner,
            repeats=cfg.repeatability_runs,
            initial_nop=nop_1,
            initial_oracle=oracle_1,
        )
        timings[rep_res.name] = round(time.monotonic() - t0, 3)
        checks.append(rep_res)
        if not rep_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, rep_res.reason_code)

    # 10. Mutation testing on lines added by solution.patch
    if cfg.enable_mutation_check:
        t0 = time.monotonic()
        mut_res, mut_report = run_mutation_check(
            resolved_task,
            work_dir / "mutation",
            max_mutants=cfg.max_mutants,
            score_threshold=cfg.mutation_score_threshold,
            runner=mutant_runner,
        )
        timings[mut_res.name] = round(time.monotonic() - t0, 3)
        checks.append(mut_res)
        mutation_summary = mut_report.to_dict()
        if mut_report.report_path is not None:
            raw_logs.append(str(mut_report.report_path))
        if not mut_res.passed:
            timings["total"] = round(time.monotonic() - total_start, 3)
            return _build_report(False, mut_res.reason_code)

    timings["total"] = round(time.monotonic() - total_start, 3)
    return _build_report(True, None)
