"""Unit tests for docimast.validator.harbor_runner (with mocked subprocess)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from docimast.validator.harbor_runner import run_harbor


def _create_fake_trial(
    out_dir: Path,
    job_name: str = "2026-12-02__12-00-00",
    trial_name: str = "task__abc",
    reward_txt: str | None = "1.0",
    reward_json: dict | None = None,
    exception_info: dict | None = None,
    write_xml: bool = True,
) -> Path:
    job_dir = out_dir / job_name
    trial_dir = job_dir / trial_name
    verifier_dir = trial_dir / "verifier"
    verifier_dir.mkdir(parents=True, exist_ok=True)

    (trial_dir / "result.json").write_text(
        json.dumps({"exception_info": exception_info}), encoding="utf-8"
    )
    if reward_txt is not None:
        (verifier_dir / "reward.txt").write_text(reward_txt, encoding="utf-8")
    if reward_json is not None:
        (verifier_dir / "reward.json").write_text(json.dumps(reward_json), encoding="utf-8")

    if write_xml:
        (verifier_dir / "fail_to_pass.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuites><testsuite tests="1">'
            '<testcase classname="test_feature" name="test_one" time="0.01" />'
            "</testsuite></testsuites>",
            encoding="utf-8",
        )
        (verifier_dir / "pass_to_pass.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuites><testsuite tests="1">'
            '<testcase classname="tests.test_commands" name="test_existing" time="0.01" />'
            "</testsuite></testsuites>",
            encoding="utf-8",
        )
    return job_dir


def test_run_harbor_success_with_xml_and_reward_txt(tmp_path: Path) -> None:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    out_dir = tmp_path / "out"

    def fake_run(cmd, **kwargs):
        assert kwargs.get("shell", False) is False
        assert cmd[:2] == ["harbor", "run"]
        assert "-a" in cmd and "oracle" in cmd
        assert "--no-delete" in cmd and "-y" in cmd
        job_dir = _create_fake_trial(out_dir, reward_txt="1.0")
        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = f"Results written to {job_dir / 'result.json'}\n"
        proc.stderr = ""
        return proc

    with patch("docimast.validator.harbor_runner.subprocess.run", side_effect=fake_run):
        res = run_harbor(task_dir, "oracle", out_dir, timeout=30.0)

    assert res.reward == 1.0
    assert sorted(res.passed_tests) == [
        "test_feature.py::test_one",
        "tests/test_commands.py::test_existing",
    ]
    assert res.failed_tests == []
    assert res.raw_output_path.is_file()
    assert res.duration >= 0.0


def test_run_harbor_prefers_reward_json_and_stdout_fallback(tmp_path: Path) -> None:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    out_dir = tmp_path / "out"

    def fake_run(cmd, **kwargs):
        job_dir = _create_fake_trial(
            out_dir,
            reward_txt="0.0",
            reward_json={"reward": 0.5},
            write_xml=False,
        )
        verifier_dir = job_dir / "task__abc" / "verifier"
        (verifier_dir / "test-stdout.txt").write_text(
            "PASSED tests/test_commands.py::test_ok\n"
            "FAILED ../tests/test_feature.py::test_bad - AssertionError\n",
            encoding="utf-8",
        )
        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = ""
        proc.stderr = ""
        return proc

    with patch("docimast.validator.harbor_runner.subprocess.run", side_effect=fake_run):
        res = run_harbor(task_dir, "nop", out_dir)

    assert res.reward == 0.5
    assert res.passed_tests == ["tests/test_commands.py::test_ok"]
    assert res.failed_tests == ["test_feature.py::test_bad"]


def test_run_harbor_timeout_returns_none_reward(tmp_path: Path) -> None:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    out_dir = tmp_path / "out"

    with patch(
        "docimast.validator.harbor_runner.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["harbor"], timeout=5.0),
    ):
        res = run_harbor(task_dir, "nop", out_dir, timeout=5.0)

    assert res.reward is None
    assert res.raw_output_path.is_file()
    assert "TIMEOUT" in res.raw_output_path.read_text(encoding="utf-8")


def test_run_harbor_trial_exception_returns_none_reward(tmp_path: Path) -> None:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    out_dir = tmp_path / "out"

    def fake_run(cmd, **kwargs):
        _create_fake_trial(out_dir, reward_txt=None, exception_info={"type": "Crash"})
        proc = MagicMock()
        proc.returncode = 1
        proc.stdout = ""
        proc.stderr = "boom"
        return proc

    with patch("docimast.validator.harbor_runner.subprocess.run", side_effect=fake_run):
        res = run_harbor(task_dir, "oracle", out_dir)

    assert res.reward is None
