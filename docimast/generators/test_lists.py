"""Build pass_to_pass and fail_to_pass test lists by executing suites at base and patched states."""

from __future__ import annotations

import json
import logging
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


class TestListError(RuntimeError):
    """Raised when generated tests or solution fail verification gates."""

    __test__ = False

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(f"{reason_code}: {message}")
        self.reason_code = reason_code


@dataclass
class TestListsResult:
    """Validated fail_to_pass and pass_to_pass node lists."""

    __test__ = False

    fail_to_pass: list[str] = field(default_factory=list)
    pass_to_pass: list[str] = field(default_factory=list)
    base_suite_total: int = 0
    base_suite_passed: int = 0
    feature_base_failed: int = 0
    feature_patched_passed: int = 0


def _classname_to_node_prefix(classname: str) -> str:
    parts = [part for part in classname.split(".") if part]
    return "/".join(parts) + ".py" if parts else ""


def parse_junit_results(xml_path: Path, strip_prefix: str = "") -> tuple[list[str], list[str], list[str]]:
    """Return ``(passed, failed, skipped)`` test node IDs from a JUnit XML file."""
    if not xml_path.is_file():
        return [], [], []
    tree = ET.parse(xml_path)
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []

    for tc in tree.getroot().findall(".//testcase"):
        prefix = _classname_to_node_prefix(tc.attrib.get("classname", ""))
        name = tc.attrib.get("name", "")
        node_id = f"{prefix}::{name}" if prefix else name
        if strip_prefix and node_id.startswith(strip_prefix):
            node_id = node_id[len(strip_prefix) :]
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed.append(node_id)
        elif tc.find("skipped") is not None:
            skipped.append(node_id)
        else:
            passed.append(node_id)

    return passed, failed, skipped


