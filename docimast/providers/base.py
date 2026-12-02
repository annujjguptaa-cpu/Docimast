"""Unified LLM provider interface with JSON fence stripping, retries, and logging."""

from __future__ import annotations

import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any

from docimast.evidence.logger import EvidenceLogger, redact_secrets

logger = logging.getLogger(__name__)

_FENCED_BLOCK_RE = re.compile(
    r"^\s*```(?:json)?\s*\r?\n(.*?)\r?\n```\s*$",
    re.DOTALL | re.IGNORECASE,
)
_INLINE_FENCE_RE = re.compile(
    r"```(?:json)?\s*\r?\n(.*?)\r?\n```",
    re.DOTALL | re.IGNORECASE,
)


class ProviderError(RuntimeError):
    """Base error raised by LLM providers."""


class ProviderJSONError(ProviderError):
    """Raised when a provider fails to return valid JSON after retries."""


def strip_json_fences(text: str) -> str:
    """Strip markdown code fences from an LLM JSON response if present."""
    stripped = text.strip()
    exact = _FENCED_BLOCK_RE.match(stripped)
    if exact:
        return exact.group(1).strip()

    embedded = _INLINE_FENCE_RE.search(stripped)
    if embedded:
        return embedded.group(1).strip()

    return stripped


def _validate_json_response(raw_text: str, json_schema: dict[str, Any]) -> tuple[str, Any]:
    """Parse ``raw_text`` (after fence stripping) and validate basic schema constraints."""
    cleaned = strip_json_fences(raw_text)
    parsed = json.loads(cleaned)

    expected_type = json_schema.get("type")
    if expected_type == "object" and not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
    if expected_type == "array" and not isinstance(parsed, list):
        raise ValueError(f"Expected JSON array, got {type(parsed).__name__}")

    required = json_schema.get("required")
    if isinstance(required, list) and isinstance(parsed, dict):
        missing = [k for k in required if k not in parsed]
        if missing:
            raise ValueError(f"Missing required JSON fields: {', '.join(missing)}")

    return cleaned, parsed


class LLMProvider(ABC):
    """Abstract base class for all Docimast LLM providers."""

    provider_name: str = "base"

    def __init__(
        self,
        model: str,
        evidence_logger: EvidenceLogger | None = None,
        max_json_retries: int = 2,
    ) -> None:
        if not model or not model.strip():
            raise ValueError("GENERATOR_MODEL must be non-empty.")
        self.model = model.strip()
        self.evidence_logger = evidence_logger
        self.max_json_retries = max_json_retries

    @abstractmethod
    def _call_raw(
        self,
        system: str,
        user: str,
        temperature: float,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        """Invoke the underlying provider API and return raw response text."""

    def chat(
        self,
        system: str,
        user: str,
        temperature: float = 0.2,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        """Send a chat prompt, retrying up to 2 times on invalid JSON when ``json_schema`` is given."""
        if json_schema is None:
            t0 = time.monotonic()
            try:
                raw = self._call_raw(system, user, temperature, json_schema=None)
            except Exception as exc:
                elapsed = time.monotonic() - t0
                if self.evidence_logger is not None:
                    self.evidence_logger.log_llm_call(
                        provider=self.provider_name,
                        model=self.model,
                        temperature=temperature,
                        system=system,
                        user=user,
                        raw_response="",
                        seconds=elapsed,
                        json_schema=None,
                        attempt=1,
                        error=str(exc),
                    )
                raise
            elapsed = time.monotonic() - t0
            if self.evidence_logger is not None:
                self.evidence_logger.log_llm_call(
                    provider=self.provider_name,
                    model=self.model,
                    temperature=temperature,
                    system=system,
                    user=user,
                    raw_response=raw,
                    seconds=elapsed,
                    json_schema=None,
                    attempt=1,
                    parsed_result=raw,
                )
            return raw

        current_user = user
        last_error = "unknown JSON error"
        total_attempts = 1 + self.max_json_retries

        for attempt in range(1, total_attempts + 1):
            t0 = time.monotonic()
            try:
                raw = self._call_raw(system, current_user, temperature, json_schema=json_schema)
            except Exception as exc:
                elapsed = time.monotonic() - t0
                if self.evidence_logger is not None:
                    self.evidence_logger.log_llm_call(
                        provider=self.provider_name,
                        model=self.model,
                        temperature=temperature,
                        system=system,
                        user=current_user,
                        raw_response="",
                        seconds=elapsed,
                        json_schema=json_schema,
                        attempt=attempt,
                        error=str(exc),
                    )
                raise
            elapsed = time.monotonic() - t0

            try:
                cleaned, parsed_obj = _validate_json_response(raw, json_schema)
                if self.evidence_logger is not None:
                    self.evidence_logger.log_llm_call(
                        provider=self.provider_name,
                        model=self.model,
                        temperature=temperature,
                        system=system,
                        user=current_user,
                        raw_response=raw,
                        seconds=elapsed,
                        json_schema=json_schema,
                        attempt=attempt,
                        parsed_result=parsed_obj if json_schema is not None else cleaned,
                    )
                return cleaned
            except (ValueError, json.JSONDecodeError) as exc:
                last_error = redact_secrets(str(exc))
                if self.evidence_logger is not None:
                    self.evidence_logger.log_llm_call(
                        provider=self.provider_name,
                        model=self.model,
                        temperature=temperature,
                        system=system,
                        user=current_user,
                        raw_response=raw,
                        seconds=elapsed,
                        json_schema=json_schema,
                        attempt=attempt,
                        error=last_error,
                    )
                logger.warning(
                    "Invalid JSON from %s/%s (attempt %d/%d): %s",
                    self.provider_name,
                    self.model,
                    attempt,
                    total_attempts,
                    last_error,
                )
                if attempt < total_attempts:
                    current_user = (
                        f"{user}\n\n"
                        f"[Retry {attempt}/{self.max_json_retries}] Your previous response was not valid JSON "
                        f"({last_error}). Return ONLY valid JSON matching the requested schema."
                    )

        raise ProviderJSONError(
            f"{self.provider_name}/{self.model} failed to return valid JSON after "
            f"{total_attempts} attempts: {last_error}"
        )

    def chat_json(
        self,
        system: str,
        user: str,
        temperature: float = 0.2,
        json_schema: dict[str, Any] | None = None,
    ) -> Any:
        """Convenience wrapper returning parsed JSON from ``chat``."""
        schema = json_schema if json_schema is not None else {"type": "object"}
        text = self.chat(system, user, temperature=temperature, json_schema=schema)
        return json.loads(text)
