"""Harbor verifier runner implementing the Docimast reward rule."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _parse_junit(xml_path: Path) -> tuple[int, int, int, int]:
    """Return (total, passed, failed_or_error, skipped) from a JUnit XML report."""
    if not xml_path.is_file():
        return 0, 0, 1, 0
    tree = ET.parse(xml_path)
    root = tree.getroot()
    testcases = root.findall(".//testcase")
    total = len(testcases)
    failed = 0
    skipped = 0
    for tc in testcases:
        if tc.find("failure") is not None or tc.find("error") is not None:
            failed += 1
        elif tc.find("skipped") is not None:
            skipped += 1
    passed = total - failed - skipped
    return total, passed, failed, skipped


def _run_pytest(
    targets: list[str],
    cwd: Path,
    junit_xml: Path,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, int, int, int, int]:
    """Run pytest for ``targets`` via a JSON target file to avoid OS argument length limits."""
    targets_file = junit_xml.with_suffix(".targets.json")
    targets_file.write_text(json.dumps(targets), encoding="utf-8")
    runner_code = (
        "import json, sys, pytest; "
        "targets = json.loads(open(sys.argv[1], encoding='utf-8').read()); "
        "sys.exit(pytest.main([*targets, '-rA', f'--junitxml={sys.argv[2]}']))"
    )
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, "-c", runner_code, str(targets_file), str(junit_xml)],
        cwd=cwd,
        env=env,
        check=False,
    )
    total, passed, failed, skipped = _parse_junit(junit_xml)
    return proc.returncode, total, passed, failed, skipped


def compute_reward(
    p2p_expected: int,
    p2p_rc: int,
    p2p_total: int,
    p2p_passed: int,
    p2p_failed: int,
    f2p_expected: int,
    f2p_total: int,
    f2p_passed: int,
    f2p_failed: int,
) -> float:
    """Apply the Docimast reward rule."""
    if (
        p2p_expected <= 0
        or p2p_rc != 0
        or p2p_failed > 0
        or p2p_total != p2p_expected
        or p2p_passed != p2p_expected
    ):
        return 0.0

    if f2p_expected <= 0:
        return 0.0

    if f2p_failed == 0 and f2p_total == f2p_expected and f2p_passed == f2p_expected:
        return 1.0

    return round(max(0.0, min(1.0, f2p_passed / f2p_expected)), 6)


def main(argv: list[str] | None = None) -> int:
    """Run regression and feature test suites and write /logs/verifier/reward.txt."""
    tests_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Docimast Harbor test runner.")
    parser.add_argument("--repo-dir", type=Path, default=Path("/app"))
    parser.add_argument("--output-dir", type=Path, default=Path("/logs/verifier"))
    parser.add_argument("--pythonpath", type=Path, default=None)
    args = parser.parse_args(argv)

    repo_dir = args.repo_dir.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    fail_to_pass: list[str] = json.loads(
        (tests_dir / "fail_to_pass.json").read_text(encoding="utf-8")
    )
    pass_to_pass: list[str] = json.loads(
        (tests_dir / "pass_to_pass.json").read_text(encoding="utf-8")
    )

    extra_env: dict[str, str] = {}
    if args.pythonpath is not None:
        extra_env["PYTHONPATH"] = str(args.pythonpath.resolve())

    p2p_targets = [node for node in pass_to_pass]
    f2p_targets = [str(tests_dir / node) for node in fail_to_pass]

    print(f"=== Running regression suite ({len(p2p_targets)} tests) ===")
    p2p_rc, p2p_total, p2p_passed, p2p_failed, p2p_skipped = _run_pytest(
        p2p_targets,
        cwd=repo_dir,
        junit_xml=output_dir / "pass_to_pass.xml",
        extra_env=extra_env,
    )
    print(
        f"Regression summary: rc={p2p_rc} total={p2p_total} "
        f"passed={p2p_passed} failed={p2p_failed} skipped={p2p_skipped}"
    )

    print(f"=== Running feature suite ({len(f2p_targets)} tests) ===")
    f2p_rc, f2p_total, f2p_passed, f2p_failed, f2p_skipped = _run_pytest(
        f2p_targets,
        cwd=repo_dir,
        junit_xml=output_dir / "fail_to_pass.xml",
        extra_env=extra_env,
    )
    print(
        f"Feature summary: rc={f2p_rc} total={f2p_total} "
        f"passed={f2p_passed} failed={f2p_failed} skipped={f2p_skipped}"
    )

    reward = compute_reward(
        p2p_expected=len(pass_to_pass),
        p2p_rc=p2p_rc,
        p2p_total=p2p_total,
        p2p_passed=p2p_passed,
        p2p_failed=p2p_failed,
        f2p_expected=len(fail_to_pass),
        f2p_total=f2p_total,
        f2p_passed=f2p_passed,
        f2p_failed=f2p_failed,
    )

    reward_path = output_dir / "reward.txt"
    reward_path.write_text(f"{reward}\n", encoding="utf-8")
    print(f"Reward written to {reward_path}: {reward}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
