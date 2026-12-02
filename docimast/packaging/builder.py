"""Harbor 0.25.x task package builder templated from tasks_manual/hand_task_001."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import yaml

from docimast.generators.test_lists import TestListsResult
from docimast.planner.proposer import FeatureIdea

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TEMPLATE_TASK = REPO_ROOT / "tasks_manual" / "hand_task_001"
DEFAULT_TARGET_CONFIG = REPO_ROOT / "config" / "target.yaml"
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")

# Upgraded run_eval.py template: identical reward rule to hand_task_001, but passes
# target node IDs through a Python runner stdin/file so 2,400+ tests never hit OS ARG_MAX.
_RUN_EVAL_TEMPLATE = '''"""Harbor verifier runner implementing the Docimast reward rule."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _parse_junit(xml_path: Path) -> tuple[int, int, int, int]:
    """Return (total, passed, failed_or_error, skipped) from a JUnit XML report."""
    if not xml_path.is_file():
        return 0, 0, 1, 0
    tree = ET.parse(xml_path)
    root = tree.getroot()
    testcases = root.findall(".//testcase")
    total = len(testcases)
    failed = 0
    skipped = 0
    for tc in testcases:
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed += 1
        elif tc.find("skipped") is not None:
            skipped += 1
    passed = total - failed - skipped
    return total, passed, failed, skipped


def _run_pytest(
    targets: list[str],
    cwd: Path,
    junit_xml: Path,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, int, int, int, int]:
    """Run pytest for ``targets`` via a JSON target file to avoid OS argument length limits."""
    targets_file = junit_xml.with_suffix(".targets.json")
    targets_file.write_text(json.dumps(targets), encoding="utf-8")
    runner_code = (
        "import json, sys, pytest; "
        "targets = json.loads(open(sys.argv[1], encoding='utf-8').read()); "
        "sys.exit(pytest.main([*targets, '-rA', f'--junitxml={sys.argv[2]}']))"
    )
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-c", runner_code, str(targets_file), str(junit_xml)],
        cwd=cwd,
        env=env,
        check=False,
    )
    total, passed, failed, skipped = _parse_junit(junit_xml)
    return proc.returncode, total, passed, failed, skipped


def compute_reward(
    p2p_expected: int,
    p2p_rc: int,
    p2p_total: int,
    p2p_passed: int,
    p2p_failed: int,
    f2p_expected: int,
    f2p_total: int,
    f2p_passed: int,
    f2p_failed: int,
) -> float:
    """Apply the Docimast reward rule."""
    if (
        p2p_expected <= 0
        or p2p_rc != 0
        or p2p_failed > 0
        or p2p_total != p2p_expected
        or p2p_passed != p2p_expected
    ):
        return 0.0

    if f2p_expected <= 0:
        return 0.0

    if f2p_failed == 0 and f2p_total == f2p_expected and f2p_passed == f2p_expected:
        return 1.0

    return round(max(0.0, min(1.0, f2p_passed / f2p_expected)), 6)


