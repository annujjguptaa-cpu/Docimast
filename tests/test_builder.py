"""Unit tests for docimast.generators.test_lists and docimast.packaging.builder."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from docimast.generators.test_lists import TestListError, generate_test_lists
from docimast.packaging.builder import build_package
from docimast.planner.proposer import FeatureIdea


def _write_xml(path: Path, cases: list[tuple[str, str, bool]]) -> None:
    items = []
    for cls, name, passed in cases:
        if passed:
            items.append(f'<testcase classname="{cls}" name="{name}" time="0.01" />')
        else:
            items.append(
                f'<testcase classname="{cls}" name="{name}" time="0.01"><failure message="fail">err</failure></testcase>'
            )
    path.write_text(
        f'<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite tests="{len(cases)}">'
        + "".join(items)
        + "</testsuite></testsuites>",
        encoding="utf-8",
    )


def test_generate_test_lists_success_and_rejections(tmp_path: Path) -> None:
    def good_probe(base_commit: str, patch: str, tests: str, work: Path):
        p1, p2, p3, p4 = work / "b_full.xml", work / "b_feat.xml", work / "p_feat.xml", work / "p_full.xml"
        _write_xml(p1, [("tests.test_commands", "test_old1", True), ("tests.test_commands", "test_old2", True)])
        _write_xml(
            p2,
            [
                ("test_feature", "test_f1", False),
                ("test_feature", "test_f2", False),
                ("test_feature", "test_f3", False),
            ],
        )
        _write_xml(
            p3,
            [
                ("test_feature", "test_f1", True),
                ("test_feature", "test_f2", True),
                ("test_feature", "test_f3", True),
            ],
        )
        _write_xml(p4, [("tests.test_commands", "test_old1", True), ("tests.test_commands", "test_old2", True)])
        return p1, p2, p3, p4

    res = generate_test_lists("a" * 40, "diff", "def test_f1(): pass", tmp_path / "w1", probe_runner=good_probe)
    assert res.fail_to_pass == ["test_feature.py::test_f1", "test_feature.py::test_f2", "test_feature.py::test_f3"]
    assert res.pass_to_pass == ["tests/test_commands.py::test_old1", "tests/test_commands.py::test_old2"]

    # TOO_FEW_TESTS
    def too_few_probe(base_commit: str, patch: str, tests: str, work: Path):
        p1, p2, p3, p4 = work / "b_full.xml", work / "b_feat.xml", work / "p_feat.xml", work / "p_full.xml"
        _write_xml(p1, [("tests.test_commands", "test_old1", True)])
        _write_xml(p2, [("test_feature", "test_f1", False), ("test_feature", "test_f2", True)])
        _write_xml(p3, [("test_feature", "test_f1", True), ("test_feature", "test_f2", True)])
        _write_xml(p4, [("tests.test_commands", "test_old1", True)])
        return p1, p2, p3, p4

    with pytest.raises(TestListError) as exc_few:
        generate_test_lists("a" * 40, "diff", "code", tmp_path / "w2", probe_runner=too_few_probe)
    assert exc_few.value.reason_code == "TOO_FEW_TESTS"

    # TESTS_FAIL_WITH_SOLUTION
    def fail_sol_probe(base_commit: str, patch: str, tests: str, work: Path):
        p1, p2, p3, p4 = work / "b_full.xml", work / "b_feat.xml", work / "p_feat.xml", work / "p_full.xml"
        _write_xml(p1, [("tests.test_commands", "test_old1", True)])
        _write_xml(p2, [("test_feature", "test_f1", False), ("test_feature", "test_f2", False), ("test_feature", "test_f3", False)])
        _write_xml(p3, [("test_feature", "test_f1", True), ("test_feature", "test_f2", False), ("test_feature", "test_f3", True)])
        _write_xml(p4, [("tests.test_commands", "test_old1", True)])
        return p1, p2, p3, p4

    with pytest.raises(TestListError) as exc_sol:
        generate_test_lists("a" * 40, "diff", "code", tmp_path / "w3", probe_runner=fail_sol_probe)
    assert exc_sol.value.reason_code == "TESTS_FAIL_WITH_SOLUTION"

    # REGRESSION
    def reg_probe(base_commit: str, patch: str, tests: str, work: Path):
        p1, p2, p3, p4 = work / "b_full.xml", work / "b_feat.xml", work / "p_feat.xml", work / "p_full.xml"
        _write_xml(p1, [("tests.test_commands", "test_old1", True)])
        _write_xml(p2, [("test_feature", "test_f1", False), ("test_feature", "test_f2", False), ("test_feature", "test_f3", False)])
        _write_xml(p3, [("test_feature", "test_f1", True), ("test_feature", "test_f2", True), ("test_feature", "test_f3", True)])
        _write_xml(p4, [("tests.test_commands", "test_old1", False)])
        return p1, p2, p3, p4

    with pytest.raises(TestListError) as exc_reg:
        generate_test_lists("a" * 40, "diff", "code", tmp_path / "w4", probe_runner=reg_probe)
    assert exc_reg.value.reason_code == "REGRESSION"


def test_build_package_matches_hand_task_layout(tmp_path: Path) -> None:
    idea = FeatureIdea(
        title="Case fallback",
        kind="new_feature",
        area="parameter_types_and_conversion",
        summary="Add case_insensitive_fallback to Choice.",
        user_visible_behavior="Falls back to case-insensitive match.",
    )
    pkg_dir = build_package(
        task_id="task_001",
        idea=idea,
        instruction="# Add fallback\n\nDetailed specification.\n",
        patch="diff --git a/src/click/types.py b/src/click/types.py\n",
        tests="def test_a(): pass\n",
        lists={"fail_to_pass": ["test_feature.py::test_a"], "pass_to_pass": ["tests/test_commands.py::test_old"]},
        out_dir=tmp_path / "tasks",
    )

    hand_files = sorted(
        p.relative_to("tasks_manual/hand_task_001").as_posix()
        for p in Path("tasks_manual/hand_task_001").rglob("*")
        if p.is_file() and p.name != "validation.json" and "__pycache__" not in p.parts
    )
    built_files = sorted(p.relative_to(pkg_dir).as_posix() for p in pkg_dir.rglob("*") if p.is_file())
    assert built_files == hand_files

    assert b"\r\n" not in (pkg_dir / "solution" / "solve.sh").read_bytes()
    assert b"\r\n" not in (pkg_dir / "tests" / "test.sh").read_bytes()
    assert "less" in (pkg_dir / "environment" / "Dockerfile").read_text(encoding="utf-8")
    toml_txt = (pkg_dir / "task.toml").read_text(encoding="utf-8")
    assert 'task_id = "task_001"' in toml_txt
    assert 'area = "parameter_types_and_conversion"' in toml_txt
    assert 'kind = "new_feature"' in toml_txt
    assert len(json.loads((pkg_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))) == 1