def _ensure_base_docker_image(base_commit: str, work_dir: Path) -> str:
    """Build or reuse a base-commit Docker image matching the task Dockerfile."""
    image_tag = f"docimast-click-base-{base_commit[:12]}"
    inspect = subprocess.run(
        ["docker", "image", "inspect", image_tag],
        capture_output=True,
        text=True,
        check=False,
    )
    if inspect.returncode == 0:
        return image_tag

    build_dir = work_dir / "_base_image_ctx"
    build_dir.mkdir(parents=True, exist_ok=True)
    dockerfile = (
        "FROM python:3.12-slim\n\n"
        "RUN apt-get update \\\n"
        "    && apt-get install -y --no-install-recommends git less \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n\n"
        "WORKDIR /app\n\n"
        "RUN git clone https://github.com/pallets/click.git /app \\\n"
        f"    && git checkout {base_commit} \\\n"
        "    && pip install --no-cache-dir -e . pytest==8.4.1\n"
    )
    (build_dir / "Dockerfile").write_bytes(dockerfile.encode("utf-8"))
    logger.info("Building base Click Docker image %s ...", image_tag)
    proc = subprocess.run(
        ["docker", "build", "-t", image_tag, str(build_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to build Docker image {image_tag}: {proc.stderr or proc.stdout}")
    return image_tag


def _default_docker_suite_runner(
    base_commit: str,
    patch_text: str,
    feature_test_source: str,
    work_dir: Path,
) -> tuple[Path, Path, Path, Path]:
    """Run base full suite, base feature tests, patched feature tests, and patched full suite in Docker.

    Returns paths to the 4 JUnit XML files:
    ``(base_full_xml, base_feature_xml, patched_feature_xml, patched_full_xml)``.
    """
    image_tag = _ensure_base_docker_image(base_commit, work_dir)
    io_dir = work_dir / "docker_io"
    io_dir.mkdir(parents=True, exist_ok=True)

    (io_dir / "solution.patch").write_bytes(patch_text.replace("\r\n", "\n").encode("utf-8"))
    (io_dir / "test_feature.py").write_bytes(feature_test_source.replace("\r\n", "\n").encode("utf-8"))

    script = (
        "#!/bin/bash\n"
        "set -uo pipefail\n"
        "cd /app\n"
        "python -m pytest tests -q --junitxml=/io/base_full.xml\n"
        "python -m pytest /io/test_feature.py -q --junitxml=/io/base_feature.xml || true\n"
        "git apply /io/solution.patch\n"
        "python -m pytest /io/test_feature.py -q --junitxml=/io/patched_feature.xml\n"
        "python -m pytest tests -q --junitxml=/io/patched_full.xml\n"
    )
    (io_dir / "run_probe.sh").write_bytes(script.encode("utf-8"))

    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{io_dir.resolve()}:/io",
            image_tag,
            "bash",
            "/io/run_probe.sh",
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    logger.debug("Docker test_lists probe rc=%s\n%s", proc.returncode, proc.stdout[-1000:])

    return (
        io_dir / "base_full.xml",
        io_dir / "base_feature.xml",
        io_dir / "patched_feature.xml",
        io_dir / "patched_full.xml",
    )


SuiteProbeRunner = Callable[[str, str, str, Path], tuple[Path, Path, Path, Path]]


def generate_test_lists(
    base_commit: str,
    patch_text: str,
    feature_test_source: str,
    work_dir: Path,
    *,
    min_fail_to_pass: int = 3,
    probe_runner: SuiteProbeRunner = _default_docker_suite_runner,
    output_dir: Path | None = None,
) -> TestListsResult:
    """Compute and validate ``pass_to_pass`` and ``fail_to_pass`` lists.

    Rejects with ``TestListError``:
    - ``TESTS_FAIL_WITH_SOLUTION`` if any new test fails with the solution applied
    - ``REGRESSION`` if any existing ``pass_to_pass`` test fails after applying the solution
    - ``TOO_FEW_TESTS`` if fewer than ``min_fail_to_pass`` new tests fail at base and pass with solution
    """
    resolved_work = Path(work_dir).resolve()
    resolved_work.mkdir(parents=True, exist_ok=True)

    base_full_xml, base_feature_xml, patched_feature_xml, patched_full_xml = probe_runner(
        base_commit, patch_text, feature_test_source, resolved_work
    )

    base_p2p_passed, base_p2p_failed, _ = parse_junit_results(base_full_xml)
    if not base_p2p_passed or base_p2p_failed:
        raise TestListError(
            "REGRESSION",
            f"Base suite did not pass cleanly (passed={len(base_p2p_passed)}, failed={len(base_p2p_failed)})",
        )

    base_f_passed, base_f_failed, _ = parse_junit_results(base_feature_xml)
    patched_f_passed, patched_f_failed, patched_f_skipped = parse_junit_results(patched_feature_xml)

    if patched_f_failed or patched_f_skipped or not patched_f_passed:
        raise TestListError(
            "TESTS_FAIL_WITH_SOLUTION",
            f"Feature tests did not all pass with solution (passed={len(patched_f_passed)}, "
            f"failed={patched_f_failed[:5]}, skipped={patched_f_skipped[:5]})",
        )

    patched_p2p_passed, patched_p2p_failed, _ = parse_junit_results(patched_full_xml)
    broken = set(patched_p2p_failed) | (set(base_p2p_passed) - set(patched_p2p_passed))
    if broken:
        raise TestListError(
            "REGRESSION",
            f"{len(broken)} existing pass_to_pass tests broke after applying solution: {sorted(broken)[:5]}",
        )

    base_failed_set = set(base_f_failed)
    fail_to_pass = [t for t in patched_f_passed if t in base_failed_set]
    if len(fail_to_pass) < min_fail_to_pass:
        raise TestListError(
            "TOO_FEW_TESTS",
            f"Only {len(fail_to_pass)} fail_to_pass tests (minimum {min_fail_to_pass} required; "
            f"already passed at base: {len(base_f_passed)})",
        )

    result = TestListsResult(
        fail_to_pass=fail_to_pass,
        pass_to_pass=base_p2p_passed,
        base_suite_total=len(base_p2p_passed),
        base_suite_passed=len(base_p2p_passed),
        feature_base_failed=len(base_failed_set),
        feature_patched_passed=len(patched_f_passed),
    )

    if output_dir is not None:
        out = Path(output_dir).resolve()
        out.mkdir(parents=True, exist_ok=True)
        (out / "fail_to_pass.json").write_text(json.dumps(result.fail_to_pass, indent=2) + "\n", encoding="utf-8")
        (out / "pass_to_pass.json").write_text(json.dumps(result.pass_to_pass, indent=2) + "\n", encoding="utf-8")

    return result
