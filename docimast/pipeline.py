"""End-to-end automated coding task factory pipeline with resume and full provenance."""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from docimast.analysis.capability_map import (
    CapabilityArea,
    CapabilityMapResult,
    PublicSymbol,
    build_capability_map,
)
from docimast.evidence.logger import EvidenceLogger
from docimast.generators.instruction_writer import write_instruction
from docimast.generators.solution_generator import EditNotApplicableError, generate_solution
from docimast.generators.test_generator import generate_tests, load_style_sample
from docimast.generators.test_lists import (
    TestListError,
    TestListsResult,
    _ensure_base_docker_image,
    generate_test_lists,
    parse_junit_results,
)
from docimast.packaging.builder import build_package
from docimast.planner.novelty import check_novelty
from docimast.planner.proposer import FeatureIdea, propose_idea
from docimast.planner.variation import AreaScheduler, evaluate_variation, size_for_slot
from docimast.providers.base import LLMProvider, ProviderError
from docimast.providers.factory import create_provider
from docimast.report import generate_report
from docimast.validator.harbor_runner import HarborResult, run_harbor
from docimast.validator.validate import ValidationConfig, ValidationReport, validate_task

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNS_ROOT = REPO_ROOT / "runs"
DEFAULT_TASKS_DIR = REPO_ROOT / "tasks"
DEFAULT_VENDOR_CLICK = REPO_ROOT / "vendor" / "click"
DEFAULT_TARGET_CONFIG = REPO_ROOT / "config" / "target.yaml"
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(text: str, max_len: int = 24) -> str:
    slug = _SLUG_RE.sub("_", text.lower()).strip("_")
    return (slug[:max_len].strip("_") or "feature")


def _read_target_config(target_config_path: Path) -> dict[str, Any]:
    data = yaml.safe_load(target_config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid YAML object in {target_config_path}")
    commit = str(data.get("base_commit", "")).strip()
    if not _HEX40_RE.match(commit):
        raise ValueError(f"Invalid 40-char base_commit in {target_config_path}: {commit!r}")
    return data


def _default_preflight(repo_dir: Path, base_commit: str, ev: EvidenceLogger) -> None:
    """Verify git checkout, Docker, Harbor, and full Click test suite pass in Docker."""
    resolved_repo = Path(repo_dir).resolve()

    rev_proc = ev.run_subprocess(["git", "-C", str(resolved_repo), "rev-parse", "HEAD"])
    if rev_proc.returncode != 0 or rev_proc.stdout.strip() != base_commit:
        raise RuntimeError(
            f"Preflight failed: {resolved_repo} HEAD={rev_proc.stdout.strip()!r} != base_commit {base_commit!r}"
        )

    status_proc = ev.run_subprocess(["git", "-C", str(resolved_repo), "status", "--porcelain"])
    if status_proc.returncode != 0 or status_proc.stdout.strip():
        raise RuntimeError(
            f"Preflight failed: {resolved_repo} working tree is not clean:\n{status_proc.stdout}"
        )

    docker_proc = ev.run_subprocess(["docker", "info", "--format", "{{.ServerVersion}}"])
    if docker_proc.returncode != 0:
        raise RuntimeError(f"Preflight failed: Docker daemon unavailable ({docker_proc.stderr or docker_proc.stdout})")

    harbor_proc = ev.run_subprocess(["harbor", "--version"])
    if harbor_proc.returncode != 0:
        raise RuntimeError(f"Preflight failed: Harbor CLI unavailable ({harbor_proc.stderr or harbor_proc.stdout})")

    preflight_dir = ev.run_dir / "preflight"
    preflight_dir.mkdir(parents=True, exist_ok=True)
    image_tag = _ensure_base_docker_image(base_commit, preflight_dir)
    io_dir = preflight_dir / "docker_io"
    io_dir.mkdir(parents=True, exist_ok=True)

    suite_proc = ev.run_subprocess(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{io_dir.as_posix()}:/io",
            image_tag,
            "bash",
            "-lc",
            "cd /app && python -m pytest tests -q --junitxml=/io/preflight_full.xml",
        ],
        timeout=300.0,
    )
    passed, failed, skipped = parse_junit_results(io_dir / "preflight_full.xml")
    if suite_proc.returncode != 0 or failed:
        raise RuntimeError(
            f"Preflight failed: Click full test suite failed in Docker "
            f"(rc={suite_proc.returncode}, passed={len(passed)}, failed={len(failed)}): {failed[:5]}"
        )
    logger.info(
        "Preflight passed: base_commit=%s Docker full suite passed=%d skipped=%d",
        base_commit,
        len(passed),
        len(skipped),
    )


