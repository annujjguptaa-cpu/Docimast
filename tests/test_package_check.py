"""Unit tests for docimast.validator.package_check."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from docimast.validator.package_check import check_package


def _make_valid_task(root: Path, base_commit: str = "a" * 40) -> tuple[Path, Path]:
    task_dir = root / "sample_task"
    (task_dir / "environment").mkdir(parents=True)
    (task_dir / "solution").mkdir(parents=True)
    (task_dir / "tests").mkdir(parents=True)

    (task_dir / "instruction.md").write_text("Implement feature X.\n", encoding="utf-8")
    (task_dir / "environment" / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    (task_dir / "solution" / "solve.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (task_dir / "tests" / "test.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (task_dir / "tests" / "fail_to_pass.json").write_text(
        json.dumps(["test_feature.py::test_new"]), encoding="utf-8"
    )
    (task_dir / "tests" / "pass_to_pass.json").write_text(
        json.dumps(["tests/test_commands.py::test_old"]), encoding="utf-8"
    )
    (task_dir / "task.toml").write_text(
        f'schema_version = "1.4"\n\n[metadata]\nbase_commit = "{base_commit}"\n\n'
        "[verifier]\ntimeout_sec = 60.0\n\n[environment]\nbuild_timeout_sec = 60.0\n",
        encoding="utf-8",
    )

    target_yaml = root / "target.yaml"
    target_yaml.write_text(f'base_commit: "{base_commit}"\n', encoding="utf-8")
    return task_dir, target_yaml


def test_package_check_valid_task(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path)
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is True
    assert res.reason_code is None


def test_package_check_truncated_toml_returns_bad_package(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path)
    (task_dir / "task.toml").write_text('schema_version = "1.4"\n[metadata\n', encoding="utf-8")
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is False
    assert res.reason_code == "BAD_PACKAGE"


def test_package_check_empty_instruction_returns_bad_package(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path)
    (task_dir / "instruction.md").write_text("<!-- harbor-canary GUID 123 -->\n   \n", encoding="utf-8")
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is False
    assert res.reason_code == "BAD_PACKAGE"


def test_package_check_overlapping_tests_returns_bad_package(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path)
    (task_dir / "tests" / "pass_to_pass.json").write_text(
        json.dumps(["test_feature.py::test_new"]), encoding="utf-8"
    )
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is False
    assert res.reason_code == "BAD_PACKAGE"


def test_package_check_missing_dockerfile_returns_bad_package(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path)
    (task_dir / "environment" / "Dockerfile").unlink()
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is False
    assert res.reason_code == "BAD_PACKAGE"


def test_package_check_missing_solution_dir_returns_bad_package(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path)
    shutil.rmtree(task_dir / "solution")
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is False
    assert res.reason_code == "BAD_PACKAGE"


def test_package_check_non_hex40_commit_returns_bad_commit(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path, base_commit="a" * 40)
    (task_dir / "task.toml").write_text(
        'schema_version = "1.4"\n\n[metadata]\nbase_commit = "short-hash"\n\n'
        "[verifier]\ntimeout_sec = 60.0\n\n[environment]\nbuild_timeout_sec = 60.0\n",
        encoding="utf-8",
    )
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is False
    assert res.reason_code == "BAD_COMMIT"


def test_package_check_mismatched_commit_returns_bad_commit(tmp_path: Path) -> None:
    task_dir, target_yaml = _make_valid_task(tmp_path, base_commit="a" * 40)
    target_yaml.write_text(f'base_commit: "{"b" * 40}"\n', encoding="utf-8")
    res = check_package(task_dir, target_config_path=target_yaml)
    assert res.passed is False
    assert res.reason_code == "BAD_COMMIT"
