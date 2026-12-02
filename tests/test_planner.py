"""Unit tests for docimast.planner (proposer, variation, novelty, pipeline)."""

from __future__ import annotations

import json
from pathlib import Path

from docimast.analysis.capability_map import build_capability_map
from docimast.evidence.logger import EvidenceLogger
from docimast.planner.novelty import check_novelty
from docimast.planner.pipeline import plan_ideas
from docimast.planner.proposer import FeatureIdea
from docimast.planner.variation import AreaScheduler, compute_similarity, evaluate_variation
from docimast.providers import FakeProvider


def _sample_idea(
    title: str = "Option deprecation sunset warning",
    kind: str = "new_feature",
    area: str = "option_and_argument_parsing",
    new_names: list[str] | None = None,
    rules: list[str] | None = None,
    files: list[str] | None = None,
) -> FeatureIdea:
    return FeatureIdea(
        title=title,
        kind=kind,
        area=area,
        summary="Add sunset version warning metadata on options.",
        user_visible_behavior="Prints sunset notice when option is passed.",
        rules=rules
        or [
            "Option accepts sunset_version: str | None = None.",
            "Passing the option emits warning mentioning sunset_version.",
            "Help text appends sunset_version tag when non-empty.",
        ],
        edge_cases=["Empty string raises ValueError."],
        interactions_with_existing_features=["Combines Option.deprecated and Context formatting."],
        new_public_names=new_names if new_names is not None else ["sunset_version"],
        target_files=files or ["src/click/core.py"],
    )


def test_area_scheduler_round_robin_no_reuse() -> None:
    cap = build_capability_map(Path("vendor/click"))
    sched = AreaScheduler(cap.areas)
    first_cycle = [sched.next_area().area_id for _ in range(len(cap.areas))]
    assert len(set(first_cycle)) == len(cap.areas)


def test_variation_rejects_too_similar_and_out_of_scope() -> None:
    accepted = [_sample_idea()]
    duplicate = _sample_idea(title="Option deprecation sunset tag")
    classifier_provider = FakeProvider(
        [json.dumps({"classification": "new_feature", "is_in_scope": True, "reason": "valid"})]
    )
    decision = evaluate_variation(duplicate, accepted, classifier_provider, similarity_threshold=0.55)
    assert decision.accepted is False
    assert decision.reason_code == "TOO_SIMILAR"
    assert compute_similarity(duplicate, accepted[0]) >= 0.55

    # Bug-fix kind rejected immediately as OUT_OF_SCOPE
    bug_fix = _sample_idea(title="Fix crash on None", kind="bug_fix", new_names=["fix_none"])
    res_bug = evaluate_variation(bug_fix, accepted, FakeProvider([]))
    assert res_bug.accepted is False
    assert res_bug.reason_code == "OUT_OF_SCOPE"

    # Classifier-flagged pure refactor rejected as OUT_OF_SCOPE
    refactor_idea = _sample_idea(title="Reorganize internal helper", kind="behavior_change", new_names=["helper_x"])
    refactor_classifier = FakeProvider(
        [json.dumps({"classification": "pure_refactor", "is_in_scope": False, "reason": "internal only"})]
    )
    res_ref = evaluate_variation(refactor_idea, accepted, refactor_classifier)
    assert res_ref.accepted is False
    assert res_ref.reason_code == "OUT_OF_SCOPE"


def test_novelty_rejects_existing_name_and_accepts_novel(tmp_path: Path) -> None:
    cap = build_capability_map(Path("vendor/click"))
    base_commit = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"

    existing_idea = _sample_idea(
        title="Add Choice helper",
        new_names=["Choice", "get_help_spec"],
    )
    res_existing = check_novelty(
        existing_idea,
        Path("vendor/click"),
        base_commit,
        cap.public_name_set(),
        run_dir=tmp_path / "run_nov",
        fetch_upstream=False,
    )
    assert res_existing.is_novel is False
    assert res_existing.reason_code == "ALREADY_EXISTS"
    assert res_existing.log_path is not None and res_existing.log_path.is_file()

    novel_idea = _sample_idea(
        title="Add quantum_flux_bar option",
        new_names=["quantum_flux_bar"],
    )
    res_novel = check_novelty(
        novel_idea,
        Path("vendor/click"),
        base_commit,
        cap.public_name_set(),
        run_dir=tmp_path / "run_nov",
        fetch_upstream=False,
    )
    assert res_novel.is_novel is True
    assert res_novel.reason_code is None


def test_plan_ideas_pipeline_with_fake_provider(tmp_path: Path) -> None:
    cap = build_capability_map(Path("vendor/click"))
    responses: list[str] = []
    for idx in range(5):
        area_id = cap.areas[idx].area_id
        idea = _sample_idea(
            title=f"Unique Docimast Feature {idx} ({area_id})",
            kind="new_feature" if idx % 2 == 0 else "behavior_change",
            area=area_id,
            new_names=[f"docimast_unique_feat_{idx}"],
            rules=[
                f"Distinct rule alpha_{idx} for capability {area_id}.",
                f"Distinct rule beta_{idx} controls output format_{idx}.",
                f"Distinct rule gamma_{idx} interacts with behavior_{idx}.",
            ],
            files=[f"src/click/mod_{idx}.py"],
        )
        responses.append(json.dumps(idea.to_dict()))
        responses.append(
            json.dumps({"classification": idea.kind, "is_in_scope": True, "reason": "distinct feature"})
        )

    ev = EvidenceLogger(tmp_path / "run_plan")
    provider = FakeProvider(responses, evidence_logger=ev)
    summary = plan_ideas(
        provider=provider,
        click_repo_dir=Path("vendor/click"),
        target_config_path=Path("config/target.yaml"),
        run_dir=tmp_path / "run_plan",
        count=5,
        fetch_upstream=False,
    )
    assert summary["count"] == 5
    areas = [item["area"] for item in summary["ideas"]]
    assert len(set(areas)) == 5
    assert all(item["kind"] in ("new_feature", "behavior_change") for item in summary["ideas"])
