"""Ollama local LLM provider implementation."""

from __future__ import annotations

import os
from typing import Any

import requests

from docimast.evidence.logger import EvidenceLogger, redact_secrets
from docimast.providers.base import LLMProvider, ProviderError


class OllamaProvider(LLMProvider):
    """Provider backed by a local Ollama HTTP API."""

    provider_name = "ollama"

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        evidence_logger: EvidenceLogger | None = None,
        max_json_retries: int = 2,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(model=model, evidence_logger=evidence_logger, max_json_retries=max_json_retries)
        resolved_url = (
            base_url if base_url is not None else os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
        ).strip()
        self._base_url = resolved_url.rstrip("/")
        self._timeout = timeout

    def _call_raw(
        self,
        system: str,
        user: str,
        temperature: float,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "options": {"temperature": temperature},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if json_schema is not None:
            payload["format"] = "json"

        try:
            resp = requests.post(
                f"{self._base_url}/api/chat",
                json=payload,
                timeout=self._timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            return str(data.get("message", {}).get("content", ""))
        except Exception as exc:
            raise ProviderError(redact_secrets(f"Ollama call failed: {exc}")) from exc
