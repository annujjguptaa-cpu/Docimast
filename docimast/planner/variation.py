"""Variation, similarity filtering, and scope classification for proposed feature ideas."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from docimast.analysis.capability_map import CapabilityArea
from docimast.planner.proposer import FeatureIdea
from docimast.providers.base import LLMProvider

logger = logging.getLogger(__name__)

SIZE_PROFILES: tuple[str, ...] = ("small", "rule_heavy", "interaction_heavy")
_TOKEN_RE = re.compile(r"[a-z0-9_]{3,}")
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "when", "into",
    "must", "will", "not", "are", "all", "any", "only", "also", "other",
    "true", "false", "none", "value", "values", "click", "command", "option",
})

CLASSIFIER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["classification", "is_in_scope", "reason"],
}


@dataclass
class VariationDecision:
    """Result of evaluating a proposed idea for scope and novelty against accepted ideas."""

    accepted: bool
    reason_code: str | None
    similarity: float
    details: str


class AreaScheduler:
    """Round-robin scheduler ensuring no capability area is reused until all are used."""

    def __init__(self, areas: list[CapabilityArea]) -> None:
        if not areas:
            raise ValueError("Capability area list must not be empty.")
        self._areas = list(areas)
        self._cursor = 0
        self._used_in_cycle: set[str] = set()

    def next_area(self) -> CapabilityArea:
        """Return the next unused capability area, resetting only after all are used."""
        if len(self._used_in_cycle) >= len(self._areas):
            self._used_in_cycle.clear()

        for offset in range(len(self._areas)):
            idx = (self._cursor + offset) % len(self._areas)
            area = self._areas[idx]
            if area.area_id not in self._used_in_cycle:
                self._used_in_cycle.add(area.area_id)
                self._cursor = (idx + 1) % len(self._areas)
                return area

        # Unreachable because _used_in_cycle is cleared when full
        return self._areas[0]


def size_for_slot(slot_index: int) -> str:
    """Return a balanced size profile ('small', 'rule_heavy', 'interaction_heavy') for ``slot_index``."""
    return SIZE_PROFILES[slot_index % len(SIZE_PROFILES)]


def _rule_tokens(idea: FeatureIdea) -> set[str]:
    """Extract normalized content tokens from rules and summary."""
    text = " ".join([*idea.rules, idea.summary]).lower()
    return {tok for tok in _TOKEN_RE.findall(text) if tok not in _STOPWORDS}


def _name_tokens(idea: FeatureIdea) -> set[str]:
    """Extract normalized identifier tokens from new_public_names and title."""
    raw = " ".join([*idea.new_public_names, idea.title]).lower()
    tokens = set(_TOKEN_RE.findall(raw))
    tokens.update(n.strip().lower() for n in idea.new_public_names if n.strip())
    return {t for t in tokens if t not in _STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def compute_similarity(idea_a: FeatureIdea, idea_b: FeatureIdea) -> float:
    """Compute similarity in [0, 1] from rule token overlap, file overlap, and name overlap."""
    rule_sim = _jaccard(_rule_tokens(idea_a), _rule_tokens(idea_b))
    file_sim = _jaccard(set(idea_a.target_files), set(idea_b.target_files))
    name_sim = _jaccard(_name_tokens(idea_a), _name_tokens(idea_b))
    return round(0.60 * rule_sim + 0.20 * file_sim + 0.20 * name_sim, 4)


def classify_scope(idea: FeatureIdea, provider: LLMProvider) -> tuple[bool, str]:
    """Reject bug fixes, pure refactors, or invalid kinds with ``OUT_OF_SCOPE``."""
    if idea.kind not in ("new_feature", "behavior_change"):
        return False, f"kind={idea.kind!r} is not new_feature or behavior_change"

    system_prompt = (
        "You are a strict benchmark scope classifier. Classify a Click proposal as one of: "
        "'new_feature', 'behavior_change', 'bug_fix', 'pure_refactor', or 'out_of_scope'. "
        "Respond with ONLY valid JSON."
    )
    user_prompt = (
        f"Title: {idea.title}\n"
        f"Declared kind: {idea.kind}\n"
        f"Summary: {idea.summary}\n"
        f"User-visible behavior: {idea.user_visible_behavior}\n"
        f"Rules: {idea.rules}\n\n"
        "Reject (is_in_scope=false) if this fixes an unintended crash/defect ('bug_fix'), "
        "only reorganizes internals without changing user-facing behavior ('pure_refactor'), "
        "or needs network/credentials/exploits ('out_of_scope').\n"
        "Return JSON with keys: classification, is_in_scope (bool), reason (str)."
    )
    resp = provider.chat_json(
        system=system_prompt,
        user=user_prompt,
        temperature=0.0,
        json_schema=CLASSIFIER_SCHEMA,
    )
    classification = str(resp.get("classification", "")).strip().lower()
    in_scope = bool(resp.get("is_in_scope", False))
    reason = str(resp.get("reason", "")).strip()

    if not in_scope or classification not in ("new_feature", "behavior_change"):
        return False, f"classifier={classification!r} ({reason})"
    return True, reason or "valid feature/behavior change"


def evaluate_variation(
    idea: FeatureIdea,
    accepted: list[FeatureIdea],
    provider: LLMProvider,
    similarity_threshold: float = 0.55,
) -> VariationDecision:
    """Check scope (``OUT_OF_SCOPE``) and similarity against accepted ideas (``TOO_SIMILAR``)."""
    in_scope, scope_detail = classify_scope(idea, provider)
    if not in_scope:
        logger.warning("Rejected idea '%s' as OUT_OF_SCOPE: %s", idea.title, scope_detail)
        return VariationDecision(
            accepted=False,
            reason_code="OUT_OF_SCOPE",
            similarity=0.0,
            details=scope_detail,
        )

    max_sim = 0.0
    closest_idea: FeatureIdea | None = None
    for prev in accepted:
        sim = compute_similarity(idea, prev)
        if sim > max_sim:
            max_sim = sim
            closest_idea = prev

    if closest_idea is not None and max_sim >= similarity_threshold:
        logger.warning(
            "Rejected idea '%s' as TOO_SIMILAR (score=%.4f >= %.4f) vs accepted idea '%s'. "
            "Candidate=%s | Accepted=%s",
            idea.title,
            max_sim,
            similarity_threshold,
            closest_idea.title,
            idea.to_dict(),
            closest_idea.to_dict(),
        )
        return VariationDecision(
            accepted=False,
            reason_code="TOO_SIMILAR",
            similarity=max_sim,
            details=f"similarity={max_sim:.4f} >= {similarity_threshold} vs '{closest_idea.title}'",
        )

    return VariationDecision(
        accepted=True,
        reason_code=None,
        similarity=max_sim,
        details=f"max_similarity={max_sim:.4f} (< {similarity_threshold})",
    )
