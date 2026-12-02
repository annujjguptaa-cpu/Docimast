"""Anthropic Claude LLM provider implementation."""

from __future__ import annotations

import os
from typing import Any

from docimast.evidence.logger import EvidenceLogger, redact_secrets
from docimast.providers.base import LLMProvider, ProviderError


class AnthropicProvider(LLMProvider):
    """Provider backed by the official Anthropic Python SDK."""

    provider_name = "anthropic"

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        evidence_logger: EvidenceLogger | None = None,
        max_json_retries: int = 2,
        max_tokens: int = 4096,
    ) -> None:
        super().__init__(model=model, evidence_logger=evidence_logger, max_json_retries=max_json_retries)
        resolved_key = (api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")).strip()
        if not resolved_key:
            raise ProviderError("ANTHROPIC_API_KEY is not set.")
        self._api_key = resolved_key
        self._max_tokens = max_tokens

    def _call_raw(
        self,
        system: str,
        user: str,
        temperature: float,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderError("anthropic package is not installed.") from exc

        try:
            client = anthropic.Anthropic(api_key=self._api_key)
            resp = client.messages.create(
                model=self.model,
                max_tokens=self._max_tokens,
                temperature=temperature,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
            parts = [getattr(block, "text", "") for block in resp.content if getattr(block, "type", "") == "text"]
            return "\n".join(parts)
        except Exception as exc:
            raise ProviderError(redact_secrets(f"Anthropic call failed: {exc}")) from exc
