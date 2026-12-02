"""Timestamped evidence logger for LLM calls, commands, and run manifests under runs/<run_id>/."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import platform
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)

_SECRET_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
)
_LLM_FILE_RE = re.compile(r"^llm_(\d+)\.json$")
_CMD_FILE_RE = re.compile(r"^cmd_(\d+)\.json$")


def redact_secrets(text: str) -> str:
    """Replace any configured API key values in ``text`` with ``[REDACTED]``."""
    redacted = text
    for var in _SECRET_ENV_VARS:
        secret = os.environ.get(var, "").strip()
        if secret and secret in redacted:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def _estimate_tokens(text: str) -> int:
    """Deterministic fallback token estimator (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _probe_version(cmd: list[str], cwd: Path | None = None) -> str:
    """Safely capture single-line version output from a CLI tool."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[0].strip() if out else "unavailable"
    except Exception:
        return "unavailable"


class EvidenceLogger:
    """Persist structured JSON logs for every LLM call and command under ``runs/<run_id>/logs/``."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.logs_dir = self.run_dir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        # Keep attributes for compatibility with any callers inspecting paths.
        self.llm_dir = self.logs_dir
        self.commands_dir = self.logs_dir
        self._lock = threading.Lock()
        self._llm_seq = self._max_existing_seq(_LLM_FILE_RE)
        self._cmd_seq = self._max_existing_seq(_CMD_FILE_RE)
        self._stage = "general"

    def _max_existing_seq(self, pattern: re.Pattern[str]) -> int:
        highest = 0
        for path in self.logs_dir.iterdir():
            match = pattern.match(path.name)
            if match:
                highest = max(highest, int(match.group(1)))
        return highest

    @property
    def current_stage(self) -> str:
        """Return the currently active pipeline stage name."""
        return self._stage

    @contextlib.contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Temporarily tag logged LLM calls with ``name``."""
        prev = self._stage
        self._stage = name
        try:
            yield
        finally:
            self._stage = prev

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
        stage: str | None = None,
        parsed_result: Any = None,
        tokens: dict[str, int] | None = None,
    ) -> Path:
        """Write ``logs/llm_NNN.json`` and return its path."""
        now = datetime.now(timezone.utc)
        with self._lock:
            self._llm_seq += 1
            seq = self._llm_seq

        log_path = self.logs_dir / f"llm_{seq:03d}.json"
        red_system = redact_secrets(system)
        red_user = redact_secrets(user)
        red_raw = redact_secrets(raw_response)

        if tokens is not None:
            token_info = dict(tokens)
        else:
            p_tok = _estimate_tokens(red_system) + _estimate_tokens(red_user)
            c_tok = _estimate_tokens(red_raw)
            token_info = {
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": p_tok + c_tok,
            }

        sanitized_parsed = parsed_result
        if isinstance(parsed_result, str):
            sanitized_parsed = redact_secrets(parsed_result)
        elif parsed_result is not None:
            sanitized_parsed = json.loads(redact_secrets(json.dumps(parsed_result)))

        payload = {
            "timestamp": now.isoformat(),
            "seq": seq,
            "stage": stage or self._stage,
            "attempt": attempt,
            "provider": provider,
            "model": model,
            "temperature": temperature,
            "json_schema": json_schema,
            "prompt": {
                "system": red_system,
                "user": red_user,
            },
            "system": red_system,
            "user": red_user,
            "raw_response": red_raw,
            "parsed_result": sanitized_parsed,
            "seconds": round(seconds, 4),
            "tokens": token_info,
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
        """Write ``logs/cmd_NNN.json`` and return its path."""
        now = datetime.now(timezone.utc)
        with self._lock:
            self._cmd_seq += 1
            seq = self._cmd_seq

        log_path = self.logs_dir / f"cmd_{seq:03d}.json"
        payload = {
            "timestamp": now.isoformat(),
            "seq": seq,
            "command": [redact_secrets(part) for part in command],
            "cwd": cwd,
            "exit_code": return_code,
            "return_code": return_code,
            "stdout": redact_secrets(stdout),
            "stderr": redact_secrets(stderr),
            "seconds": round(seconds, 4),
        }
        log_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return log_path

    def run_subprocess(
        self,
        command: list[str],
        *,
        cwd: Path | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Execute a subprocess command (without shell=True) and log it to ``cmd_NNN.json``."""
        t0 = time.monotonic()
        proc = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        elapsed = time.monotonic() - t0
        self.log_command(
            command=command,
            return_code=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            seconds=elapsed,
            cwd=str(cwd) if cwd is not None else None,
        )
        return proc

    def write_manifest(
        self,
        *,
        repo_url: str,
        base_tag: str,
        base_commit: str,
        provider: str,
        model: str,
        settings: dict[str, Any],
        docimast_root: Path | None = None,
    ) -> Path:
        """Write ``runs/<run_id>/run_manifest.json`` with environment and run metadata."""
        root = Path(docimast_root).resolve() if docimast_root else Path(__file__).resolve().parents[2]
        manifest = {
            "utc_time": datetime.now(timezone.utc).isoformat(),
            "os": platform.platform(),
            "python": platform.python_version(),
            "docker": _probe_version(["docker", "--version"]),
            "harbor": _probe_version(["harbor", "--version"]),
            "docimast_git_commit": _probe_version(["git", "rev-parse", "HEAD"], cwd=root),
            "repo_url": repo_url,
            "base_tag": base_tag,
            "base_commit": base_commit,
            "provider": provider,
            "model": model,
            "settings": settings,
        }
        manifest_path = self.run_dir / "run_manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        return manifest_path
