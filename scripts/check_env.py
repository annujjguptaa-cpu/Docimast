"""Environment verification script for Docimast."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional before dependencies are installed
    load_dotenv = None


REPO_ROOT = Path(__file__).resolve().parent.parent
MIN_PYTHON = (3, 11)
MIN_DISK_FAIL_GB = 2.0
MIN_DISK_WARN_GB = 10.0


def _load_env_file() -> None:
    """Load .env from the repository root if present, without printing values."""
    env_path = REPO_ROOT / ".env"
    if not env_path.is_file():
        return
    if load_dotenv is not None:
        load_dotenv(env_path, override=False)
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _run(cmd: list[str], timeout: int = 10) -> tuple[int, str, str]:
    """Run a command safely and return (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"command timed out after {timeout}s"


def check_python() -> tuple[str, str]:
    """Verify Python version >= 3.11."""
    v = sys.version_info
    version_str = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) >= MIN_PYTHON:
        return "OK", f"Python {version_str}"
    return "FAIL", f"Python {version_str} (< 3.11 required)"


def check_git() -> tuple[str, str]:
    """Verify git is available on PATH."""
    rc, out, err = _run(["git", "--version"])
    if rc == 0 and out:
        return "OK", out
    return "FAIL", err or "git not available"


def check_docker() -> tuple[str, str]:
    """Verify Docker CLI is installed and the Docker daemon is running."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return "FAIL", "docker executable not found on PATH"
    rc, out, err = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=15)
    if rc == 0 and out:
        return "OK", f"Docker daemon running (server {out})"
    detail = err or out or f"exit code {rc}"
    return "FAIL", f"Docker daemon not running or unreachable ({detail})"


def check_harbor() -> tuple[str, str]:
    """Verify harbor is on PATH and at version 0.25.x."""
    harbor_bin = shutil.which("harbor")
    if not harbor_bin:
        return "FAIL", "harbor executable not found on PATH"
    rc, out, err = _run(["harbor", "--version"])
    version_text = out or err
    if rc != 0:
        # Fallback to importlib.metadata if --version flag behaves unexpectedly
        try:
            from importlib.metadata import version

            pkg_ver = version("harbor")
            version_text = pkg_ver
        except Exception:
            return "FAIL", f"harbor found at {harbor_bin} but version check failed: {err or out}"
    match = re.search(r"\b(0\.25\.\d+(?:[a-zA-Z0-9._-]*)?)\b", version_text)
    if match:
        return "OK", f"harbor {match.group(1)} ({harbor_bin})"
    return "FAIL", f"harbor version '{version_text}' does not match 0.25.x"


def check_providers() -> list[tuple[str, str, str]]:
    """Verify provider env vars and report API key presence without printing secrets."""
    results: list[tuple[str, str, str]] = []
    provider = os.environ.get("GENERATOR_PROVIDER", "").strip()
    model = os.environ.get("GENERATOR_MODEL", "").strip()

    if provider:
        results.append(("OK", "GENERATOR_PROVIDER", provider))
    else:
        results.append(("WARN", "GENERATOR_PROVIDER", "not set"))

    if model:
        results.append(("OK", "GENERATOR_MODEL", model))
    else:
        results.append(("WARN", "GENERATOR_MODEL", "not set"))

    key_vars = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")
    any_key_set = False
    for var in key_vars:
        present = bool(os.environ.get(var, "").strip())
        if present:
            any_key_set = True
        status = "OK" if present else "WARN"
        results.append((status, var, "present" if present else "not set"))

    ollama_url = os.environ.get("OLLAMA_BASE_URL", "").strip()
    if ollama_url:
        results.append(("OK", "OLLAMA_BASE_URL", "set"))
    elif not any_key_set and provider.lower() != "ollama":
        results.append(("WARN", "OLLAMA_BASE_URL", "not set"))
    else:
        results.append(("WARN", "OLLAMA_BASE_URL", "not set (optional unless using ollama)"))

    if provider.lower() == "anthropic" and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        results.append(("WARN", "provider_auth", "GENERATOR_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set"))
    elif provider.lower() == "gemini" and not (
        os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
    ):
        results.append(("WARN", "provider_auth", "GENERATOR_PROVIDER=gemini but GEMINI_API_KEY/GOOGLE_API_KEY is not set"))

    return results


def check_disk_space() -> tuple[str, str]:
    """Verify sufficient free disk space on the repository drive."""
    usage = shutil.disk_usage(REPO_ROOT)
    free_gb = usage.free / (1024 ** 3)
    if free_gb < MIN_DISK_FAIL_GB:
        return "FAIL", f"{free_gb:.1f} GB free (< {MIN_DISK_FAIL_GB:.0f} GB minimum)"
    if free_gb < MIN_DISK_WARN_GB:
        return "WARN", f"{free_gb:.1f} GB free (< {MIN_DISK_WARN_GB:.0f} GB recommended)"
    return "OK", f"{free_gb:.1f} GB free"


def main() -> int:
    """Run all environment checks and print a structured report."""
    _load_env_file()
    checks: list[tuple[str, str, str]] = [
        ("python", *check_python()),
        ("git", *check_git()),
        ("docker", *check_docker()),
        ("harbor", *check_harbor()),
        ("disk", *check_disk_space()),
    ]
    for status, name, detail in check_providers():
        checks.append((name, status, detail))

    has_fail = False
    for name, status, detail in checks:
        if status == "FAIL":
            has_fail = True
        print(f"[{status:<4}] {name}: {detail}")

    return 1 if has_fail else 0


if __name__ == "__main__":
    sys.exit(main())
