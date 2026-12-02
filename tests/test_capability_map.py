"""Unit tests for docimast.analysis.capability_map."""

from __future__ import annotations

import json
from pathlib import Path

from docimast.analysis.capability_map import build_capability_map


def test_build_capability_map_on_vendor_click(tmp_path: Path) -> None:
    run_dir = tmp_path / "run_cap"
    result = build_capability_map(Path("vendor/click"), run_dir=run_dir)

    assert len(result.areas) >= 8
    assert len(result.public_api) > 100
    assert result.capability_map_path is not None and result.capability_map_path.is_file()
    assert result.public_api_path is not None and result.public_api_path.is_file()

    for area in result.areas:
        assert area.modules, f"{area.area_id} has no modules"
        assert area.public_api, f"{area.area_id} has no public_api"
        assert area.related_tests, f"{area.area_id} has no related_tests"

    cap_json = json.loads(result.capability_map_path.read_text(encoding="utf-8"))
    api_json = json.loads(result.public_api_path.read_text(encoding="utf-8"))
    assert cap_json["area_count"] >= 8
    assert any(s["name"] == "Group" and "def " in s["signature"] or "class Group" in s["signature"] for s in api_json["symbols"])
