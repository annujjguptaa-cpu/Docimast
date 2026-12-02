"""Google Gemini LLM provider implementation."""

from __future__ import annotations

import os
import time
from typing import Any

from docimast.evidence.logger import EvidenceLogger, redact_secrets
from docimast.providers.base import LLMProvider, ProviderError


class GeminiProvider(LLMProvider):
    """Provider backed by the official ``google-genai`` SDK."""

    provider_name = "gemini"

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        evidence_logger: EvidenceLogger | None = None,
        max_json_retries: int = 2,
    ) -> None:
        super().__init__(model=model, evidence_logger=evidence_logger, max_json_retries=max_json_retries)
        resolved_key = (
            api_key
            if api_key is not None
            else (os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", ""))
        ).strip()
        if not resolved_key:
            raise ProviderError("GEMINI_API_KEY (or GOOGLE_API_KEY) is not set.")
        self._api_key = resolved_key

    def _call_raw(
        self,
        system: str,
        user: str,
        temperature: float,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise ProviderError("google-genai package is not installed.") from exc

        client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(timeout=60000),
        )
        config_kwargs: dict[str, Any] = {
            "system_instruction": system,
            "temperature": temperature,
        }
        if json_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            if "properties" in json_schema or "items" in json_schema:
                config_kwargs["response_json_schema"] = json_schema
        config = types.GenerateContentConfig(**config_kwargs)

        last_exc: Exception | None = None
        for attempt in range(4):
            try:
                resp = client.models.generate_content(
                    model=self.model,
                    contents=user,
                    config=config,
                )
                return resp.text or ""
            except Exception as exc:
                last_exc = exc
                msg = str(exc)
                if ("503" in msg or "429" in msg or "UNAVAILABLE" in msg) and attempt < 3:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise ProviderError(redact_secrets(f"Gemini call failed: {exc}")) from exc

        raise ProviderError(redact_secrets(f"Gemini call failed: {last_exc}")) from last_exc