def _load_or_build_capability_map(
    repo_dir: Path,
    run_dir: Path,
    state: dict[str, Any],
) -> CapabilityMapResult:
    """Build capability map once per run, or reload saved JSONs on resume."""
    cap_path = run_dir / "analysis" / "capability_map.json"
    api_path = run_dir / "analysis" / "public_api.json"
    if state.get("capability_map_done") and cap_path.is_file() and api_path.is_file():
        cap_data = json.loads(cap_path.read_text(encoding="utf-8"))
        api_data = json.loads(api_path.read_text(encoding="utf-8"))
        areas = [
            CapabilityArea(
                area_id=str(item["area_id"]),
                name=str(item["name"]),
                description=str(item["description"]),
                modules=list(item.get("modules", [])),
                public_api=list(item.get("public_api", [])),
                related_tests=list(item.get("related_tests", [])),
            )
            for item in cap_data.get("areas", [])
        ]
        symbols = [
            PublicSymbol(
                name=str(item["name"]),
                qualified_name=str(item["qualified_name"]),
                kind=str(item["kind"]),
                module=str(item["module"]),
                file=str(item["file"]),
                line=int(item["line"]),
                signature=str(item["signature"]),
                docstring_summary=str(item.get("docstring_summary", "")),
            )
            for item in api_data.get("symbols", [])
        ]
        return CapabilityMapResult(
            areas=areas,
            public_api=symbols,
            capability_map_path=cap_path,
            public_api_path=api_path,
        )

    cap = build_capability_map(repo_dir, run_dir=run_dir)
    state["capability_map_done"] = True
    return cap


def _build_import_paths(idea: FeatureIdea, area: CapabilityArea) -> list[str]:
    """Derive deterministic Click import hints for test generation without peeking at solution."""
    imports = [
        "import click",
        "from click.testing import CliRunner",
        "from click.exceptions import Abort, BadParameter, NoSuchCommand, UsageError",
    ]
    for mod in area.modules[:2]:
        if mod != "click":
            imports.append(f"import {mod}")
    return imports


