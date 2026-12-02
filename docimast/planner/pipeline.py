"""End-to-end feature idea planning pipeline (capability map -> propose -> vary -> novelty)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import yaml

from docimast.analysis.capability_map import build_capability_map
from docimast.planner.novelty import check_novelty
from docimast.planner.proposer import FeatureIdea, propose_idea
from docimast.planner.variation import AreaScheduler, evaluate_variation, size_for_slot
from docimast.providers.base import LLMProvider, ProviderError

logger = logging.getLogger(__name__)


def _read_base_commit(target_config_path: Path) -> str:
    data = yaml.safe_load(target_config_path.read_text(encoding="utf-8"))
    commit = data.get("base_commit") if isinstance(data, dict) else None
    if not isinstance(commit, str) or len(commit) != 40:
        raise ValueError(f"Invalid base_commit in {target_config_path}: {commit!r}")
    return commit


def plan_ideas(
    provider: LLMProvider,
    click_repo_dir: Path,
    target_config_path: Path,
    run_dir: Path,
    *,
    count: int = 5,
    max_attempts_per_slot: int = 4,
    similarity_threshold: float = 0.55,
    fetch_upstream: bool = True,
) -> dict[str, Any]:
    """Propose ``count`` distinct, novel, in-scope Click feature ideas across distinct areas."""
    cap_result = build_capability_map(click_repo_dir, run_dir=run_dir)
    base_commit = _read_base_commit(target_config_path)
    public_api_names = cap_result.public_name_set()

    scheduler = AreaScheduler(cap_result.areas)
    accepted: list[FeatureIdea] = []
    rejected: list[dict[str, Any]] = []
    rejected_notes: list[str] = []

    for slot in range(count):
        area = scheduler.next_area()
        size_profile = size_for_slot(slot)
        slot_accepted = False

        for attempt in range(1, max_attempts_per_slot + 1):
            try:
                idea = propose_idea(
                    provider=provider,
                    area=area,
                    public_api=cap_result.public_api,
                    size_profile=size_profile,
                    accepted_ideas=accepted,
                    rejected_notes=rejected_notes,
                    temperature=min(0.8, 0.4 + 0.1 * (attempt - 1)),
                )
            except ProviderError as exc:
                note = f"{area.area_id} attempt {attempt}: PROVIDER_ERROR ({exc})"
                rejected_notes.append(note)
                rejected.append({"area": area.area_id, "reason_code": "PROVIDER_ERROR", "details": str(exc)})
                continue

            var_decision = evaluate_variation(
                idea=idea,
                accepted=accepted,
                provider=provider,
                similarity_threshold=similarity_threshold,
            )
            if not var_decision.accepted:
                note = f"{idea.title}: {var_decision.reason_code} ({var_decision.details})"
                rejected_notes.append(note)
                rejected.append(
                    {
                        "title": idea.title,
                        "area": area.area_id,
                        "reason_code": var_decision.reason_code,
                        "details": var_decision.details,
                    }
                )
                continue

            nov_result = check_novelty(
                idea=idea,
                click_repo_dir=click_repo_dir,
                base_commit=base_commit,
                public_api_names=public_api_names,
                run_dir=run_dir,
                fetch_upstream=fetch_upstream,
            )
            if not nov_result.is_novel:
                note = f"{idea.title}: {nov_result.reason_code} ({nov_result.details})"
                rejected_notes.append(note)
                rejected.append(
                    {
                        "title": idea.title,
                        "area": area.area_id,
                        "reason_code": nov_result.reason_code,
                        "details": nov_result.details,
                    }
                )
                continue

            accepted.append(idea)
            slot_accepted = True
            logger.info("Accepted idea %d/%d [%s/%s]: %s", len(accepted), count, area.area_id, size_profile, idea.title)
            break

        if not slot_accepted:
            raise RuntimeError(
                f"Failed to produce an accepted idea for area '{area.area_id}' "
                f"within {max_attempts_per_slot} attempts."
            )

    planner_dir = Path(run_dir).resolve() / "planner"
    planner_dir.mkdir(parents=True, exist_ok=True)
    ideas_path = planner_dir / "ideas.json"
    summary = {
        "count": len(accepted),
        "ideas": [idea.to_dict() for idea in accepted],
        "rejected": rejected,
        "capability_map_path": str(cap_result.capability_map_path) if cap_result.capability_map_path else None,
        "public_api_path": str(cap_result.public_api_path) if cap_result.public_api_path else None,
    }
    ideas_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
