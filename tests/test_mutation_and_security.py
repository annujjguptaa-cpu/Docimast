"""Unit tests for leakage, isolation, size/realism, wrong-solution, and mutation checks."""

from __future__ import annotations

import json
from pathlib import Path

from docimast.mutation.engine import (
    generate_mutants,
    parse_added_line_numbers,
    run_mutation_check,
)
from docimast.validator.checks import (
    isolation_check,
    leakage_check,
    size_and_realism_check,
    wrong_solution_check,
)
from docimast.validator.docker_eval import DockerProbeResult
from docimast.validator.validate import ValidationConfig
from tests.test_package_check import _make_valid_task


def test_leakage_check_catches_code_mentions_and_similarity(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    (task_dir / "solution" / "solution.patch").write_text(
        "+++ b/src/click/core.py\n+    alpha_beta_gamma = compute_custom_value(ctx, exact_token)\n",
        encoding="utf-8",
    )

    # Clean instruction passes
    (task_dir / "instruction.md").write_text(
        "Add a configuration flag supporting fallback command lookup on groups.\n",
        encoding="utf-8",
    )
    assert leakage_check(task_dir).passed is True

    # Fenced code block -> SOLUTION_LEAK
    (task_dir / "instruction.md").write_text("Intro\n```python\nx = 1\n```\n", encoding="utf-8")
    res_code = leakage_check(task_dir)
    assert res_code.passed is False
    assert res_code.reason_code == "SOLUTION_LEAK"

    # Mentioning tests / reference solution -> SOLUTION_LEAK
    (task_dir / "instruction.md").write_text(
        "Implement feature X so all hidden tests pass cleanly.\n",
        encoding="utf-8",
    )
    res_mention = leakage_check(task_dir)
    assert res_mention.passed is False
    assert res_mention.reason_code == "SOLUTION_LEAK"

    # High similarity to added lines -> SOLUTION_LEAK
    (task_dir / "instruction.md").write_text(
        "alpha_beta_gamma = compute_custom_value(ctx, exact_token)\n",
        encoding="utf-8",
    )
    res_sim = leakage_check(task_dir, similarity_threshold=0.5)
    assert res_sim.passed is False
    assert res_sim.reason_code == "SOLUTION_LEAK"


def test_size_and_realism_check_enforces_bounds(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    good_words = " ".join(["word"] * 150)
    good_patch = "+++ b/src/click/core.py\n" + "\n".join(f"+line_{i} = {i}" for i in range(20)) + "\n"
    (task_dir / "instruction.md").write_text(good_words, encoding="utf-8")
    (task_dir / "solution" / "solution.patch").write_text(good_patch, encoding="utf-8")
    assert size_and_realism_check(task_dir).passed is True

    # Short instruction -> OUT_OF_RANGE
    (task_dir / "instruction.md").write_text("Too short.", encoding="utf-8")
    res_short = size_and_realism_check(task_dir)
    assert res_short.passed is False
    assert res_short.reason_code == "OUT_OF_RANGE"

    # Too few added lines -> OUT_OF_RANGE
    (task_dir / "instruction.md").write_text(good_words, encoding="utf-8")
    (task_dir / "solution" / "solution.patch").write_text("+++ b/src/click/core.py\n+x = 1\n", encoding="utf-8")
    res_lines = size_and_realism_check(task_dir)
    assert res_lines.passed is False
    assert res_lines.reason_code == "OUT_OF_RANGE"


def test_isolation_check_ast_and_network_none(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    test_file = task_dir / "tests" / "test_feature.py"

    clean_runner = lambda t, o, scenarios, targets, apply_sol: [
        DockerProbeResult(name="network_none", return_code=0, stdout="1 passed")
    ]

    # Clean deterministic test (with monkeypatch.setenv) passes
    test_file.write_text(
        "def test_ok(monkeypatch):\n    monkeypatch.setenv('CLICK_TEST', '1')\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    assert isolation_check(task_dir, tmp_path / "iso_ok", docker_runner=clean_runner).passed is True

    # Rejects socket, requests, urllib, http, time.sleep, datetime.now, random, os.environ write, Path.home
    bad_snippets = [
        "import socket\ndef test_a(): assert True\n",
        "import requests\ndef test_a(): assert True\n",
        "from urllib.request import urlopen\ndef test_a(): assert True\n",
        "import http.client\ndef test_a(): assert True\n",
        "import time\ndef test_a():\n    time.sleep(0.1)\n",
        "from datetime import datetime\ndef test_a():\n    datetime.now()\n",
        "import random\ndef test_a():\n    random.randint(1, 3)\n",
        "import os\ndef test_a():\n    os.environ['FOO'] = 'bar'\n",
        "from pathlib import Path\ndef test_a():\n    Path.home()\n",
    ]
    for idx, snippet in enumerate(bad_snippets):
        test_file.write_text(snippet, encoding="utf-8")
        res = isolation_check(task_dir, tmp_path / f"iso_bad_{idx}", docker_runner=clean_runner, run_docker=False)
        assert res.passed is False, f"Expected failure for snippet: {snippet}"
        assert res.reason_code == "NOT_ISOLATED"

    # Runtime --network none failure with socket/DNS marker -> NOT_ISOLATED
    test_file.write_text("def test_ok(): assert True\n", encoding="utf-8")
    net_fail_runner = lambda t, o, scenarios, targets, apply_sol: [
        DockerProbeResult(name="network_none", return_code=1, stdout="socket.gaierror: Temporary failure in name resolution")
    ]
    res_net = isolation_check(task_dir, tmp_path / "iso_net", docker_runner=net_fail_runner)
    assert res_net.passed is False
    assert res_net.reason_code == "NOT_ISOLATED"


def test_wrong_solution_check_stub_generation_and_rejection(tmp_path: Path) -> None:
    task_dir, _ = _make_valid_task(tmp_path)
    base_src = "def greet(name: str) -> str:\n    return name\n"
    patched_src = "def greet(name: str, excited: bool = False) -> str:\n    if excited:\n        return f'{name}!'\n    return name\n"
    patch_text = (
        "diff --git a/src/click/core.py b/src/click/core.py\n"
        "--- a/src/click/core.py\n"
        "+++ b/src/click/core.py\n"
        "@@ -1,2 +1,4 @@\n"
        "-def greet(name: str) -> str:\n"
        "-    return name\n"
        "+def greet(name: str, excited: bool = False) -> str:\n"
        "+    if excited:\n"
        "+        return f'{name}!'\n"
        "+    return name\n"
    )
    (task_dir / "solution" / "solution.patch").write_text(patch_text, encoding="utf-8")

    # All 4 wrong solutions (empty + 3 stubs) fail at least one test -> PASS
    seen_names: list[str] = []

    def all_fail_runner(t, o, scenarios, targets, apply_sol):
        seen_names.extend(name for name, _ in scenarios)
        return [DockerProbeResult(name=name, return_code=1, stdout="1 failed") for name, _ in scenarios]

    res_ok = wrong_solution_check(
        task_dir,
        tmp_path / "ws_ok",
        docker_runner=all_fail_runner,
        base_sources={"src/click/core.py": base_src},
        patched_sources={"src/click/core.py": patched_src},
    )
    assert res_ok.passed is True
    assert "empty_patch" in seen_names
    assert any(n.endswith(":return_none") for n in seen_names)
    assert any(n.endswith(":return_input") for n in seen_names)
    assert any(n.endswith(":raise_not_implemented") for n in seen_names)

    # If one stub returns rc=0 (tests didn't catch it) -> TESTS_ACCEPT_WRONG_SOLUTION
    def one_pass_runner(t, o, scenarios, targets, apply_sol):
        return [
            DockerProbeResult(name=name, return_code=0 if name.endswith("return_none") else 1, stdout="")
            for name, _ in scenarios
        ]

    res_bad = wrong_solution_check(
        task_dir,
        tmp_path / "ws_bad",
        docker_runner=one_pass_runner,
        base_sources={"src/click/core.py": base_src},
        patched_sources={"src/click/core.py": patched_src},
    )
    assert res_bad.passed is False
    assert res_bad.reason_code == "TESTS_ACCEPT_WRONG_SOLUTION"


def test_mutation_engine_all_operators_cap_and_score(tmp_path: Path) -> None:
    patched_src = (
        "def compute(items, flag: bool = True):\n"
        "    if flag and len(items) > 0:\n"
        "        total = items[0] + 5\n"
        "        count = 1\n"
        "        return total\n"
        "    return 0\n"
    )
    patch_text = (
        "+++ b/src/click/core.py\n"
        "@@ -1,0 +1,6 @@\n"
        "+def compute(items, flag: bool = True):\n"
        "+    if flag and len(items) > 0:\n"
        "+        total = items[0] + 5\n"
        "+        count = 1\n"
        "+        return total\n"
        "+    return 0\n"
    )
    added = parse_added_line_numbers(patch_text)
    assert added == {"src/click/core.py": {1, 2, 3, 4, 5, 6}}

    mutants = generate_mutants({"src/click/core.py": patched_src}, added, max_mutants=20)
    ops_seen = {m.operator for m in mutants}
    assert len(mutants) <= 20
    assert {
        "flip_comparison",
        "negate_boolean",
        "swap_arithmetic",
        "change_constant",
        "return_none",
        "delete_statement",
        "off_by_one",
    }.issubset(ops_seen)

    task_dir, _ = _make_valid_task(tmp_path)
    (task_dir / "solution" / "solution.patch").write_text(patch_text, encoding="utf-8")

    # 80% killed -> PASS
    def mostly_killed_runner(t, o, scenarios, targets):
        out = []
        for idx, (name, _) in enumerate(scenarios):
            out.append(DockerProbeResult(name=name, return_code=0 if idx == 0 else 1, stdout=""))
        return out

    chk_ok, rep_ok = run_mutation_check(
        task_dir,
        tmp_path / "mut_ok",
        max_mutants=20,
        score_threshold=0.6,
        runner=mostly_killed_runner,
        patched_sources={"src/click/core.py": patched_src},
    )
    assert chk_ok.passed is True
    assert rep_ok.mutation_score >= 0.6
    assert (tmp_path / "mut_ok" / "mutants.json").is_file()

    # 20% killed -> WEAK_TESTS
    def weak_runner(t, o, scenarios, targets):
        return [
            DockerProbeResult(name=name, return_code=1 if idx == 0 else 0, stdout="")
            for idx, (name, _) in enumerate(scenarios)
        ]

    chk_weak, rep_weak = run_mutation_check(
        task_dir,
        tmp_path / "mut_weak",
        max_mutants=20,
        score_threshold=0.6,
        runner=weak_runner,
        patched_sources={"src/click/core.py": patched_src},
    )
    assert chk_weak.passed is False
    assert chk_weak.reason_code == "WEAK_TESTS"
    assert rep_weak.mutation_score < 0.6


def test_validator_config_defaults_all_enabled() -> None:
    cfg = ValidationConfig.from_yaml()
    assert cfg.enable_package_check is True
    assert cfg.enable_leakage_check is True
    assert cfg.enable_size_and_realism_check is True
    assert cfg.enable_isolation_check is True
    assert cfg.enable_nop_check is True
    assert cfg.enable_oracle_check is True
    assert cfg.enable_regression_integrity is True
    assert cfg.enable_wrong_solution_check is True
    assert cfg.enable_repeatability_check is True
    assert cfg.enable_mutation_check is True
    assert cfg.leakage_similarity_threshold == 0.5
    assert cfg.max_mutants == 20
    assert cfg.mutation_score_threshold == 0.6
