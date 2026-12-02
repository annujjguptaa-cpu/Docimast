"""Unit tests for docimast.validator.checks and docimast.validator.validate."""

from __future__ import annotations

import json
from pathlib import Path

from docimast.mutation.engine import MutantResult, MutationReport
from docimast.validator.checks import (
    nop_check,
    oracle_check,
    regression_integrity,
    repeatability,
)
from docimast.validator.docker_eval import DockerProbeResult
from docimast.validator.harbor_runner import HarborResult
from docimast.validator.validate import ValidationConfig, validate_task
from tests.test_package_check import _make_valid_task


def _good_runner(task_dir: Path, agent: str, out_dir: Path, timeout: float) -> HarborResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / f"harbor_{agent}.log"
    log_path.write_text("ok\n", encoding="utf-8")
    if agent == "nop":
        return HarborResult(
            reward=0.0,
            passed_tests=["tests/test_commands.py::test_old"],
            failed_tests=["test_feature.py::test_new"],
            raw_output_path=log_path,
            duration=0.1,
        )
    return HarborResult(
        reward=1.0,
        passed_tests=["tests/test_commands.py::test_old", "test_feature.py::test_new"],
        failed_tests=[],
        raw_output_path=log_path,
        duration=0.1,
    )


def test_nop_check_pass_and_fail(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    assert nop_check(task_dir, tmp_path / "o1", runner=_good_runner).passed is True

    def bad_nop(t: Path, a: str, o: Path, to: float) -> HarborResult:
        return HarborResult(
            reward=1.0,
            passed_tests=["tests/test_commands.py::test_old", "test_feature.py::test_new"],
            failed_tests=[],
            raw_output_path=o / "log",
            duration=0.1,
        )

    res = nop_check(task_dir, tmp_path / "o2", runner=bad_nop)
    assert res.passed is False
    assert res.reason_code == "NOP_NOT_ZERO"


def test_oracle_check_and_env_crash(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    assert oracle_check(task_dir, tmp_path / "o1", runner=_good_runner).passed is True

    def zero_oracle(t: Path, a: str, o: Path, to: float) -> HarborResult:
        return HarborResult(reward=0.0, passed_tests=[], failed_tests=["test_feature.py::test_new"], raw_output_path=o / "log")

    res_fail = oracle_check(task_dir, tmp_path / "o2", runner=zero_oracle)
    assert res_fail.passed is False
    assert res_fail.reason_code == "ORACLE_NOT_ONE"

    def crash_oracle(t: Path, a: str, o: Path, to: float) -> HarborResult:
        return HarborResult(reward=None, raw_output_path=o / "log")

    res_crash = oracle_check(task_dir, tmp_path / "o3", runner=crash_oracle)
    assert res_crash.passed is False
    assert res_crash.reason_code == "ENV_CRASH"


def test_regression_integrity(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    assert regression_integrity(task_dir, tmp_path / "o1", runner=_good_runner).passed is True

    def broken_oracle(t: Path, a: str, o: Path, to: float) -> HarborResult:
        if a == "nop":
            return _good_runner(t, a, o, to)
        return HarborResult(
            reward=0.0,
            passed_tests=["test_feature.py::test_new"],
            failed_tests=["tests/test_commands.py::test_old"],
            raw_output_path=o / "log",
        )

    res = regression_integrity(task_dir, tmp_path / "o2", runner=broken_oracle)
    assert res.passed is False
    assert res.reason_code == "REGRESSION"


def test_repeatability_detects_flaky_oracle(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    calls = {"oracle": 0}

    def flaky_runner(t: Path, a: str, o: Path, to: float) -> HarborResult:
        if a == "oracle":
            calls["oracle"] += 1
            if calls["oracle"] == 2:
                return HarborResult(
                    reward=0.0,
                    passed_tests=["tests/test_commands.py::test_old"],
                    failed_tests=["test_feature.py::test_new"],
                    raw_output_path=o / "log",
                )
        return _good_runner(t, a, o, to)

    res = repeatability(task_dir, tmp_path / "o1", runner=flaky_runner)
    assert res.passed is False
    assert res.reason_code == "NOT_REPEATABLE"


def test_validate_task_full_accept_and_stops_on_first_failure(tmp_path: Path, monkeypatch) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path)
    # Provide realistic instruction (>=120 words), patch (>=15 added lines), and valid test file.
    (task_dir / "instruction.md").write_text(
        " ".join(["Implement native default subcommand handling for click groups."] * 25) + "\n",
        encoding="utf-8",
    )
    patch_body = "\n".join(f"+    val_{i} = {i}" for i in range(18))
    (task_dir / "solution" / "solution.patch").write_text(
        "diff --git a/src/click/core.py b/src/click/core.py\n"
        "--- a/src/click/core.py\n"
        "+++ b/src/click/core.py\n"
        "@@ -1,1 +1,19 @@\n"
        " def helper():\n"
        f"{patch_body}\n",
        encoding="utf-8",
    )
    (task_dir / "tests" / "test_feature.py").write_text(
        "def test_new():\n    assert 1 == 1\n",
        encoding="utf-8",
    )

    def fake_scenario_runner(t_dir: Path, w_dir: Path, scenarios, targets, apply_sol: bool):
        # isolation runs apply_sol=True (return 0); wrong_solution runs apply_sol=False (must return != 0)
        rc = 0 if apply_sol else 1
        return [DockerProbeResult(name=name, return_code=rc, stdout="ok") for name, _ in scenarios]

    def fake_mutant_runner(t_dir: Path, w_dir: Path, scenarios, targets):
        return [DockerProbeResult(name=name, return_code=1, stdout="killed") for name, _ in scenarios]

    monkeypatch.setattr(
        "docimast.mutation.engine.load_patched_sources_for_task",
        lambda *args, **kwargs: {
            "src/click/core.py": "def helper():\n" + "\n".join(f"    val_{i} = {i}" for i in range(18)) + "\n"
        },
    )
    monkeypatch.setattr(
        "docimast.validator.checks.load_base_sources",
        lambda *args, **kwargs: {"src/click/core.py": "def helper():\n    pass\n"},
    )

    report = validate_task(
        task_dir,
        out_dir=tmp_path / "val_ok",
        target_config_path=target_yaml,
        runner=_good_runner,
        config=ValidationConfig(),
        scenario_runner=fake_scenario_runner,
        mutant_runner=fake_mutant_runner,
    )
    assert report.accepted is True
    assert report.reason_code is None
    assert len(report.runs["nop"]) == 3
    assert len(report.runs["oracle"]) == 3
    assert [c.name for c in report.checks] == [
        "package_check",
        "leakage_check",
        "size_and_realism",
        "isolation_check",
        "nop_check",
        "oracle_check",
        "regression_integrity",
        "wrong_solution_check",
        "repeatability",
        "mutation_check",
    ]

    saved = report.save(task_dir / "validation.json")
    data = json.loads(saved.read_text(encoding="utf-8"))
    assert data["accepted"] is True
    assert len(data["runs"]["oracle"]) == 3
    assert data["mutation"]["mutation_score"] == 1.0

    # Truncated task.toml stops immediately at package_check (0 runner calls)
    called = []

    def tracking_runner(t: Path, a: str, o: Path, to: float) -> HarborResult:
        called.append(a)
        return _good_runner(t, a, o, to)

    (task_dir / "task.toml").write_text("[broken", encoding="utf-8")
    bad_report = validate_task(
        task_dir,
        out_dir=tmp_path / "val_bad",
        target_config_path=target_yaml,
        runner=tracking_runner,
        scenario_runner=fake_scenario_runner,
        mutant_runner=fake_mutant_runner,
    )
    assert bad_report.accepted is False
    assert bad_report.reason_code == "BAD_PACKAGE"
    assert called == []
    assert called == []
    assert len(bad_report.checks) == 1
