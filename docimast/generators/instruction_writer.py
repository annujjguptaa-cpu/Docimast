"""Generate clear, leak-free instruction.md requirement documents from FeatureIdea."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from docimast.analysis.capability_map import PublicSymbol
from docimast.planner.proposer import FeatureIdea
from docimast.providers.base import LLMProvider

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"```")
_FORBIDDEN_MENTIONS_RE = re.compile(
    r"\b(harbor|reference solution|solution\.patch|solve\.sh|pytest|fail_to_pass|pass_to_pass|unit test|test suite)\b",
    re.IGNORECASE,
)


def _relevant_signatures(idea: FeatureIdea, public_api: list[PublicSymbol], limit: int = 25) -> str:
    """Select existing API signatures from files touched by ``idea`` for naming accuracy."""
    target_files = set(idea.target_files)
    matched = [s for s in public_api if s.file in target_files]
    if not matched:
        matched = public_api[:limit]
    lines = [f"- {s.file}:{s.line}: {s.signature}" for s in matched[:limit]]
    return "\n".join(lines)


def _validate_instruction(text: str) -> str | None:
    """Return an error reason if ``text`` violates instruction rules, else None."""
    stripped = text.strip()
    if len(stripped) < 120:
        return "instruction is too short"
    if _CODE_FENCE_RE.search(stripped):
        return "instruction contains a markdown code block (```)"
    match = _FORBIDDEN_MENTIONS_RE.search(stripped)
    if match:
        return f"instruction mentions forbidden benchmark/test term: {match.group(1)!r}"
    return None


def write_instruction(
    provider: LLMProvider,
    idea: FeatureIdea,
    public_api: list[PublicSymbol] | None = None,
    *,
    temperature: float = 0.2,
    max_attempts: int = 3,
) -> str:
    """Generate a precise ``instruction.md`` requirement specification without code or hints."""
    sigs_block = _relevant_signatures(idea, public_api or [])

    system_prompt = (
        "You are a technical specification writer for pallets/click (Python). "
        "Write a clear, self-contained feature requirement specification in Markdown prose and bullet lists. "
        "CRITICAL CONSTRAINTS:\n"
        "- Include NO code blocks (never use ``` fences) and NO implementation hints.\n"
        "- Do NOT mention tests, test suites, pytest, reference solutions, patches, or Harbor.\n"
        "- State exact parameter names, class/method names, types, default values, return behavior, "
        "exact exception types and conditions (never write vague phrases like 'standard Python handling' — "
        "explicitly state whether invalid values raise TypeError/ValueError or are coerced/ignored), "
        "interactions, and edge cases so an engineer can implement the feature without guessing."
    )

    base_user_prompt = (
        f"Write the feature requirement document (instruction.md) for the following Click feature:\n\n"
        f"Title: {idea.title}\n"
        f"Kind: {idea.kind}\n"
        f"Summary: {idea.summary}\n"
        f"User-visible behavior: {idea.user_visible_behavior}\n"
        f"Target files (for your API naming context only; do not prescribe internal code): {idea.target_files}\n"
        f"New public names: {idea.new_public_names}\n"
        f"Behavioral rules:\n" + "\n".join(f"- {r}" for r in idea.rules) + "\n\n"
        f"Edge cases:\n" + "\n".join(f"- {e}" for e in idea.edge_cases) + "\n\n"
        f"Interactions with existing features:\n"
        + "\n".join(f"- {x}" for x in idea.interactions_with_existing_features)
        + "\n\n"
        f"Relevant existing public API signatures in target files:\n{sigs_block}\n\n"
        "Format with a clear title heading (# ...), a short overview paragraph, and numbered/bulleted "
        "Requirements sections covering: public API names/signatures/defaults (in prose/inline backticks, "
        "NO fenced code blocks), runtime behavior, error handling, interactions, and edge cases. "
        "Return ONLY the Markdown document text."
    )

    current_user = base_user_prompt
    last_issue = "unknown validation issue"

    for attempt in range(1, max_attempts + 1):
        raw = provider.chat(
            system=system_prompt,
            user=current_user,
            temperature=temperature,
            json_schema=None,
        )
        cleaned = raw.strip() + "\n"
        issue = _validate_instruction(cleaned)
        if issue is None:
            return cleaned

        last_issue = issue
        logger.warning("Generated instruction rejected on attempt %d/%d: %s", attempt, max_attempts, issue)
        current_user = (
            f"{base_user_prompt}\n\n"
            f"[Retry] Previous draft was rejected because: {issue}. "
            "Rewrite cleanly with NO fenced code blocks (```) and NO mention of tests, solutions, or Harbor."
        )

    raise ValueError(f"Failed to generate valid instruction.md after {max_attempts} attempts: {last_issue}")
