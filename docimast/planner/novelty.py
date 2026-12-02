"""Novelty checker verifying proposed features do not exist at base commit or upstream main."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from docimast.planner.proposer import FeatureIdea

logger = logging.getLogger(__name__)

_IDENT_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{3,}")
_GENERIC_TERMS = frozenset({
    "click", "command", "group", "option", "argument", "parameter", "context",
    "help", "format", "value", "values", "default", "error", "type", "choice",
    "prompt", "confirm", "style", "echo", "file", "path", "name", "names",
    "callback", "result", "chain", "shell", "complete", "runner", "testing",
})


@dataclass
class NoveltyResult:
    """Outcome and audit trail of ``check_novelty``."""

    is_novel: bool
    reason_code: str | None
    details: str
    evidence: dict[str, Any] = field(default_factory=dict)
    log_path: Path | None = None


def _run_git(repo_dir: Path, args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    """Run a read-only git command safely without ``shell=True``."""
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _derive_search_terms(idea: FeatureIdea) -> list[str]:
    """Build exact names and distinctive feature terms to grep upstream."""
    terms: list[str] = []
    seen: set[str] = set()

    for name in idea.new_public_names:
        cleaned = name.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            terms.append(cleaned)
        if "." in cleaned:
            leaf = cleaned.split(".")[-1].strip()
            if leaf and leaf not in seen and leaf.lower() not in _GENERIC_TERMS:
                seen.add(leaf)
                terms.append(leaf)

    # Also extract snake_case / camelCase compound identifiers from title/summary
    for match in _IDENT_RE.findall(f"{idea.title} {idea.summary}"):
        if "_" in match and match.lower() not in _GENERIC_TERMS and match not in seen:
            seen.add(match)
            terms.append(match)

    return terms


def _grep_ref(repo_dir: Path, ref: str, term: str, paths: list[str]) -> list[str]:
    """Run ``git grep`` against ``ref`` for ``term`` under ``paths``."""
    rc, out, _ = _run_git(repo_dir, ["grep", "-n", "-w", "-F", term, ref, "--", *paths])
    if rc == 0 and out.strip():
        return [line.strip() for line in out.splitlines()[:10]]
    return []


def _search_changelog(repo_dir: Path, ref: str, terms: list[str]) -> dict[str, list[str]]:
    """Search CHANGES.rst and CHANGES.md at ``ref`` for candidate terms."""
    matches: dict[str, list[str]] = {}
    for fname in ("CHANGES.rst", "CHANGES.md"):
        rc, content, _ = _run_git(repo_dir, ["show", f"{ref}:{fname}"])
        if rc != 0 or not content:
            continue
        lines = content.splitlines()
        for term in terms:
            pattern = re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
            hits = [
                f"{fname}:{idx}: {line.strip()}"
                for idx, line in enumerate(lines, start=1)
                if pattern.search(line)
            ]
            if hits:
                matches.setdefault(term, []).extend(hits[:5])
    return matches


def check_novelty(
    idea: FeatureIdea,
    click_repo_dir: Path,
    base_commit: str,
    public_api_names: set[str],
    *,
    run_dir: Path | None = None,
    fetch_upstream: bool = True,
    upstream_ref: str = "origin/main",
) -> NoveltyResult:
    """Verify proposed feature names and key terms do not already exist at base or upstream main."""
    repo_dir = Path(click_repo_dir).resolve()
    names_checked = [n.strip() for n in idea.new_public_names if n.strip()]
    terms_searched = _derive_search_terms(idea)

    # (a) Base commit checks: public API listing + git grep on base commit
    api_lower = {n.lower() for n in public_api_names}
    base_api_hits: list[str] = []
    base_grep_matches: dict[str, list[str]] = {}

    for name in names_checked:
        leaf = name.split(".")[-1]
        if name in public_api_names or name.lower() in api_lower or leaf in public_api_names:
            base_api_hits.append(name)
        hits = _grep_ref(repo_dir, base_commit, leaf, ["src/"])
        if hits:
            base_grep_matches[name] = hits

    # (b) Fetch upstream main, grep src/, and search CHANGES.rst / CHANGES.md
    fetch_status = "skipped"
    if fetch_upstream:
        rc, out, err = _run_git(repo_dir, ["fetch", "origin", "main"])
        fetch_status = "ok" if rc == 0 else f"failed (rc={rc}): {(err or out).strip()}"

    upstream_ref_exists = _run_git(repo_dir, ["rev-parse", "--verify", upstream_ref])[0] == 0
    upstream_grep_matches: dict[str, list[str]] = {}
    changelog_matches: dict[str, list[str]] = {}

    if upstream_ref_exists:
        for term in terms_searched:
            hits = _grep_ref(repo_dir, upstream_ref, term, ["src/"])
            if hits:
                upstream_grep_matches[term] = hits
        changelog_matches = _search_changelog(repo_dir, upstream_ref, terms_searched)
    else:
        # Fallback to checking changelog at base_commit if upstream ref is absent
        changelog_matches = _search_changelog(repo_dir, base_commit, terms_searched)

    exists_at_base = bool(base_api_hits or base_grep_matches)
    exists_upstream = bool(upstream_grep_matches or changelog_matches)
    is_novel = not (exists_at_base or exists_upstream)

    if is_novel:
        reason_code = None
        details = f"Verified novel across base ({base_commit[:8]}) and {upstream_ref}: checked {terms_searched}"
    else:
        reason_code = "ALREADY_EXISTS"
        reasons: list[str] = []
        if base_api_hits:
            reasons.append(f"in public API: {base_api_hits}")
        if base_grep_matches:
            reasons.append(f"in base src/: {list(base_grep_matches)}")
        if upstream_grep_matches:
            reasons.append(f"in {upstream_ref} src/: {list(upstream_grep_matches)}")
        if changelog_matches:
            reasons.append(f"in changelog: {list(changelog_matches)}")
        details = "; ".join(reasons)
        logger.warning("Rejected idea '%s' as ALREADY_EXISTS: %s", idea.title, details)

    evidence: dict[str, Any] = {
        "title": idea.title,
        "area": idea.area,
        "base_commit": base_commit,
        "upstream_ref": upstream_ref,
        "upstream_ref_exists": upstream_ref_exists,
        "fetch_status": fetch_status,
        "names_checked": names_checked,
        "terms_searched": terms_searched,
        "base_api_hits": base_api_hits,
        "base_grep_matches": base_grep_matches,
        "upstream_grep_matches": upstream_grep_matches,
        "changelog_matches": changelog_matches,
        "is_novel": is_novel,
        "reason_code": reason_code,
    }

    log_path: Path | None = None
    if run_dir is not None:
        planner_dir = Path(run_dir).resolve() / "planner"
        planner_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "_", idea.title.lower()).strip("_")[:50] or "idea"
        log_path = planner_dir / f"novelty_{slug}.json"
        log_path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")

    return NoveltyResult(
        is_novel=is_novel,
        reason_code=reason_code,
        details=details,
        evidence=evidence,
        log_path=log_path,
    )
