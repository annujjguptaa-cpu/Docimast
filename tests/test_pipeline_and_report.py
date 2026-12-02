"""Unit tests for docimast.evidence.logger, docimast.pipeline, and docimast.report."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from docimast.evidence.logger import EvidenceLogger
from docimast.generators.test_lists import TestListsResult
from docimast.pipeline import run_pipeline
from docimast.providers.fake_provider import FakeProvider
from docimast.report import generate_report, reproduce_run
from docimast.validator.checks import CheckResult
from docimast.validator.harbor_runner import HarborResult
from docimast.validator.validate import ValidationConfig, ValidationReport


def _make_mini_click_repo(root: Path) -> tuple[Path, Path, str]:
    repo = root / "click_repo"
    (repo / "src" / "click").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    core_py = repo / "src" / "click" / "core.py"
    core_py.write_text(
        "class Command:\n"
        "    def __init__(self, name: str | None = None):\n"
        "        self.name = name\n"
        "\n"
        "class Group(Command):\n"
        "    def __init__(self, name: str | None = None):\n"
        "        super().__init__(name=name)\n",
        encoding="utf-8",
    )
    (repo / "src" / "click" / "__init__.py").write_text("from .core import Command, Group\n", encoding="utf-8")
    (repo / "tests" / "test_commands.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    target_yaml = root / "target.yaml"
    target_yaml.write_text(
        f'repo_url: https://github.com/pallets/click\nbase_tag: "8.5.1"\nbase_commit: {commit}\nlicense: BSD-3-Clause\n',
        encoding="utf-8",
    )
    return repo, target_yaml, commit


def _canned_slot_responses(suffix: str, custom_rules: list[str] | None = None, custom_summary: str | None = None) -> list[str]:
    idea = json.dumps(
        {
            "title": f"Feature {suffix}",
            "kind": "new_feature",
            "area": "command_groups_and_chaining",
            "summary": custom_summary or f"Adds unique {suffix} option to Command objects.",
            "user_visible_behavior": f"Command records {suffix}_mode attribute cleanly.",
            "rules": custom_rules or [
                f"Rule alpha_{suffix}: Command.__init__ accepts {suffix}_mode: str | None = None.",
                f"Rule beta_{suffix}: Stored on self.{suffix}_mode.",
            ],
            "edge_cases": [f"Default {suffix}_mode is None."],
            "interactions_with_existing_features": ["Group inherits Command parameter cleanly."],
            "new_public_names": [f"{suffix}_mode"],
            "target_files": ["src/click/core.py"],
        }
    )
    classifier = json.dumps({"classification": "new_feature", "is_in_scope": True, "reason": "valid new feature"})
    instruction = (
        f"# Specification for {suffix}_mode\n\n"
        + " ".join([f"Configure {suffix}_mode behavior on Command instances accurately."] * 25)
    )
    edits = json.dumps(
        [
            {
                "file": "src/click/core.py",
                "search": "    def __init__(self, name: str | None = None):\n        self.name = name",
                "replace": (
                    f"    def __init__(self, name: str | None = None, {suffix}_mode: str | None = None):\n"
                    f"        self.name = name\n        self.{suffix}_mode = {suffix}_mode"
                ),
            }
        ]
    )
    tests_src = (
        "import pytest\n"
        "from click.core import Command\n\n"
        f"def test_{suffix}_one():\n    c = Command(name='a', {suffix}_mode='x')\n    assert c.{suffix}_mode == 'x'\n\n"
        f"def test_{suffix}_two():\n    c = Command(name='b')\n    assert c.{suffix}_mode is None\n\n"
        f"def test_{suffix}_three():\n    c = Command(name='c', {suffix}_mode='y')\n    assert c.name == 'c'\n"
    )
    return [idea, classifier, instruction, edits, tests_src]


def test_evidence_logger_manifest_and_resume_seq(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_demo"
    ev = EvidenceLogger(run_dir)
    p1 = ev.log_llm_call(
        stage="propose",
        provider="fake",
        model="fake-m",
        temperature=0.2,
        system="sys",
        user="usr",
        raw_response="{}",
        parsed_result={},
        seconds=0.1,
    )
    c1 = ev.log_command(command=["echo", "hi"], return_code=0, stdout="hi\n", stderr="", seconds=0.05)
    assert p1.name == "llm_001.json"
    assert c1.name == "cmd_001.json"

    m_path = ev.write_manifest(
        repo_url="https://github.com/pallets/click",
        base_tag="8.5.1",
        base_commit="a" * 40,
        provider="fake",
        model="fake-m",
        settings={"count": 2, "seed": 7},
    )
    manifest = json.loads(m_path.read_text(encoding="utf-8"))
    for key in ("utc_time", "os", "python", "docker", "harbor", "docimast_git_commit", "base_commit", "provider", "model", "settings"):
        assert key in manifest

    # Resuming continues sequence without overwriting llm_001/cmd_001
    ev2 = EvidenceLogger(run_dir)
    p2 = ev2.log_llm_call(
        stage="instruction",
        provider="fake",
        model="fake-m",
        temperature=0.2,
        system="sys2",
        user="usr2",
        raw_response="ok",
        seconds=0.1,
    )
    c2 = ev2.log_command(command=["echo", "2"], return_code=0, stdout="2\n", stderr="", seconds=0.02)
    assert p2.name == "llm_002.json"
    assert c2.name == "cmd_002.json"


def test_run_pipeline_retries_same_area_resumes_and_writes_report(tmp_path: Path) -> None:
    repo, target_yaml, commit = _make_mini_click_repo(tmp_path)
    runs_root = tmp_path / "runs"
    tasks_out = tmp_path / "tasks"

    # Attempt 1 rejects at validate (NOP_NOT_ZERO); attempt 2 accepts on same area; attempt 3 accepts on next area.
    gamma_rules = [
        "Gamma supports explicit banner_header formatting during shell completion dispatch.",
        "Empty strings normalize cleanly to disabled sentinel inside terminal output.",
    ]
    responses = (
        _canned_slot_responses("alpha")
        + _canned_slot_responses("beta")
        + _canned_slot_responses("gamma", custom_rules=gamma_rules, custom_summary="Custom completion banner header.")
    )
    provider = FakeProvider(responses)

    preflight_calls = {"count": 0}
    validate_calls = {"count": 0}

    def fake_preflight(repo_dir: Path, base_commit: str, ev: EvidenceLogger) -> None:
        preflight_calls["count"] += 1
        ev.log_command(command=["preflight"], return_code=0, stdout="ok", stderr="", seconds=0.01)

    def fake_test_lists(**kwargs) -> TestListsResult:
        return TestListsResult(
            fail_to_pass=["test_feature.py::test_a", "test_feature.py::test_b", "test_feature.py::test_c"],
            pass_to_pass=["tests/test_commands.py::test_ok"],
        )

    def fake_validate(staged_dir: Path, **kwargs) -> ValidationReport:
        validate_calls["count"] += 1
        if validate_calls["count"] == 1:
            return ValidationReport(
                task_dir=str(staged_dir),
                accepted=False,
                reason_code="NOP_NOT_ZERO",
                checks=[CheckResult("nop_check", False, "NOP_NOT_ZERO", "already passed")],
            )
        return ValidationReport(
            task_dir=str(staged_dir),
            accepted=True,
            reason_code=None,
            checks=[CheckResult("mutation_check", True, None, "0.90")],
            runs={"nop": [{"reward": 0.0}], "oracle": [{"reward": 1.0}]},
            mutation={"killed": 9, "total": 10, "survived": 1, "mutation_score": 0.9, "threshold": 0.6},
        )

    # First run with count=1 pauses after 1 rejection + 1 accepted (2 attempts) -> tests retry on same area!
    sum1 = run_pipeline(
        count=1,
        max_attempts=5,
        seed=1,
        runs_root=runs_root,
        tasks_out_dir=tasks_out,
        repo_dir=repo,
        target_config_path=target_yaml,
        validator_config=ValidationConfig(),
        provider=provider,
        preflight_runner=fake_preflight,
        test_lists_runner=fake_test_lists,
        validate_runner=fake_validate,
        novelty_fetcher=False,
    )
    run_dir = Path(sum1["run_dir"])
    assert sum1["attempts"] == 2
    assert sum1["accepted"] == 1
    assert sum1["rejected"] == 1
    assert sum1["rejection_reasons"] == {"NOP_NOT_ZERO": 1}
    assert (run_dir / "rejected" / "attempt_001" / "rejection.json").is_file()
    state_after_1 = json.loads((run_dir / "pipeline_state.json").read_text(encoding="utf-8"))
    # Attempt 1 & 2 used the SAME area because attempt 1 failed once and retried same area!
    assert state_after_1["attempts"][0]["area_id"] == state_after_1["attempts"][1]["area_id"]
    assert "NOP_NOT_ZERO" in state_after_1["rejected_notes"][0]

    # Resume same run with count=2 -> does NOT re-run preflight or repeat attempt 1/2!
    sum2 = run_pipeline(
        count=2,
        max_attempts=5,
        resume_dir=run_dir,
        runs_root=runs_root,
        tasks_out_dir=tasks_out,
        repo_dir=repo,
        target_config_path=target_yaml,
        validator_config=ValidationConfig(),
        provider=provider,
        preflight_runner=fake_preflight,
        test_lists_runner=fake_test_lists,
        validate_runner=fake_validate,
        novelty_fetcher=False,
    )
    assert preflight_calls["count"] == 1  # Not repeated on resume!
    assert validate_calls["count"] == 3  # Only 1 new validation on resume!
    assert sum2["attempts"] == 3
    assert sum2["accepted"] == 2
    assert sum2["rejected"] == 1
    assert sum2["accepted"] + sum2["rejected"] == sum2["attempts"]
    assert len(list(tasks_out.iterdir())) == 2
    assert (run_dir / "report.md").is_file()
    assert (run_dir / "summary.json").is_file()
    assert (run_dir / "logs" / "llm_001.json").is_file()
    assert (run_dir / "logs" / "cmd_001.json").is_file()
    report_txt = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "Variation Matrix" in report_txt
    assert commit in report_txt


def test_reproduce_run_match_and_mismatch(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_repro"
    task_dir = run_dir / "tasks" / "task_01_demo"
    task_dir.mkdir(parents=True)
    (task_dir / "validation.json").write_text(
        json.dumps({"runs": {"nop": [{"reward": 0.0}], "oracle": [{"reward": 1.0}]}}),
        encoding="utf-8",
    )
    (run_dir / "summary.json").write_text(
        json.dumps({"tasks": [{"task_id": "task_01_demo", "nop_reward": 0.0, "oracle_reward": 1.0}]}),
        encoding="utf-8",
    )

    def matching_runner(t: Path, agent: str, out: Path, to: float) -> HarborResult:
        return HarborResult(reward=0.0 if agent == "nop" else 1.0, raw_output_path=out / "log")

    res_match = reproduce_run(run_dir, runner=matching_runner)
    assert res_match["all_matched"] is True
    assert res_match["results"][0]["status"] == "MATCH"

    def bad_runner(t: Path, agent: str, out: Path, to: float) -> HarborResult:
        return HarborResult(reward=0.0, raw_output_path=out / "log")

    res_mismatch = reproduce_run(run_dir, runner=bad_runner)
    assert res_mismatch["all_matched"] is False
    assert res_mismatch["results"][0]["status"] == "MISMATCH"
