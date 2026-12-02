"""Deterministic FakeProvider for unit tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from docimast.evidence.logger import EvidenceLogger
from docimast.providers.base import LLMProvider


class FakeProvider(LLMProvider):
    """Canned-response provider for offline unit tests."""

    provider_name = "fake"

    def __init__(
        self,
        responses: Sequence[str] | Callable[[str, str, float, dict[str, Any] | None], str],
        model: str = "fake-model",
        evidence_logger: EvidenceLogger | None = None,
        max_json_retries: int = 2,
    ) -> None:
        super().__init__(model=model, evidence_logger=evidence_logger, max_json_retries=max_json_retries)
        self._responder = responses if callable(responses) else None
        self._queue = list(responses) if not callable(responses) else []
        self.calls: list[dict[str, Any]] = []

    def _call_raw(
        self,
        system: str,
        user: str,
        temperature: float,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        self.calls.append(
            {
                "system": system,
                "user": user,
                "temperature": temperature,
                "json_schema": json_schema,
            }
        )
        if self._responder is not None:
            return self._responder(system, user, temperature, json_schema)
        if not self._queue:
            raise IndexError("FakeProvider has no remaining canned responses.")
        return self._queue.pop(0)
