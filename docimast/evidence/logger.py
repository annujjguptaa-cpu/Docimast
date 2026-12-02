"""Timestamped evidence logger for LLM calls and commands under runs/<run_id>/."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SECRET_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
)


def redact_secrets(text: str) -> str:
    """Replace any configured API key values in ``text`` with ``[REDACTED]``."""
    redacted = text
    for var in _SECRET_ENV_VARS:
        secret = os.environ.get(var, "").strip()
        if secret and secret in redacted:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


class EvidenceLogger:
    """Persist structured JSON logs for every LLM prompt/response and command."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.llm_dir = self.run_dir / "llm_calls"
        self.commands_dir = self.run_dir / "commands"
        self.llm_dir.mkdir(parents=True, exist_ok=True)
        self.commands_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._llm_seq = 0
        self._cmd_seq = 0

    def log_llm_call(
        self,
        *,
        provider: str,
        model: str,
        temperature: float,
        system: str,
        user: str,
        raw_response: str,
        seconds: float,
        json_schema: dict[str, Any] | None = None,
        attempt: int = 1,
        error: str | None = None,
    ) -> Path:
        """Write one timestamped JSON log file for an LLM call and return its path."""
        now = datetime.now(timezone.utc)
        with self._lock:
            self._llm_seq += 1
            seq = self._llm_seq

        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        safe_provider = "".join(c if c.isalnum() or c in "-_" else "_" for c in provider)
        log_path = self.llm_dir / f"{seq:04d}_{safe_provider}_{stamp}.json"

        payload = {
            "timestamp": now.isoformat(),
            "seq": seq,
            "attempt": attempt,
            "provider": provider,
            "model": model,
            "temperature": temperature,
            "json_schema": json_schema,
            "system": redact_secrets(system),
            "user": redact_secrets(user),
            "raw_response": redact_secrets(raw_response),
            "seconds": round(seconds, 4),
            "error": redact_secrets(error) if error else None,
        }
        log_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        logger.debug("Logged LLM call %s to %s", seq, log_path)
        return log_path

    def log_command(
        self,
        *,
        command: list[str],
        return_code: int | None,
        stdout: str,
        stderr: str,
        seconds: float,
        cwd: str | None = None,
    ) -> Path:
        """Write one timestamped JSON log file for a subprocess command."""
        now = datetime.now(timezone.utc)
        with self._lock:
            self._cmd_seq += 1
            seq = self._cmd_seq

        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        log_path = self.commands_dir / f"{seq:04d}_cmd_{stamp}.json"
        payload = {
            "timestamp": now.isoformat(),
            "seq": seq,
            "command": [redact_secrets(part) for part in command],
            "cwd": cwd,
            "return_code": return_code,
            "stdout": redact_secrets(stdout),
            "stderr": redact_secrets(stderr),
            "seconds": round(seconds, 4),
        }
        log_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return log_path
