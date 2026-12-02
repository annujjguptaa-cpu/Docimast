"""Unit tests for instruction_writer, solution_generator, and test_generator."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from docimast.generators.instruction_writer import write_instruction
from docimast.generators.solution_generator import (
    EditBlock,
    EditNotApplicableError,
    apply_edits,
    generate_solution,
)
from docimast.generators.test_generator import generate_tests
from docimast.planner.proposer import FeatureIdea
from docimast.providers import FakeProvider


def _idea() -> FeatureIdea:
    return FeatureIdea(
        title="Custom help section on Option",
        kind="new_feature",
        area="help_text_and_formatting",
        summary="Add help_section parameter to Option for custom help headings.",
        user_visible_behavior="Options with help_section='Auth' appear under 'Auth:' in help output.",
        rules=[
            "Option.__init__ accepts help_section: str | None = None.",
            "Command.format_options groups options by help_section.",
            "Blank help_section falls back to default 'Options:' section.",
        ],
        edge_cases=["Empty string treated as None."],
        interactions_with_existing_features=["Interacts with HelpFormatter.section."],
        new_public_names=["help_section"],
        target_files=["src/click/core.py"],
    )


def test_instruction_writer_rejects_code_blocks_and_test_mentions() -> None:
    bad_code = "# Title\n\n```python\nx = 1\n```\n" + ("word " * 40)
    bad_mention = "# Title\n\nThis feature must pass pytest and Harbor checks.\n" + ("word " * 40)
    good = (
        "# Add `help_section` to `click.Option`\n\n"
        "Add an optional `help_section: str | None = None` parameter to `click.Option`.\n\n"
        "## Requirements\n"
        "- Store `self.help_section` on the `Option` instance.\n"
        "- Group options sharing a non-empty `help_section` under a matching section header.\n"
        "- Treat empty or whitespace-only values as unset.\n"
    )
    provider = FakeProvider([bad_code, bad_mention, good])
    out = write_instruction(provider, _idea())
    assert "```" not in out
    assert "help_section" in out
    assert len(provider.calls) == 3


def test_apply_edits_success_missing_and_duplicate(tmp_path: Path) -> None:
    target = tmp_path / "src" / "mod.py"
    target.parent.mkdir(parents=True)
    target.write_text("def greet():\n    return 'hi'\n\ndef dup():\n    x = 1\n    x = 1\n", encoding="utf-8")

    modified = apply_edits(
        tmp_path,
        [EditBlock(file="src/mod.py", search="    return 'hi'", replace="    return 'hello'")],
    )
    assert modified == ["src/mod.py"]
    assert "return 'hello'" in target.read_text(encoding="utf-8")

    # Missing search text -> EDIT_NOT_APPLICABLE
    with pytest.raises(EditNotApplicableError, match="EDIT_NOT_APPLICABLE"):
        apply_edits(tmp_path, [{"file": "src/mod.py", "search": "nonexistent", "replace": "y"}])

    # Duplicate search text -> EDIT_NOT_APPLICABLE
    with pytest.raises(EditNotApplicableError, match="EDIT_NOT_APPLICABLE"):
        apply_edits(tmp_path, [{"file": "src/mod.py", "search": "    x = 1", "replace": "    x = 2"}])


def test_generate_solution_with_worktree_and_fake_provider(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "click").mkdir(parents=True)
    core_file = repo / "src" / "click" / "core.py"
    core_file.write_text("class Option:\n    def __init__(self, hidden=False):\n        self.hidden = hidden\n", encoding="utf-8")

    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    base_commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    edits = [
        {
            "file": "src/click/core.py",
            "search": "    def __init__(self, hidden=False):\n        self.hidden = hidden",
            "replace": "    def __init__(self, hidden=False, help_section=None):\n        self.hidden = hidden\n        self.help_section = help_section",
        }
    ]
    provider = FakeProvider([json.dumps(edits)])
    artifact = generate_solution(
        provider=provider,
        repo_dir=repo,
        base_commit=base_commit,
        idea=_idea(),
        instruction_text="Add help_section=None to Option.",
        worktree_dir=tmp_path / "wt",
    )
    assert "+        self.help_section = help_section" in artifact.patch_text
    assert artifact.modified_files == ["src/click/core.py"]
    assert not (tmp_path / "wt").exists()


def test_generate_tests_validates_determinism_and_isolation() -> None:
    bad_net = "import requests\ndef test_a(): pass\ndef test_b(): pass\ndef test_c(): pass\n"
    bad_few = "import click\ndef test_only_one(): assert True\n"
    good = (
        "```python\n"
        "import click\n"
        "from click.testing import CliRunner\n\n"
        "def test_one():\n    assert CliRunner()\n\n"
        "def test_two():\n    assert True\n\n"
        "def test_three():\n    assert True\n"
        "```"
    )
    provider = FakeProvider([bad_net, bad_few, good])
    code = generate_tests(
        provider=provider,
        instruction_text="Add help_section to Option.",
        new_public_names=["help_section"],
        import_paths=["click.Option"],
        style_sample_test="def test_sample(runner): pass",
    )
    assert "def test_three" in code
    assert "```" not in code
    assert len(provider.calls) == 3

    # Verify test_generator.py never reads solution or patch files
    tg_src = Path("docimast/generators/test_generator.py").read_text(encoding="utf-8")
    assert "solution_generator" not in tg_src
    assert "solution.patch" not in tg_src
    assert "solve.sh" not in tg_src
    assert ".patch" not in tg_src
