"""Factory for constructing the configured LLM provider from environment variables."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from docimast.evidence.logger import EvidenceLogger
from docimast.providers.anthropic_provider import AnthropicProvider
from docimast.providers.base import LLMProvider, ProviderError
from docimast.providers.fake_provider import FakeProvider
from docimast.providers.gemini_provider import GeminiProvider
from docimast.providers.ollama_provider import OllamaProvider

DEFAULT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def create_provider(
    provider_name: str | None = None,
    model: str | None = None,
    evidence_logger: EvidenceLogger | None = None,
    env_file: Path | None = None,
) -> LLMProvider:
    """Instantiate an ``LLMProvider`` from ``GENERATOR_PROVIDER`` and ``GENERATOR_MODEL``."""
    resolved_env = env_file if env_file is not None else DEFAULT_ENV_FILE
    if resolved_env.is_file():
        load_dotenv(resolved_env, override=False)

    chosen_provider = (
        provider_name if provider_name is not None else os.environ.get("GENERATOR_PROVIDER", "")
    ).strip().lower()
    chosen_model = (
        model if model is not None else os.environ.get("GENERATOR_MODEL", "")
    ).strip()

    if not chosen_provider:
        raise ProviderError("GENERATOR_PROVIDER is not set.")
    if not chosen_model:
        raise ProviderError("GENERATOR_MODEL is not set.")

    if chosen_provider == "anthropic":
        return AnthropicProvider(model=chosen_model, evidence_logger=evidence_logger)
    if chosen_provider == "gemini":
        return GeminiProvider(model=chosen_model, evidence_logger=evidence_logger)
    if chosen_provider == "ollama":
        return OllamaProvider(model=chosen_model, evidence_logger=evidence_logger)

    raise ProviderError(f"Unsupported GENERATOR_PROVIDER: {chosen_provider!r}")


__all__ = [
    "AnthropicProvider",
    "FakeProvider",
    "GeminiProvider",
    "LLMProvider",
    "OllamaProvider",
    "create_provider",
]
