"""Generate Markdown/JSON benchmark reports and verify run reproducibility."""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from docimast.planner.proposer import FeatureIdea
from docimast.planner.variation import compute_similarity
from docimast.validator.checks import HarborRunner
from docimast.validator.harbor_runner import run_harbor

logger = logging.getLogger(__name__)


def _collect_models_and_tokens(run_dir: Path) -> tuple[list[str], int]:
    """Read logs/llm_*.json to collect unique models used and total estimated tokens."""
    logs_dir = run_dir / "logs"
    models: set[str] = set()
    total_tokens = 0
    if not logs_dir.is_dir():
        return [], 0

    for path in sorted(logs_dir.glob("llm_*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        prov = str(payload.get("provider", "")).strip()
        model = str(payload.get("model", "")).strip()
        if prov and model:
            models.add(f"{prov}/{model}")
        tok = payload.get("tokens")
        if isinstance(tok, dict) and isinstance(tok.get("total_tokens"), int):
            total_tokens += tok["total_tokens"]
    return sorted(models), total_tokens


def _build_variation_matrix(accepted_attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute pairwise idea similarity scores across accepted tasks."""
    ideas: list[tuple[str, str, FeatureIdea]] = []
    for entry in accepted_attempts:
        raw_idea = entry.get("idea")
        if not isinstance(raw_idea, dict):
            continue
        ideas.append((str(entry["task_id"]), str(entry.get("area_id", "")), FeatureIdea.from_dict(raw_idea)))

    matrix: list[dict[str, Any]] = []
    for tid_a, area_a, idea_a in ideas:
        sims: dict[str, float] = {}
        for tid_b, _area_b, idea_b in ideas:
            if tid_a == tid_b:
                sims[tid_b] = 1.0
            else:
                sims[tid_b] = round(compute_similarity(idea_a, idea_b), 4)
        others = [v for k, v in sims.items() if k != tid_a]
        matrix.append(
            {
                "task_id": tid_a,
                "area": area_a,
                "max_similarity_to_others": round(max(others), 4) if others else 0.0,
                "similarities": sims,
            }
        )
    return matrix


def generate_report(run_dir: Path) -> dict[str, Any]:
    """Generate ``summary.json`` and ``report.md`` inside ``run_dir`` from recorded pipeline state."""
    resolved = Path(run_dir).resolve()
    state_path = resolved / "pipeline_state.json"
    if not state_path.is_file():
        raise FileNotFoundError(f"Missing pipeline_state.json in {resolved}")

    state = json.loads(state_path.read_text(encoding="utf-8"))
    manifest_path = resolved / "run_manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.is_file()
        else {}
    )

    attempts: list[dict[str, Any]] = list(state.get("attempts", []))
    accepted_attempts = [a for a in attempts if a.get("outcome") == "ACCEPTED"]
    rejected_attempts = [a for a in attempts if a.get("outcome") != "ACCEPTED"]

    reason_counts = Counter(
        str(a.get("reason_code") or "UNKNOWN") for a in rejected_attempts
    )

    models_used, total_tokens = _collect_models_and_tokens(resolved)
    if not models_used and manifest.get("provider") and manifest.get("model"):
        models_used = [f"{manifest['provider']}/{manifest['model']}"]

    per_task: list[dict[str, Any]] = []
    for entry in accepted_attempts:
        per_task.append(
            {
                "task_id": entry.get("task_id"),
                "area": entry.get("area_id"),
                "kind": entry.get("kind"),
                "files_touched": len(entry.get("files_touched", [])),
                "lines_added": entry.get("lines_added", 0),
                "fail_to_pass_count": entry.get("fail_to_pass_count", 0),
                "pass_to_pass_count": entry.get("pass_to_pass_count", 0),
                "nop_reward": entry.get("nop_reward"),
                "oracle_reward": entry.get("oracle_reward"),
                "mutation_score": entry.get("mutation_score"),
                "wall_time": round(float(entry.get("wall_time", 0.0)), 2),
                "tokens": int(entry.get("tokens", 0)),
            }
        )

    variation_matrix = _build_variation_matrix(accepted_attempts)
    base_commit = str(manifest.get("base_commit") or state.get("base_commit") or "")

    summary: dict[str, Any] = {
        "run_id": resolved.name,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": state.get("status", "unknown"),
        "base_commit": base_commit,
        "repo_url": manifest.get("repo_url", ""),
        "base_tag": manifest.get("base_tag", ""),
        "models_used": models_used,
        "total_tokens": total_tokens,
        "attempts": len(attempts),
        "accepted": len(accepted_attempts),
        "rejected": len(rejected_attempts),
        "rejection_reasons": dict(sorted(reason_counts.items())),
        "tasks": per_task,
        "rejected_attempts": [
            {
                "attempt_id": a.get("attempt_id"),
                "area": a.get("area_id"),
                "stage": a.get("stage_failed"),
                "reason_code": a.get("reason_code"),
                "details": a.get("details"),
            }
            for a in rejected_attempts
        ],
        "variation_matrix": variation_matrix,
    }

    (resolved / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    # Render Markdown report.md
    lines: list[str] = [
        f"# Docimast Run Report: `{resolved.name}`",
        "",
        f"- **Status:** {summary['status']}",
        f"- **Base commit:** `{base_commit}` (`{summary['base_tag']}` from {summary['repo_url']})",
        f"- **Models used:** {', '.join(f'`{m}`' for m in models_used) or 'none'}",
        f"- **Counts:** attempts=`{summary['attempts']}`, accepted=`{summary['accepted']}`, rejected=`{summary['rejected']}` (`accepted + rejected = {summary['accepted'] + summary['rejected']}`)",
        f"- **Total tokens (logged):** `{total_tokens}`",
        "",
        "## Rejection Reasons",
        "",
    ]
    if reason_counts:
        lines.append("| Reason Code | Count |")
        lines.append("|---|---:|")
        for code, cnt in sorted(reason_counts.items()):
            lines.append(f"| `{code}` | {cnt} |")
    else:
        lines.append("No rejected attempts.")

    lines.extend(["", "## Accepted Tasks", ""])
    if per_task:
        lines.append(
            "| Task ID | Area | Kind | Files | Lines+ | F2P | P2P | Nop | Oracle | Mutation | Wall (s) | Tokens |"
        )
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for row in per_task:
            mut_str = f"{row['mutation_score']:.2f}" if isinstance(row["mutation_score"], (int, float)) else "-"
            lines.append(
                f"| `{row['task_id']}` | `{row['area']}` | `{row['kind']}` | "
                f"{row['files_touched']} | {row['lines_added']} | "
                f"{row['fail_to_pass_count']} | {row['pass_to_pass_count']} | "
                f"{row['nop_reward']} | {row['oracle_reward']} | {mut_str} | "
                f"{row['wall_time']:.2f} | {row['tokens']} |"
            )
    else:
        lines.append("No accepted tasks yet.")

    lines.extend(["", "## Variation Matrix", ""])
    if variation_matrix:
        task_ids = [m["task_id"] for m in variation_matrix]
        header = "| Task ID | Area | Max Sim | " + " | ".join(f"`{t}`" for t in task_ids) + " |"
        sep = "|---|---|---:|" + "|".join("---:" for _ in task_ids) + "|"
        lines.extend([header, sep])
        for row in variation_matrix:
            scores = " | ".join(f"{row['similarities'][t]:.2f}" for t in task_ids)
            lines.append(
                f"| `{row['task_id']}` | `{row['area']}` | {row['max_similarity_to_others']:.2f} | {scores} |"
            )
    else:
        lines.append("No accepted tasks to compare.")

    if rejected_attempts:
        lines.extend(["", "## Rejected Attempts", ""])
        for rej in summary["rejected_attempts"]:
            lines.append(
                f"- `{rej['attempt_id']}` (`{rej['area']}`, stage=`{rej['stage']}`): "
                f"**{rej['reason_code']}** — {rej['details']}"
            )

    (resolved / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def reproduce_run(
    run_dir: Path,
    *,
    runner: HarborRunner = run_harbor,
    timeout: float = 600.0,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Re-run Harbor nop and oracle for every accepted task in ``run_dir`` and compare rewards."""
    resolved = Path(run_dir).resolve()
    tasks_dir = resolved / "tasks"
    summary_path = resolved / "summary.json"
    recorded_by_task: dict[str, tuple[float | None, float | None]] = {}

    if summary_path.is_file():
        summary_data = json.loads(summary_path.read_text(encoding="utf-8"))
        for item in summary_data.get("tasks", []):
            tid = item.get("task_id")
            if tid:
                recorded_by_task[tid] = (item.get("nop_reward"), item.get("oracle_reward"))

    task_dirs = sorted(p for p in tasks_dir.iterdir() if p.is_dir()) if tasks_dir.is_dir() else []
    repro_work = (Path(out_dir).resolve() if out_dir else (resolved / "reproduce_runs")).resolve()
    repro_work.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    all_matched = bool(task_dirs)

    for task_path in task_dirs:
        tid = task_path.name
        rec_nop, rec_oracle = recorded_by_task.get(tid, (None, None))
        val_json = task_path / "validation.json"
        if (rec_nop is None or rec_oracle is None) and val_json.is_file():
            val_data = json.loads(val_json.read_text(encoding="utf-8"))
            nop_runs = val_data.get("runs", {}).get("nop", [])
            ora_runs = val_data.get("runs", {}).get("oracle", [])
            if nop_runs and rec_nop is None:
                rec_nop = nop_runs[0].get("reward")
            if ora_runs and rec_oracle is None:
                rec_oracle = ora_runs[0].get("reward")

        nop_res = runner(task_path, "nop", repro_work / f"{tid}_nop", timeout)
        ora_res = runner(task_path, "oracle", repro_work / f"{tid}_oracle", timeout)

        matched = (nop_res.reward == rec_nop) and (ora_res.reward == rec_oracle)
        if not matched:
            all_matched = False

        results.append(
            {
                "task_id": tid,
                "status": "MATCH" if matched else "MISMATCH",
                "recorded_nop": rec_nop,
                "rerun_nop": nop_res.reward,
                "recorded_oracle": rec_oracle,
                "rerun_oracle": ora_res.reward,
            }
        )

    payload = {
        "run_id": resolved.name,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "all_matched": all_matched,
        "results": results,
    }
    (resolved / "reproduce.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload
