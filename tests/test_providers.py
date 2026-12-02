"""Unit tests for docimast.providers and docimast.evidence.logger."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from docimast.evidence.logger import EvidenceLogger
from docimast.providers import FakeProvider, ProviderError, ProviderJSONError, create_provider


def test_fake_provider_valid_json_and_logging(tmp_path: Path) -> None:
    ev = EvidenceLogger(tmp_path / "run_1")
    provider = FakeProvider(['{"ok": true, "count": 2}'], model="fake-1", evidence_logger=ev)
    out = provider.chat_json("sys prompt", "user prompt", temperature=0.1, json_schema={"type": "object"})
    assert out == {"ok": True, "count": 2}

    logs = sorted((tmp_path / "run_1" / "logs").glob("llm_*.json"))
    assert len(logs) == 1
    payload = json.loads(logs[0].read_text(encoding="utf-8"))
    assert payload["provider"] == "fake"
    assert payload["model"] == "fake-1"
    assert payload["system"] == "sys prompt"
    assert payload["user"] == "user prompt"
    assert payload["prompt"] == {"system": "sys prompt", "user": "user prompt"}
    assert payload["parsed_result"] == {"ok": True, "count": 2}
    assert payload["raw_response"] == '{"ok": true, "count": 2}'
    assert payload["seconds"] >= 0.0


def test_fake_provider_fenced_json(tmp_path: Path) -> None:
    ev = EvidenceLogger(tmp_path / "run_2")
    fenced = 'Here is the JSON:\n```json\n{"title": "test", "kind": "new_feature"}\n```\n'
    provider = FakeProvider([fenced], evidence_logger=ev)
    out = provider.chat_json("sys", "usr", json_schema={"type": "object", "required": ["title", "kind"]})
    assert out == {"title": "test", "kind": "new_feature"}


def test_fake_provider_broken_then_fixed_json_retries(tmp_path: Path) -> None:
    ev = EvidenceLogger(tmp_path / "run_3")
    provider = FakeProvider(
        ["not json at all", '{"broken": ', '{"fixed": true}'],
        evidence_logger=ev,
    )
    out = provider.chat_json("sys", "initial user", json_schema={"type": "object", "required": ["fixed"]})
    assert out == {"fixed": True}
    assert len(provider.calls) == 3
    assert "Retry 1/2" in provider.calls[1]["user"]
    assert "Retry 2/2" in provider.calls[2]["user"]
    logs = sorted((tmp_path / "run_3" / "logs").glob("llm_*.json"))
    assert len(logs) == 3


def test_fake_provider_total_failure_raises_json_error(tmp_path: Path) -> None:
    ev = EvidenceLogger(tmp_path / "run_4")
    provider = FakeProvider(["bad 1", "bad 2", "bad 3"], evidence_logger=ev)
    with pytest.raises(ProviderJSONError):
        provider.chat_json("sys", "usr", json_schema={"type": "object"})
    assert len(provider.calls) == 3


def test_evidence_logger_redacts_api_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "TEST_SECRET_KEY_VALUE_12345"
    monkeypatch.setenv("GEMINI_API_KEY", secret)
    ev = EvidenceLogger(tmp_path / "run_secret")
    log_path = ev.log_llm_call(
        provider="gemini",
        model="m",
        temperature=0.0,
        system=f"sys {secret}",
        user=f"usr {secret}",
        raw_response=f"resp {secret}",
        seconds=0.1,
        error=f"err {secret}",
    )
    text = log_path.read_text(encoding="utf-8")
    assert secret not in text
    assert "[REDACTED]" in text


def test_create_provider_reads_env_and_rejects_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.delenv("GENERATOR_PROVIDER", raising=False)
    monkeypatch.delenv("GENERATOR_MODEL", raising=False)
    with pytest.raises(ProviderError):
        create_provider(env_file=env_file)

    monkeypatch.setenv("GENERATOR_PROVIDER", "gemini")
    monkeypatch.setenv("GENERATOR_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    prov = create_provider(env_file=env_file)
    assert prov.provider_name == "gemini"
    assert prov.model == "gemini-2.5-flash"
