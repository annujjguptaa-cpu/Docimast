"""LLM feature proposer for a single Click capability area."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from docimast.analysis.capability_map import CapabilityArea, PublicSymbol
from docimast.providers.base import LLMProvider

logger = logging.getLogger(__name__)

DEFAULT_EXAMPLES_PATH = Path(__file__).resolve().parents[2] / "examples" / "ideas.json"

IDEA_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "title",
        "kind",
        "area",
        "summary",
        "user_visible_behavior",
        "rules",
        "edge_cases",
        "interactions_with_existing_features",
        "new_public_names",
        "target_files",
    ],
}

_SIZE_GUIDANCE: dict[str, str] = {
    "small": (
        "Target a SMALL, crisp feature (touches 1-2 files, 3-5 clear behavioral rules, "
        "focused API surface)."
    ),
    "rule_heavy": (
        "Target a RULE-HEAVY feature (6-10 explicit validation/precedence/formatting rules "
        "and multiple edge cases across inputs or defaults)."
    ),
    "interaction_heavy": (
        "Target an INTERACTION-HEAVY feature that explicitly coordinates at least 2-3 existing "
        "Click mechanisms (e.g. Context, Option/ParameterSource, Group, formatting, or exceptions)."
    ),
}


@dataclass
class FeatureIdea:
    """Structured feature proposal produced by the planner."""

    title: str
    kind: str
    area: str
    summary: str
    user_visible_behavior: str
    rules: list[str] = field(default_factory=list)
    edge_cases: list[str] = field(default_factory=list)
    interactions_with_existing_features: list[str] = field(default_factory=list)
    new_public_names: list[str] = field(default_factory=list)
    target_files: list[str] = field(default_factory=list)
    size_profile: str = "small"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-ready dict."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], default_area: str = "", size_profile: str = "small") -> "FeatureIdea":
        """Construct a ``FeatureIdea`` from parsed JSON output."""

        def _as_str_list(val: Any) -> list[str]:
            if isinstance(val, list):
                return [str(x).strip() for x in val if str(x).strip()]
            if isinstance(val, str) and val.strip():
                return [val.strip()]
            return []

        return cls(
            title=str(data.get("title", "")).strip(),
            kind=str(data.get("kind", "")).strip(),
            area=str(data.get("area", default_area)).strip() or default_area,
            summary=str(data.get("summary", "")).strip(),
            user_visible_behavior=str(data.get("user_visible_behavior", "")).strip(),
            rules=_as_str_list(data.get("rules")),
            edge_cases=_as_str_list(data.get("edge_cases")),
            interactions_with_existing_features=_as_str_list(
                data.get("interactions_with_existing_features")
            ),
            new_public_names=_as_str_list(data.get("new_public_names")),
            target_files=_as_str_list(data.get("target_files")),
            size_profile=size_profile,
        )


def _load_examples(examples_path: Path | None) -> list[dict[str, Any]]:
    path = examples_path if examples_path is not None else DEFAULT_EXAMPLES_PATH
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, list) else []


def _format_area_signatures(area: CapabilityArea, public_api: list[PublicSymbol], limit: int = 35) -> str:
    area_names = set(area.public_api)
    matched = [s for s in public_api if s.name in area_names]
    lines = [f"- {s.file}:{s.line}: {s.signature}" for s in matched[:limit]]
    return "\n".join(lines) if lines else "(no signatures extracted)"


def propose_idea(
    provider: LLMProvider,
    area: CapabilityArea,
    public_api: list[PublicSymbol],
    *,
    size_profile: str = "small",
    accepted_ideas: list[FeatureIdea] | None = None,
    rejected_notes: list[str] | None = None,
    examples_path: Path | None = None,
    temperature: float = 0.5,
) -> FeatureIdea:
    """Ask ``provider`` for ONE feature idea in ``area`` returned as a ``FeatureIdea``."""
    examples = _load_examples(examples_path)
    size_text = _SIZE_GUIDANCE.get(size_profile, _SIZE_GUIDANCE["small"])
    sigs_block = _format_area_signatures(area, public_api)
    existing_names = sorted({s.name.split(".")[-1] for s in public_api})

    accepted_block = "None yet."
    if accepted_ideas:
        accepted_block = "\n".join(
            f"- [{i.area}] {i.title} (names: {', '.join(i.new_public_names)})"
            for i in accepted_ideas
        )

    rejected_block = "None."
    if rejected_notes:
        rejected_block = "\n".join(f"- {note}" for note in rejected_notes[-8:])

    system_prompt = (
        "You are a senior Python library designer creating benchmark feature-development tasks "
        "for pallets/click (Click 8.5.1). Always respond with ONLY a single valid JSON object "
        "matching the required fields."
    )

    user_prompt = (
        f"Propose ONE realistic, genuinely useful feature or intentional behavior change for "
        f"pallets/click in the capability area '{area.area_id}' ({area.name}).\n\n"
        f"Area description: {area.description}\n"
        f"Area modules: {', '.join(area.modules)}\n"
        f"Related existing tests: {', '.join(area.related_tests[:8])}\n\n"
        f"Selected existing public API signatures in this area:\n{sigs_block}\n\n"
        f"Size & complexity target: {size_text}\n\n"
        "STRICT RULES:\n"
        "1. kind MUST be ONLY 'new_feature' or 'behavior_change'. NO bug fixes, NO pure refactors, "
        "NO security exploits or malware.\n"
        "2. Must be self-contained inside pallets/click with ZERO network access and ZERO real credentials.\n"
        "3. Every entry in new_public_names MUST be genuinely new and ABSENT from existing Click public names.\n"
        "   Existing short names sample (do NOT reuse as new_public_names): "
        f"{', '.join(existing_names[:80])}\n"
        "4. Prefer ideas that combine at least two existing Click behaviors cleanly.\n"
        "5. Do NOT propose 'default_command' on click.Group (already used elsewhere), and do NOT repeat "
        "the examples below or previously accepted/rejected ideas.\n\n"
        f"Already accepted ideas:\n{accepted_block}\n\n"
        f"Recently rejected attempts (avoid repeating):\n{rejected_block}\n\n"
        f"Hand-written example ideas for style and structure (do NOT copy these):\n"
        f"{json.dumps(examples, indent=2)}\n\n"
        "Return ONLY JSON with exact keys:\n"
        "title, kind ('new_feature' or 'behavior_change'), area (set to "
        f"'{area.area_id}'), summary, user_visible_behavior, rules (list of strings), "
        "edge_cases (list of strings), interactions_with_existing_features (list of strings), "
        "new_public_names (list of strings), target_files (list of repo-relative paths under src/click/)."
    )

    data = provider.chat_json(
        system=system_prompt,
        user=user_prompt,
        temperature=temperature,
        json_schema=IDEA_JSON_SCHEMA,
    )
    idea = FeatureIdea.from_dict(data, default_area=area.area_id, size_profile=size_profile)
    # Normalize area to the assigned area_id so scheduler guarantees hold
    idea.area = area.area_id
    return idea