def main(argv: list[str] | None = None) -> int:
    """Run regression and feature test suites and write /logs/verifier/reward.txt."""
    tests_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Docimast Harbor test runner.")
    parser.add_argument("--repo-dir", type=Path, default=Path("/app"))
    parser.add_argument("--output-dir", type=Path, default=Path("/logs/verifier"))
    parser.add_argument("--pythonpath", type=Path, default=None)
    args = parser.parse_args(argv)

    repo_dir = args.repo_dir.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    fail_to_pass: list[str] = json.loads(
        (tests_dir / "fail_to_pass.json").read_text(encoding="utf-8")
    )
    pass_to_pass: list[str] = json.loads(
        (tests_dir / "pass_to_pass.json").read_text(encoding="utf-8")
    )

    extra_env: dict[str, str] = {}
    if args.pythonpath is not None:
        extra_env["PYTHONPATH"] = str(args.pythonpath.resolve())

    p2p_targets = [node for node in pass_to_pass]
    f2p_targets = [str(tests_dir / node) for node in fail_to_pass]

    print(f"=== Running regression suite ({len(p2p_targets)} tests) ===")
    p2p_rc, p2p_total, p2p_passed, p2p_failed, p2p_skipped = _run_pytest(
        p2p_targets,
        cwd=repo_dir,
        junit_xml=output_dir / "pass_to_pass.xml",
        extra_env=extra_env,
    )
    print(
        f"Regression summary: rc={p2p_rc} total={p2p_total} "
        f"passed={p2p_passed} failed={p2p_failed} skipped={p2p_skipped}"
    )

    print(f"=== Running feature suite ({len(f2p_targets)} tests) ===")
    f2p_rc, f2p_total, f2p_passed, f2p_failed, f2p_skipped = _run_pytest(
        f2p_targets,
        cwd=repo_dir,
        junit_xml=output_dir / "fail_to_pass.xml",
        extra_env=extra_env,
    )
    print(
        f"Feature summary: rc={f2p_rc} total={f2p_total} "
        f"passed={f2p_passed} failed={f2p_failed} skipped={f2p_skipped}"
    )

    reward = compute_reward(
        p2p_expected=len(pass_to_pass),
        p2p_rc=p2p_rc,
        p2p_total=p2p_total,
        p2p_passed=p2p_passed,
        p2p_failed=p2p_failed,
        f2p_expected=len(fail_to_pass),
        f2p_total=f2p_total,
        f2p_passed=f2p_passed,
        f2p_failed=f2p_failed,
    )

    reward_path = output_dir / "reward.txt"
    reward_path.write_text(f"{reward}\\n", encoding="utf-8")
    print(f"Reward written to {reward_path}: {reward}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _load_target_info(target_config_path: Path) -> dict[str, str]:
    data = yaml.safe_load(target_config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid target config: {target_config_path}")
    base_commit = str(data.get("base_commit", "")).strip()
    if not _HEX40_RE.match(base_commit):
        raise ValueError(f"base_commit must be 40 hex chars, got {base_commit!r}")
    return {
        "repo_url": str(data.get("repo_url", "https://github.com/pallets/click")).strip(),
        "base_tag": str(data.get("base_tag", "")).strip(),
        "base_commit": base_commit,
        "license": str(data.get("license", "BSD-3-Clause")).strip(),
    }


def _toml_str(value: str) -> str:
    """Escape a Python string safely as a TOML basic string."""
    return json.dumps(value)


def _render_dockerfile(template_task_dir: Path, repo_url: str, base_commit: str) -> str:
    template_dockerfile = template_task_dir / "environment" / "Dockerfile"
    if template_dockerfile.is_file():
        content = template_dockerfile.read_text(encoding="utf-8")
        replaced = re.sub(r"git checkout [0-9a-fA-F]{40}", f"git checkout {base_commit}", content)
        if "less" not in replaced:
            replaced = replaced.replace("git ", "git less ", 1)
        return replaced.replace("\r\n", "\n")

    return (
        "FROM python:3.12-slim\n\n"
        "RUN apt-get update \\\n"
        "    && apt-get install -y --no-install-recommends git less \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n\n"
        "WORKDIR /app\n\n"
        f"RUN git clone {repo_url}.git /app \\\n"
        f"    && git checkout {base_commit} \\\n"
        "    && pip install --no-cache-dir -e . pytest==8.4.1\n"
    )


def build_package(
    task_id: str,
    idea: FeatureIdea,
    instruction: str,
    patch: str,
    tests: str,
    lists: TestListsResult | dict[str, list[str]],
    out_dir: Path,
    *,
    template_task_dir: Path = DEFAULT_TEMPLATE_TASK,
    target_config_path: Path = DEFAULT_TARGET_CONFIG,
) -> Path:
    """Assemble a complete Harbor 0.25.x task package under ``out_dir / task_id``."""
    safe_id = re.sub(r"[^a-zA-Z0-9._-]+", "-", task_id.strip()).strip("-")
    if not safe_id:
        raise ValueError(f"Invalid task_id: {task_id!r}")

    target_info = _load_target_info(target_config_path)
    base_commit = target_info["base_commit"]

    if isinstance(lists, TestListsResult):
        fail_to_pass = list(lists.fail_to_pass)
        pass_to_pass = list(lists.pass_to_pass)
    else:
        fail_to_pass = list(lists["fail_to_pass"])
        pass_to_pass = list(lists["pass_to_pass"])

    pkg_dir = Path(out_dir).resolve() / safe_id
    env_dir = pkg_dir / "environment"
    sol_dir = pkg_dir / "solution"
    tests_dir = pkg_dir / "tests"
    for d in (env_dir, sol_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. instruction.md
    (pkg_dir / "instruction.md").write_bytes(instruction.replace("\r\n", "\n").encode("utf-8"))

    # 2. task.toml
    task_toml = (
        'schema_version = "1.4"\n\n'
        "[task]\n"
        f'name = {_toml_str(f"docimast/{safe_id}")}\n'
        'version = "0.1.0"\n'
        f"description = {_toml_str(idea.summary)}\n"
        f"keywords = {json.dumps(['click', idea.area, idea.kind])}\n\n"
        "[metadata]\n"
        f"task_id = {_toml_str(safe_id)}\n"
        f"area = {_toml_str(idea.area)}\n"
        f"kind = {_toml_str(idea.kind)}\n"
        f"repo_url = {_toml_str(target_info['repo_url'])}\n"
        f"base_tag = {_toml_str(target_info['base_tag'])}\n"
        f"base_commit = {_toml_str(base_commit)}\n"
        f"license = {_toml_str(target_info['license'])}\n\n"
        "[metadata.harbor.lint]\n"
        'ignore = ["shared-verifier"]\n\n'
        "[verifier]\n"
        'environment_mode = "shared"\n'
        "timeout_sec = 300.0\n\n"
        "[agent]\n"
        "timeout_sec = 300.0\n\n"
        "[environment]\n"
        "build_timeout_sec = 600.0\n"
        'workdir = "/app"\n'
    )
    (pkg_dir / "task.toml").write_bytes(task_toml.encode("utf-8"))

    # 3. environment/Dockerfile
    dockerfile = _render_dockerfile(template_task_dir, target_info["repo_url"], base_commit)
    (env_dir / "Dockerfile").write_bytes(dockerfile.encode("utf-8"))

    # 4. solution/ (solution.patch + solve.sh with LF)
    (sol_dir / "solution.patch").write_bytes(patch.replace("\r\n", "\n").encode("utf-8"))
    solve_template = template_task_dir / "solution" / "solve.sh"
    solve_sh = (
        solve_template.read_text(encoding="utf-8").replace("\r\n", "\n")
        if solve_template.is_file()
        else "#!/bin/bash\nset -euo pipefail\ncd /app\ngit apply /solution/solution.patch\n"
    )
    (sol_dir / "solve.sh").write_bytes(solve_sh.encode("utf-8"))

    # 5. tests/ (test_feature.py, fail_to_pass.json, pass_to_pass.json, run_eval.py, test.sh)
    (tests_dir / "test_feature.py").write_bytes(tests.replace("\r\n", "\n").encode("utf-8"))
    (tests_dir / "fail_to_pass.json").write_bytes(
        (json.dumps(fail_to_pass, indent=2) + "\n").encode("utf-8")
    )
    (tests_dir / "pass_to_pass.json").write_bytes(
        (json.dumps(pass_to_pass, indent=2) + "\n").encode("utf-8")
    )
    (tests_dir / "run_eval.py").write_bytes(_RUN_EVAL_TEMPLATE.replace("\r\n", "\n").encode("utf-8"))

    test_sh_template = template_task_dir / "tests" / "test.sh"
    test_sh = (
        test_sh_template.read_text(encoding="utf-8").replace("\r\n", "\n")
        if test_sh_template.is_file()
        else "#!/bin/bash\nset -uo pipefail\n\npython /tests/run_eval.py --repo-dir /app --output-dir /logs/verifier\n"
    )
    (tests_dir / "test.sh").write_bytes(test_sh.encode("utf-8"))

    logger.info("Built Harbor task package %s at %s", safe_id, pkg_dir)
    return pkg_dir
