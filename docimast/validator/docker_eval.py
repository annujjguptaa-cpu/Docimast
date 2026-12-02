"""Lightweight Docker helpers for isolated test execution and mutation probing."""

from __future__ import annotations

import hashlib
import logging
import shlex
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_VENDOR_CLICK = Path(__file__).resolve().parents[2] / "vendor" / "click"


@dataclass
class DockerProbeResult:
    """Result of one pytest run executed inside a task Docker image."""

    name: str
    return_code: int
    stdout: str


def _parse_base_commit_from_task(task_dir: Path) -> str | None:
    """Read base_commit from task.toml if present."""
    toml_path = Path(task_dir) / "task.toml"
    if not toml_path.is_file():
        return None
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    repo_sec = data.get("repo")
    if isinstance(repo_sec, dict) and isinstance(repo_sec.get("base_commit"), str):
        return repo_sec["base_commit"].strip()
    meta_sec = data.get("metadata")
    if isinstance(meta_sec, dict) and isinstance(meta_sec.get("base_commit"), str):
        return meta_sec["base_commit"].strip()
    return None


def _dockerfile_looks_standard_click(dockerfile_text: str, base_commit: str | None) -> bool:
    """Return True if Dockerfile matches the standard cached Click base image recipe."""
    if not base_commit:
        return False
    return (
        "FROM python:3.12-slim" in dockerfile_text
        and "pallets/click.git" in dockerfile_text
        and f"git checkout {base_commit}" in dockerfile_text
        and "pytest==8.4.1" in dockerfile_text
        and "less" in dockerfile_text
    )


def ensure_task_docker_image(task_dir: Path, timeout: float = 300.0) -> str:
    """Build or reuse a cached Docker image for ``task_dir/environment/Dockerfile``."""
    resolved = Path(task_dir).resolve()
    dockerfile_path = resolved / "environment" / "Dockerfile"
    dockerfile_text = dockerfile_path.read_text(encoding="utf-8", errors="replace")
    base_commit = _parse_base_commit_from_task(resolved)

    if _dockerfile_looks_standard_click(dockerfile_text, base_commit) and base_commit:
        base_tag = f"docimast-click-base-{base_commit[:12]}"
        inspect_base = subprocess.run(
            ["docker", "image", "inspect", base_tag],
            capture_output=True,
            text=True,
            check=False,
        )
        if inspect_base.returncode == 0:
            return base_tag

    digest = hashlib.sha256(dockerfile_text.encode("utf-8")).hexdigest()[:12]
    image_tag = f"docimast-task-{digest}"
    inspect = subprocess.run(
        ["docker", "image", "inspect", image_tag],
        capture_output=True,
        text=True,
        check=False,
    )
    if inspect.returncode == 0:
        return image_tag

    logger.info("Building task Docker image %s from %s ...", image_tag, dockerfile_path)
    build_proc = subprocess.run(
        ["docker", "build", "-t", image_tag, str(resolved / "environment")],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if build_proc.returncode != 0:
        raise RuntimeError(
            f"Failed to build Docker image {image_tag}: {build_proc.stderr or build_proc.stdout}"
        )
    return image_tag


def load_base_sources(
    relpaths: list[str],
    base_commit: str | None = None,
    vendor_repo: Path = DEFAULT_VENDOR_CLICK,
    docker_image: str | None = None,
) -> dict[str, str]:
    """Read unmodified base source files from vendor git object DB or fallback Docker image."""
    result: dict[str, str] = {}
    commit = base_commit or "HEAD"
    missing: list[str] = []

    if vendor_repo.is_dir():
        for rel in relpaths:
            proc = subprocess.run(
                ["git", "-C", str(vendor_repo), "show", f"{commit}:{rel}"],
                capture_output=True,
                check=False,
            )
            if proc.returncode == 0:
                result[rel] = proc.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")
            else:
                missing.append(rel)
    else:
        missing = list(relpaths)

    if missing and docker_image:
        for rel in missing:
            proc = subprocess.run(
                ["docker", "run", "--rm", "--network", "none", docker_image, "cat", f"/app/{rel}"],
                capture_output=True,
                check=False,
            )
            if proc.returncode == 0:
                result[rel] = proc.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n")

    return result


def apply_unified_patch_in_memory(base_text: str, patch_text: str, target_relpath: str) -> str:
    """Apply unified diff hunks for ``target_relpath`` onto ``base_text`` in memory."""
    base_lines = base_text.replace("\r\n", "\n").splitlines(keepends=True)
    patch_lines = patch_text.replace("\r\n", "\n").splitlines()

    in_target = False
    hunks: list[tuple[int, int, list[tuple[str, str]]]] = []
    idx = 0
    while idx < len(patch_lines):
        line = patch_lines[idx]
        if line.startswith("--- "):
            in_target = False
            idx += 1
            continue
        if line.startswith("+++ "):
            plus_path = line[4:].strip()
            if plus_path.startswith("b/"):
                plus_path = plus_path[2:]
            in_target = plus_path == target_relpath
            idx += 1
            continue
        if in_target and line.startswith("@@ "):
            header_parts = line.split("@@")[1].strip().split()
            old_range = header_parts[0][1:]
            old_start = int(old_range.split(",")[0])
            old_count = int(old_range.split(",")[1]) if "," in old_range else 1
            ops: list[tuple[str, str]] = []
            idx += 1
            while idx < len(patch_lines):
                pline = patch_lines[idx]
                if pline.startswith(("@@ ", "diff --git ", "--- ", "+++ ")):
                    break
                if pline.startswith("\\ No newline at end of file"):
                    if ops and ops[-1][1].endswith("\n"):
                        kind, text = ops[-1]
                        ops[-1] = (kind, text[:-1])
                    idx += 1
                    continue
                if pline == "":
                    ops.append((" ", "\n"))
                elif pline[0] in (" ", "+", "-"):
                    ops.append((pline[0], pline[1:] + "\n"))
                else:
                    break
                idx += 1
            hunks.append((old_start, old_count, ops))
            continue
        idx += 1

    if not hunks:
        return base_text

    out_lines: list[str] = []
    cursor = 0
    for old_start, _old_count, ops in hunks:
        hunk_idx = max(0, old_start - 1)
        if hunk_idx < cursor:
            raise ValueError(f"Overlapping patch hunks for {target_relpath}")
        out_lines.extend(base_lines[cursor:hunk_idx])
        cursor = hunk_idx
        for op, text in ops:
            if op == " ":
                out_lines.append(base_lines[cursor] if cursor < len(base_lines) else text)
                cursor += 1
            elif op == "-":
                cursor += 1
            elif op == "+":
                out_lines.append(text)
    out_lines.extend(base_lines[cursor:])
    return "".join(out_lines)


def run_docker_pytest_scenarios(
    task_dir: Path,
    work_dir: Path,
    scenarios: list[tuple[str, str]],
    pytest_targets: list[str],
    apply_base_solution_first: bool = False,
    exitfirst: bool = True,
    timeout: float = 180.0,
) -> list[DockerProbeResult]:
    """Execute scenarios inside ONE isolated ``docker run --network none`` call."""
    resolved_task = Path(task_dir).resolve()
    image_tag = ensure_task_docker_image(resolved_task)

    io_dir = work_dir / "docker_probe_io"
    if io_dir.exists():
        shutil.rmtree(io_dir, ignore_errors=True)
    io_dir.mkdir(parents=True, exist_ok=True)
    tests_copy_dir = io_dir / "tests"
    shutil.copytree(resolved_task / "tests", tests_copy_dir)

    patches_dir = io_dir / "patches"
    patches_dir.mkdir(parents=True, exist_ok=True)

    sol_patch = resolved_task / "solution" / "solution.patch"
    has_base_sol = (
        apply_base_solution_first
        and sol_patch.is_file()
        and bool(sol_patch.read_text(encoding="utf-8").strip())
    )
    if has_base_sol:
        (io_dir / "base_solution.patch").write_bytes(
            sol_patch.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")
        )

    target_args = " ".join(shlex.quote(f"/tmp/task_tests/{t}") for t in pytest_targets)
    ef_flag = " -x" if exitfirst else ""

    lines = [
        "#!/bin/bash",
        "set -uo pipefail",
        "cp -r /io/tests /tmp/task_tests",
        "cd /app",
    ]
    if has_base_sol:
        lines.extend([
            "git apply /io/base_solution.patch",
            "git add -A",
            "git -c user.email=docimast@local -c user.name=Docimast commit -q -m base_solution",
        ])

    for idx, (_name, patch_text) in enumerate(scenarios):
        patch_rel = f"patches/s_{idx:03d}.patch"
        lines.append("git reset --hard -q HEAD && git clean -fd -q")
        if patch_text.strip():
            (io_dir / patch_rel).write_bytes(patch_text.replace("\r\n", "\n").encode("utf-8"))
            lines.append(
                f"if ! git apply /io/{patch_rel} 2>/io/out_{idx}.txt; then "
                f"echo 99 > /io/rc_{idx}.txt; else "
                f"python -m pytest {target_args} -q{ef_flag} --tb=short >> /io/out_{idx}.txt 2>&1; "
                f"echo $? > /io/rc_{idx}.txt; fi"
            )
        else:
            lines.append(
                f"python -m pytest {target_args} -q{ef_flag} --tb=short > /io/out_{idx}.txt 2>&1; "
                f"echo $? > /io/rc_{idx}.txt"
            )

    script_path = io_dir / "run_batch.sh"
    script_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    mount_src = io_dir.resolve().as_posix()
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{mount_src}:/io",
            image_tag,
            "bash",
            "/io/run_batch.sh",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0 and not (io_dir / "rc_0.txt").is_file():
        raise RuntimeError(
            f"Docker probe container failed (rc={proc.returncode}): {proc.stderr or proc.stdout}"
        )

    results: list[DockerProbeResult] = []
    for idx, (name, _) in enumerate(scenarios):
        rc_path = io_dir / f"rc_{idx}.txt"
        out_path = io_dir / f"out_{idx}.txt"
        rc = int(rc_path.read_text(encoding="utf-8").strip()) if rc_path.is_file() else 98
        stdout = out_path.read_text(encoding="utf-8", errors="replace") if out_path.is_file() else ""
        results.append(DockerProbeResult(name=name, return_code=rc, stdout=stdout))
    return results