def _tokens_since(ev: EvidenceLogger, seq_start: int) -> int:
    """Sum total_tokens recorded in ``logs/llm_NNN.json`` for seq > seq_start."""
    total = 0
    for path in ev.logs_dir.glob("llm_*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if int(payload.get("seq", 0)) > seq_start:
            tok = payload.get("tokens")
            if isinstance(tok, dict) and isinstance(tok.get("total_tokens"), int):
                total += tok["total_tokens"]
    return total


def _save_rejected_attempt(
    run_dir: Path,
    attempt_id: str,
    *,
    task_id: str,
    area_id: str,
    stage: str,
    reason_code: str,
    details: str,
    idea: FeatureIdea | None = None,
    instruction: str | None = None,
    patch_text: str | None = None,
    test_source: str | None = None,
    validation_report: ValidationReport | None = None,
    staged_dir: Path | None = None,
) -> Path:
    """Persist rejected attempt reason code and any partial artifacts under runs/<id>/rejected/."""
    rej_dir = run_dir / "rejected" / attempt_id
    rej_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "attempt_id": attempt_id,
        "task_id": task_id,
        "area_id": area_id,
        "stage": stage,
        "reason_code": reason_code,
        "details": details,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    (rej_dir / "rejection.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    if idea is not None:
        (rej_dir / "idea.json").write_text(json.dumps(idea.to_dict(), indent=2) + "\n", encoding="utf-8")
    if instruction is not None:
        (rej_dir / "instruction.md").write_text(instruction, encoding="utf-8")
    if patch_text is not None:
        (rej_dir / "solution.patch").write_text(patch_text, encoding="utf-8", newline="\n")
    if test_source is not None:
        (rej_dir / "test_feature.py").write_text(test_source, encoding="utf-8", newline="\n")
    if validation_report is not None:
        validation_report.save(rej_dir / "validation.json")
    if staged_dir is not None and staged_dir.is_dir():
        dst_pkg = rej_dir / "package"
        if dst_pkg.exists():
            shutil.rmtree(dst_pkg, ignore_errors=True)
        shutil.copytree(staged_dir, dst_pkg)
    return rej_dir


def _count_patch_stats(patch_text: str) -> tuple[list[str], int]:
    files: list[str] = []
    seen: set[str] = set()
    added = 0
    for line in patch_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                if target.startswith("b/"):
                    target = target[2:]
                if target not in seen:
                    seen.add(target)
                    files.append(target)
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
    return files, added


def _save_state(run_dir: Path, state: dict[str, Any]) -> None:
    (run_dir / "pipeline_state.json").write_text(
        json.dumps(state, indent=2) + "\n",
        encoding="utf-8",
    )


def run_pipeline(
    count: int = 5,
    max_attempts: int | None = None,
    seed: int | None = None,
    *,
    resume_dir: Path | None = None,
    runs_root: Path | None = None,
    tasks_out_dir: Path | None = None,
    repo_dir: Path | None = None,
    target_config_path: Path | None = None,
    validator_config: ValidationConfig | None = None,
    provider: LLMProvider | None = None,
    preflight_runner: Callable[[Path, str, EvidenceLogger], None] | None = None,
    test_lists_runner: Callable[..., TestListsResult] | None = None,
    validate_runner: Callable[..., ValidationReport] | None = None,
    novelty_fetcher: bool = True,
    harbor_timeout: float = 600.0,
) -> dict[str, Any]:
    """Run (or resume) the full Docimast task factory pipeline end-to-end."""
    resolved_max = max_attempts if max_attempts is not None else count * 5
    resolved_runs_root = Path(runs_root).resolve() if runs_root else DEFAULT_RUNS_ROOT.resolve()
    resolved_tasks_out = Path(tasks_out_dir).resolve() if tasks_out_dir else DEFAULT_TASKS_DIR.resolve()
    resolved_repo = Path(repo_dir).resolve() if repo_dir else DEFAULT_VENDOR_CLICK.resolve()
    resolved_target_cfg = (
        Path(target_config_path).resolve() if target_config_path else DEFAULT_TARGET_CONFIG.resolve()
    )
    val_cfg = validator_config if validator_config is not None else ValidationConfig.from_yaml()

    target_data = _read_target_config(resolved_target_cfg)
    repo_url = str(target_data.get("repo_url", "https://github.com/pallets/click"))
    base_tag = str(target_data.get("base_tag", "unknown"))
    base_commit = str(target_data["base_commit"]).strip()

    if resume_dir is not None:
        run_dir = Path(resume_dir).resolve()
        state_path = run_dir / "pipeline_state.json"
        if not state_path.is_file():
            raise FileNotFoundError(f"Cannot resume: missing {state_path}")
        state: dict[str, Any] = json.loads(state_path.read_text(encoding="utf-8"))
        # Preserve persisted run settings unless caller raises count explicitly
        count = max(count, int(state.get("count", count)))
        resolved_max = max(resolved_max, int(state.get("max_attempts", resolved_max)))
        if seed is None:
            seed = state.get("seed")
    else:
        stamp = datetime.now(timezone.utc).strftime("run_%Y%m%d_%H%M%S")
        run_dir = (resolved_runs_root / stamp).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        state = {
            "run_id": run_dir.name,
            "status": "running",
            "count": count,
            "max_attempts": resolved_max,
            "seed": seed,
            "base_commit": base_commit,
            "preflight_done": False,
            "capability_map_done": False,
            "scheduler_cursor": None,
            "scheduler_used": [],
            "current_area_id": None,
            "current_area_retries": 0,
            "attempts": [],
            "rejected_notes": [],
        }
        _save_state(run_dir, state)

    ev = EvidenceLogger(run_dir)
    prov = provider if provider is not None else create_provider(evidence_logger=ev)
    if prov.evidence_logger is None:
        prov.evidence_logger = ev

    manifest_path = run_dir / "run_manifest.json"
    if not manifest_path.is_file():
        ev.write_manifest(
            repo_url=repo_url,
            base_tag=base_tag,
            base_commit=base_commit,
            provider=prov.provider_name,
            model=prov.model,
            settings={
                "count": count,
                "max_attempts": resolved_max,
                "seed": seed,
                "similarity_threshold": 0.55,
                "validator": {
                    "leakage_similarity_threshold": val_cfg.leakage_similarity_threshold,
                    "mutation_score_threshold": val_cfg.mutation_score_threshold,
                    "max_mutants": val_cfg.max_mutants,
                    "repeatability_runs": val_cfg.repeatability_runs,
                },
            },
        )

    # Step 2a: Preflight
    if not state.get("preflight_done"):
        pf = preflight_runner if preflight_runner is not None else _default_preflight
        pf(resolved_repo, base_commit, ev)
        state["preflight_done"] = True
        _save_state(run_dir, state)
    elif (resolved_repo / ".git").exists():
        # Prune any dangling worktree entries left behind by an interrupted run.
        ev.run_subprocess(["git", "-C", str(resolved_repo), "worktree", "prune"])
        stale_wt = run_dir / "_worktrees"
        if stale_wt.is_dir():
            shutil.rmtree(stale_wt, ignore_errors=True)

    # Step 2b: Capability map once
    cap = _load_or_build_capability_map(resolved_repo, run_dir, state)
    _save_state(run_dir, state)

    area_by_id = {a.area_id: a for a in cap.areas}
    scheduler = AreaScheduler(cap.areas)
    if state.get("scheduler_cursor") is not None:
        scheduler._cursor = int(state["scheduler_cursor"]) % len(cap.areas)
        scheduler._used_in_cycle = set(state.get("scheduler_used", []))
    elif seed is not None:
        scheduler._cursor = abs(int(seed)) % len(cap.areas)

    attempts: list[dict[str, Any]] = list(state.get("attempts", []))
    accepted_ideas: list[FeatureIdea] = [
        FeatureIdea.from_dict(a["idea"])
        for a in attempts
        if a.get("outcome") == "ACCEPTED" and isinstance(a.get("idea"), dict)
    ]
    rejected_notes: list[str] = list(state.get("rejected_notes", []))

    def _logged_harbor(t_dir: Path, agent: str, o_dir: Path, t_out: float) -> HarborResult:
        res = run_harbor(t_dir, agent, o_dir, timeout=t_out)
        ev.log_command(
            command=["harbor", "run", "-p", str(t_dir), "-a", agent, "-k", "1", "-o", str(o_dir)],
            return_code=res.return_code,
            stdout=f"reward={res.reward} passed={len(res.passed_tests)} failed={len(res.failed_tests)}",
            stderr="",
            seconds=res.duration,
        )
        return res

    while len(accepted_ideas) < count and len(attempts) < resolved_max:
        attempt_num = len(attempts) + 1
        attempt_id = f"attempt_{attempt_num:03d}"

        cur_area_id = state.get("current_area_id")
        if cur_area_id and cur_area_id in area_by_id:
            area = area_by_id[cur_area_id]
        else:
            area = scheduler.next_area()
            state["current_area_id"] = area.area_id
            state["current_area_retries"] = 0

        area_retries = int(state.get("current_area_retries", 0))
        size_profile = size_for_slot(len(accepted_ideas))
        t_attempt_start = time.monotonic()
        seq_start = ev._llm_seq

        idea: FeatureIdea | None = None
        instruction: str | None = None
        patch_text: str | None = None
        test_source: str | None = None
        staged_dir: Path | None = None
        val_report: ValidationReport | None = None
        task_id = f"task_{attempt_num:02d}_{_slugify(area.area_id)}"

        fail_stage: str | None = None
        fail_code: str | None = None
        fail_details: str = ""
        files_touched: list[str] = []
        lines_added = 0
        f2p_count = 0
        p2p_count = 0

        try:
            # 1. Propose + variation + novelty
            with ev.stage("propose"):
                idea = propose_idea(
                    provider=prov,
                    area=area,
                    public_api=cap.public_api,
                    size_profile=size_profile,
                    accepted_ideas=accepted_ideas,
                    rejected_notes=rejected_notes[-8:],
                    temperature=min(0.7, 0.35 + 0.1 * area_retries),
                )
            slug_src = idea.new_public_names[0] if idea.new_public_names else idea.title
            task_id = f"task_{attempt_num:02d}_{_slugify(slug_src)}"

            with ev.stage("variation"):
                var_decision = evaluate_variation(
                    idea=idea,
                    accepted=accepted_ideas,
                    provider=prov,
                    similarity_threshold=0.55,
                )
            if not var_decision.accepted:
                fail_stage = "variation"
                fail_code = var_decision.reason_code or "TOO_SIMILAR"
                fail_details = var_decision.details
                raise RuntimeError(fail_details)

            nov = check_novelty(
                idea=idea,
                click_repo_dir=resolved_repo,
                base_commit=base_commit,
                public_api_names=cap.public_name_set(),
                run_dir=run_dir / "novelty" / attempt_id,
                fetch_upstream=novelty_fetcher,
            )
            if not nov.is_novel:
                fail_stage = "novelty"
                fail_code = nov.reason_code or "ALREADY_EXISTS"
                fail_details = nov.details
                raise RuntimeError(fail_details)

            # 2. Instruction
            with ev.stage("instruction"):
                instruction = write_instruction(prov, idea, public_api=cap.public_api)

            # 3. Solution
            with ev.stage("solution"):
                sol = generate_solution(
                    provider=prov,
                    repo_dir=resolved_repo,
                    base_commit=base_commit,
                    idea=idea,
                    instruction_text=instruction,
                    worktree_dir=run_dir / "_worktrees" / attempt_id,
                )
            patch_text = sol.patch_text
            files_touched, lines_added = _count_patch_stats(patch_text)

            # 4. Tests
            with ev.stage("tests"):
                style_sample = load_style_sample(resolved_repo, area.related_tests)
                test_source = generate_tests(
                    provider=prov,
                    instruction_text=instruction,
                    new_public_names=idea.new_public_names,
                    import_paths=_build_import_paths(idea, area),
                    style_sample_test=style_sample,
                )

            # 5. Test lists
            tl_fn = test_lists_runner if test_lists_runner is not None else generate_test_lists
            lists = tl_fn(
                base_commit=base_commit,
                patch_text=patch_text,
                feature_test_source=test_source,
                work_dir=run_dir / "probes" / attempt_id,
                output_dir=run_dir / "test_lists" / attempt_id,
            )
            f2p_count = len(lists.fail_to_pass)
            p2p_count = len(lists.pass_to_pass)

            # 6. Build package in staging
            staging_root = run_dir / "_staging"
            staging_root.mkdir(parents=True, exist_ok=True)
            cand_dir = staging_root / task_id
            if cand_dir.exists():
                shutil.rmtree(cand_dir)
            staged_dir = build_package(
                task_id=task_id,
                idea=idea,
                instruction=instruction,
                patch=patch_text,
                tests=test_source,
                lists=lists,
                out_dir=staging_root,
                target_config_path=resolved_target_cfg,
            )

            # 7. Validate package with ALL gates
            if validate_runner is not None:
                val_report = validate_runner(
                    staged_dir,
                    out_dir=run_dir / "validate" / attempt_id,
                    target_config_path=resolved_target_cfg,
                    timeout=harbor_timeout,
                    config=val_cfg,
                )
            else:
                val_report = validate_task(
                    staged_dir,
                    out_dir=run_dir / "validate" / attempt_id,
                    target_config_path=resolved_target_cfg,
                    timeout=harbor_timeout,
                    runner=_logged_harbor,
                    config=val_cfg,
                )

            if not val_report.accepted:
                fail_stage = "validate"
                fail_code = val_report.reason_code or "VALIDATION_FAILED"
                failed_chk = next((c for c in val_report.checks if not c.passed), None)
                fail_details = failed_chk.details if failed_chk else fail_code
                raise RuntimeError(fail_details)

        except ProviderError as exc:
            fail_stage = fail_stage or ev.current_stage
            fail_code = fail_code or "PROVIDER_ERROR"
            fail_details = str(exc)
        except EditNotApplicableError as exc:
            fail_stage = "solution"
            fail_code = "EDIT_NOT_APPLICABLE"
            fail_details = str(exc)
        except TestListError as exc:
            fail_stage = "test_lists"
            fail_code = exc.reason_code
            fail_details = str(exc)
        except ValueError as exc:
            fail_stage = fail_stage or ev.current_stage
            if "test" in (fail_stage or ""):
                fail_code = "INVALID_TESTS"
            elif "instruction" in (fail_stage or ""):
                fail_code = "INVALID_INSTRUCTION"
            else:
                fail_code = fail_code or "VALUE_ERROR"
            fail_details = str(exc)
        except Exception as exc:
            fail_stage = fail_stage or ev.current_stage
            fail_code = fail_code or "PIPELINE_ERROR"
            fail_details = fail_details or str(exc)

        wall_time = round(time.monotonic() - t_attempt_start, 2)
        tokens_used = _tokens_since(ev, seq_start)

        if fail_code is None and val_report is not None and val_report.accepted and staged_dir is not None and idea is not None:
            final_task_dir = run_dir / "tasks" / task_id
            final_task_dir.parent.mkdir(parents=True, exist_ok=True)
            if final_task_dir.exists():
                shutil.rmtree(final_task_dir)
            shutil.move(str(staged_dir), str(final_task_dir))
            val_report.save(final_task_dir / "validation.json")

            nop_runs = val_report.runs.get("nop", [])
            ora_runs = val_report.runs.get("oracle", [])
            nop_reward = nop_runs[0].get("reward") if nop_runs else 0.0
            ora_reward = ora_runs[0].get("reward") if ora_runs else 1.0
            mut_score = val_report.mutation.get("mutation_score") if val_report.mutation else None

            accepted_ideas.append(idea)
            attempts.append(
                {
                    "attempt_id": attempt_id,
                    "attempt_num": attempt_num,
                    "task_id": task_id,
                    "area_id": area.area_id,
                    "kind": idea.kind,
                    "size_profile": size_profile,
                    "idea": idea.to_dict(),
                    "outcome": "ACCEPTED",
                    "reason_code": None,
                    "details": "All validation gates passed",
                    "stage_failed": None,
                    "artifact_dir": str(final_task_dir),
                    "files_touched": files_touched,
                    "lines_added": lines_added,
                    "fail_to_pass_count": f2p_count,
                    "pass_to_pass_count": p2p_count,
                    "nop_reward": nop_reward,
                    "oracle_reward": ora_reward,
                    "mutation_score": mut_score,
                    "wall_time": wall_time,
                    "tokens": tokens_used,
                }
            )
            # Move on to next area after an accepted task.
            state["current_area_id"] = None
            state["current_area_retries"] = 0
        else:
            code = fail_code or "UNKNOWN_FAILURE"
            rej_dir = _save_rejected_attempt(
                run_dir,
                attempt_id,
                task_id=task_id,
                area_id=area.area_id,
                stage=fail_stage or "unknown",
                reason_code=code,
                details=fail_details,
                idea=idea,
                instruction=instruction,
                patch_text=patch_text,
                test_source=test_source,
                validation_report=val_report,
                staged_dir=staged_dir,
            )
            if staged_dir is not None and staged_dir.exists():
                shutil.rmtree(staged_dir, ignore_errors=True)

            note = f"{attempt_id} (area={area.area_id}, stage={fail_stage}): REJECTED {code} - {fail_details[:200]}"
            rejected_notes.append(note)
            attempts.append(
                {
                    "attempt_id": attempt_id,
                    "attempt_num": attempt_num,
                    "task_id": task_id,
                    "area_id": area.area_id,
                    "kind": idea.kind if idea else None,
                    "size_profile": size_profile,
                    "idea": idea.to_dict() if idea else None,
                    "outcome": "REJECTED",
                    "reason_code": code,
                    "details": fail_details,
                    "stage_failed": fail_stage,
                    "artifact_dir": str(rej_dir),
                    "files_touched": files_touched,
                    "lines_added": lines_added,
                    "fail_to_pass_count": f2p_count,
                    "pass_to_pass_count": p2p_count,
                    "nop_reward": None,
                    "oracle_reward": None,
                    "mutation_score": None,
                    "wall_time": wall_time,
                    "tokens": tokens_used,
                }
            )
            # Retry the same area at most twice after a rejection, then move on.
            next_retries = area_retries + 1
            if next_retries > 2:
                state["current_area_id"] = None
                state["current_area_retries"] = 0
            else:
                state["current_area_retries"] = next_retries

        state["attempts"] = attempts
        state["rejected_notes"] = rejected_notes
        state["scheduler_cursor"] = scheduler._cursor
        state["scheduler_used"] = sorted(scheduler._used_in_cycle)
        _save_state(run_dir, state)
        generate_report(run_dir)

    state["status"] = "completed"
    _save_state(run_dir, state)
    summary = generate_report(run_dir)

    # Step 5: Copy accepted packages to tasks/, preserving base_commit in task.toml
    resolved_tasks_out.mkdir(parents=True, exist_ok=True)
    copied_tasks: list[str] = []
    run_tasks_dir = run_dir / "tasks"
    if run_tasks_dir.is_dir():
        for src_pkg in sorted(p for p in run_tasks_dir.iterdir() if p.is_dir()):
            dst_pkg = resolved_tasks_out / src_pkg.name
            if dst_pkg.exists():
                shutil.rmtree(dst_pkg)
            shutil.copytree(src_pkg, dst_pkg)
            copied_tasks.append(str(dst_pkg))

    summary["run_dir"] = str(run_dir)
    summary["copied_tasks"] = copied_tasks
    return summary
