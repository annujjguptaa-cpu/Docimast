"""Generate reference solutions as JSON edit blocks and apply them to a git worktree."""

from __future__ import annotations

import ast
import builtins
import logging
import os
import re
import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Sequence

from docimast.planner.proposer import FeatureIdea
from docimast.providers.base import LLMProvider

logger = logging.getLogger(__name__)

EDITS_JSON_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "file": {"type": "string"},
            "search": {"type": "string"},
            "replace": {"type": "string"},
        },
        "required": ["file", "search", "replace"],
    },
}
_BACKTICK_IDENT_RE = re.compile(r"`([a-zA-Z_][a-zA-Z0-9_\.]*)`")


class EditNotApplicableError(RuntimeError):
    """Raised when an edit block's search text is missing or ambiguous (EDIT_NOT_APPLICABLE)."""


@dataclass
class EditBlock:
    """Single search/replace edit targeting one repository file."""

    file: str
    search: str
    replace: str

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "EditBlock":
        if not isinstance(raw, dict):
            raise EditNotApplicableError(f"EDIT_NOT_APPLICABLE: edit item must be object, got {type(raw).__name__}")
        file_path = str(raw.get("file", "")).strip()
        search = raw.get("search")
        replace = raw.get("replace")
        if not file_path or not isinstance(search, str) or not isinstance(replace, str):
            raise EditNotApplicableError(f"EDIT_NOT_APPLICABLE: invalid edit block keys in {raw!r}")
        return cls(file=file_path, search=search, replace=replace)


@dataclass
class SolutionArtifact:
    """Generated reference solution patch and metadata."""

    edits: list[EditBlock]
    patch_text: str
    agent_mode: str
    modified_files: list[str]


def _defined_and_referenced_globals(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Collect module-level defined/imported names and Capitalized Load references."""
    defined: set[str] = set(dir(builtins))
    referenced: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                defined.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    defined.add(alias.asname or alias.name)
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            defined.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id and node.id[0].isupper() and not node.id.isupper():
                referenced.add(node.id)

    return defined, referenced


def _check_new_undefined_names(wt_file: Path, base_text: str) -> None:
    """Reject edits that introduce undefined CamelCase symbols (e.g. missing imports)."""
    new_text = wt_file.read_text(encoding="utf-8")
    new_tree = ast.parse(new_text, filename=str(wt_file))
    base_tree = ast.parse(base_text, filename=str(wt_file))

    base_def, base_ref = _defined_and_referenced_globals(base_tree)
    base_unknown = base_ref - base_def

    new_def, new_ref = _defined_and_referenced_globals(new_tree)
    introduced = sorted((new_ref - new_def) - base_unknown)
    if introduced:
        raise EditNotApplicableError(
            f"EDIT_NOT_APPLICABLE: undefined symbol(s) {introduced} in {wt_file.name}; add the missing import(s)."
        )


def _numbered_slice(lines: list[str], start_line: int, end_line: int) -> str:
    """Format 1-indexed inclusive line slice with line numbers."""
    start = max(1, start_line)
    end = min(len(lines), end_line)
    return "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1))


def extract_relevant_source(
    repo_dir: Path,
    idea: FeatureIdea,
    instruction_text: str,
    max_lines_per_file: int = 1200,
) -> str:
    """Extract ONLY relevant files or AST sections with line numbers for prompt context."""
    root = Path(repo_dir).resolve()
    target_files = list(dict.fromkeys(idea.target_files))
    if not target_files:
        target_files = ["src/click/core.py"]

    mentioned = set(_BACKTICK_IDENT_RE.findall(instruction_text))
    mentioned.update(idea.new_public_names)
    mentioned.update(t.split(".")[-1] for t in list(mentioned) if "." in t)
    for sym in (
        "Command", "Group", "Option", "Argument", "Parameter", "Context", "CliRunner",
        "Choice", "HelpFormatter", "prompt", "confirm", "format_options", "format_arguments",
        "isolation", "make_env", "invoke", "parse_args", "consume_value", "type_cast_value",
        "handle_parse_result", "prompt_for_value",
    ):
        if sym.lower() in instruction_text.lower():
            mentioned.add(sym)

    chunks: list[str] = []
    for rel_path in target_files:
        file_path = (root / rel_path).resolve()
        if not file_path.is_file():
            continue
        text = file_path.read_text(encoding="utf-8")
        lines = text.splitlines()

        if len(lines) <= max_lines_per_file:
            chunks.append(f"=== FILE: {rel_path} (lines 1-{len(lines)}) ===\n" + _numbered_slice(lines, 1, len(lines)))
            continue

        # Large file (e.g., src/click/core.py): include top imports + targeted AST classes/methods
        sections: list[str] = [_numbered_slice(lines, 1, min(60, len(lines)))]
        budget = max_lines_per_file - 60

        try:
            tree = ast.parse(text, filename=rel_path)
            matching_top: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []
            for node in tree.body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if node.name in mentioned:
                    matching_top.append(node)
                elif isinstance(node, ast.ClassDef) and any(
                    isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) and c.name in mentioned
                    for c in node.body
                ):
                    matching_top.append(node)

            if not matching_top:
                matching_top = [
                    n for n in tree.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                ][:6]

            per_node_budget = max(80, budget // max(1, len(matching_top)))
            for node in matching_top:
                if budget <= 0:
                    break
                end_ln = getattr(node, "end_lineno", node.lineno)
                if end_ln - node.lineno + 1 <= min(budget, per_node_budget):
                    sections.append(
                        f"... ({rel_path}:{node.lineno}-{end_ln}) ...\n"
                        + _numbered_slice(lines, node.lineno, end_ln)
                    )
                    budget -= (end_ln - node.lineno + 1)
                elif isinstance(node, ast.ClassDef):
                    header_end = min(end_ln, node.lineno + 45)
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            header_end = max(node.lineno, child.lineno - 1)
                            break
                    # Cap header to avoid multi-hundred-line docstrings exhausting budget
                    header_cap = min(header_end, node.lineno + 30)
                    sections.append(
                        f"... ({rel_path}:{node.lineno}-{header_cap} class header) ...\n"
                        + _numbered_slice(lines, node.lineno, header_cap)
                    )
                    # Also include class attribute annotations just before __init__
                    if header_end > header_cap:
                        ann_start = max(header_cap + 1, header_end - 25)
                        sections.append(
                            f"... ({rel_path}:{ann_start}-{header_end} class attrs) ...\n"
                            + _numbered_slice(lines, ann_start, header_end)
                        )
                    budget -= 55

                    node_budget = min(budget, per_node_budget)
                    for child in node.body:
                        if node_budget <= 0 or budget <= 0:
                            break
                        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            continue
                        if (
                            child.name != "__init__"
                            and child.name not in mentioned
                            and not any(m.lower() in child.name.lower() for m in mentioned if len(m) >= 5)
                        ):
                            continue
                        c_end = getattr(child, "end_lineno", child.lineno)
                        c_len = c_end - child.lineno + 1
                        if c_len > budget:
                            continue
                        sections.append(
                            f"... ({rel_path}:{child.lineno}-{c_end} {node.name}.{child.name}) ...\n"
                            + _numbered_slice(lines, child.lineno, c_end)
                        )
                        node_budget -= c_len
                        budget -= c_len
        except SyntaxError:
            sections.append(_numbered_slice(lines, 1, max_lines_per_file))

        chunks.append(f"=== FILE: {rel_path} (total {len(lines)} lines, relevant excerpts) ===\n" + "\n\n".join(sections))

    return "\n\n".join(chunks)


def apply_edits(workdir: Path, edits: Sequence[EditBlock | dict[str, Any]]) -> list[str]:
    """Apply search/replace edit blocks inside ``workdir``.

    Rejects any block whose ``search`` text is missing or appears more than once
    with ``EditNotApplicableError`` (``EDIT_NOT_APPLICABLE``).
    """
    root = Path(workdir).resolve()
    parsed = [e if isinstance(e, EditBlock) else EditBlock.from_dict(e) for e in edits]
    if not parsed:
        raise EditNotApplicableError("EDIT_NOT_APPLICABLE: edit list is empty.")

    modified: list[str] = []
    for idx, block in enumerate(parsed, start=1):
        if not block.search:
            raise EditNotApplicableError(f"EDIT_NOT_APPLICABLE: block #{idx} has empty search text.")

        rel = Path(block.file)
        if rel.is_absolute():
            raise EditNotApplicableError(f"EDIT_NOT_APPLICABLE: block #{idx} uses absolute path {block.file!r}.")
        target = (root / rel).resolve()
        if not target.is_relative_to(root):
            raise EditNotApplicableError(f"EDIT_NOT_APPLICABLE: block #{idx} escapes workdir: {block.file!r}.")
        if not target.is_file():
            raise EditNotApplicableError(f"EDIT_NOT_APPLICABLE: target file does not exist: {block.file!r}.")

        content = target.read_text(encoding="utf-8").replace("\r\n", "\n")
        search_norm = block.search.replace("\r\n", "\n")
        replace_norm = block.replace.replace("\r\n", "\n")

        count = content.count(search_norm)
        if count == 0:
            raise EditNotApplicableError(
                f"EDIT_NOT_APPLICABLE: block #{idx} search text not found in {block.file}."
            )
        if count > 1:
            raise EditNotApplicableError(
                f"EDIT_NOT_APPLICABLE: block #{idx} search text matched {count} times in {block.file} (must be unique)."
            )

        updated = content.replace(search_norm, replace_norm, 1)
        target.write_bytes(updated.encode("utf-8"))
        rel_posix = rel.as_posix()
        if rel_posix not in modified:
            modified.append(rel_posix)

    return modified


@contextmanager
def temporary_worktree(repo_dir: Path, base_commit: str, worktree_dir: Path) -> Iterator[Path]:
    """Create a fresh detached git worktree at ``base_commit`` and always clean it up."""
    repo = Path(repo_dir).resolve()
    wt = Path(worktree_dir).resolve()
    if wt.exists():
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], check=False, capture_output=True)
        shutil.rmtree(wt, ignore_errors=True)
    wt.parent.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), base_commit],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to create git worktree at {base_commit}: {proc.stderr or proc.stdout}")

    try:
        yield wt
    finally:
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
            capture_output=True,
            check=False,
        )
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True, check=False)


def _run_claude_code_in_worktree(workdir: Path, instruction_text: str) -> str:
    """Optional AGENT_MODE=claude-code headless fallback producing a git diff."""
    prompt = (
        "Implement the following feature in this Click repository. "
        "Modify only the necessary source files under src/click/. Do not modify tests/.\n\n"
        f"{instruction_text}"
    )
    proc = subprocess.run(
        ["claude", "-p", prompt, "--output-format", "text"],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"claude-code exited {proc.returncode}: {proc.stderr or proc.stdout}")
    diff_proc = subprocess.run(
        ["git", "-C", str(workdir), "diff"],
        capture_output=True,
        text=True,
        check=True,
    )
    return diff_proc.stdout.replace("\r\n", "\n")


def generate_solution(
    provider: LLMProvider,
    repo_dir: Path,
    base_commit: str,
    idea: FeatureIdea,
    instruction_text: str,
    worktree_dir: Path,
    *,
    temperature: float = 0.2,
    max_attempts: int = 3,
) -> SolutionArtifact:
    """Generate edit blocks (or run claude-code if AGENT_MODE=claude-code), apply in a fresh worktree, and return git diff."""
    agent_mode = os.environ.get("AGENT_MODE", "").strip().lower() or "provider"

    if agent_mode == "claude-code":
        with temporary_worktree(repo_dir, base_commit, worktree_dir) as wt:
            patch_text = _run_claude_code_in_worktree(wt, instruction_text)
            if not patch_text.strip():
                raise EditNotApplicableError("EDIT_NOT_APPLICABLE: claude-code produced an empty git diff.")
            status = subprocess.check_output(["git", "-C", str(wt), "diff", "--name-only"], text=True)
            modified = [line.strip() for line in status.splitlines() if line.strip()]
            return SolutionArtifact(
                edits=[],
                patch_text=patch_text,
                agent_mode="claude-code",
                modified_files=modified,
            )

    source_context = extract_relevant_source(repo_dir, idea, instruction_text)
    system_prompt = (
        "You are an expert Python maintainer implementing a feature in pallets/click. "
        "Respond with ONLY a JSON array of edit-block objects, where each object has exact keys: "
        '"file" (repo-relative path like "src/click/core.py"), '
        '"search" (exact verbatim multi-line snippet from the file that appears ONCE), and '
        '"replace" (the replacement snippet). Never rewrite whole files.'
    )
    base_user_prompt = (
        "Implement the feature described below in pallets/click.\n\n"
        f"=== SPECIFICATION ===\n{instruction_text}\n\n"
        f"=== RELEVANT SOURCE (with line numbers for reference; omit line numbers in search/replace) ===\n"
        f"{source_context}\n\n"
        "RULES:\n"
        "1. Return ONLY a JSON array of objects: [{\"file\": \"...\", \"search\": \"...\", \"replace\": \"...\"}].\n"
        "2. Each 'search' string MUST match exact characters and indentation in the file (WITHOUT line-number prefixes) "
        "and MUST include enough context to be unique in that file.\n"
        "3. Edit ONLY source files under src/click/. Do not edit tests/.\n"
        "4. Preserve existing public behavior and to_info_dict compatibility unless explicitly required.\n"
        "5. Check the top-of-file imports shown above: if your replacement references any class or exception "
        "(such as BadParameter, UsageError, or NoSuchCommand) not already imported in that file, add the import.\n"
        "6. Trace every edge case step-by-step (variable reassignments, empty vs default input, order of checks, "
        "and exception types) so there are no subtle state or off-by-one bugs."
    )

    current_user = base_user_prompt
    last_err = "unknown error"

    for attempt in range(1, max_attempts + 1):
        raw_edits = provider.chat_json(
            system=system_prompt,
            user=current_user,
            temperature=temperature,
            json_schema=EDITS_JSON_SCHEMA,
        )
        edits = [EditBlock.from_dict(item) for item in raw_edits]

        with temporary_worktree(repo_dir, base_commit, worktree_dir) as wt:
            try:
                base_texts: dict[str, str] = {}
                for item in edits:
                    cand = (wt / item.file).resolve()
                    if cand.is_file() and item.file not in base_texts:
                        base_texts[item.file] = cand.read_text(encoding="utf-8")
                modified = apply_edits(wt, edits)
                for rel_mod in modified:
                    _check_new_undefined_names(wt / rel_mod, base_texts.get(rel_mod, ""))
            except (EditNotApplicableError, SyntaxError) as exc:
                last_err = str(exc)
                logger.warning("Solution edit application failed (attempt %d/%d): %s", attempt, max_attempts, last_err)
                current_user = (
                    f"{base_user_prompt}\n\n"
                    f"[Retry {attempt}/{max_attempts - 1}] Previous edit blocks failed: {last_err}. "
                    "Ensure every 'search' snippet matches the source verbatim (no line numbers) and is unique."
                )
                continue

            diff_proc = subprocess.run(
                ["git", "-C", str(wt), "diff"],
                capture_output=True,
                text=True,
                check=True,
            )
            patch_text = diff_proc.stdout.replace("\r\n", "\n")
            if not patch_text.strip():
                last_err = "EDIT_NOT_APPLICABLE: git diff was empty after applying edits."
                continue

            return SolutionArtifact(
                edits=edits,
                patch_text=patch_text,
                agent_mode="provider",
                modified_files=modified,
            )

    raise EditNotApplicableError(f"EDIT_NOT_APPLICABLE after {max_attempts} attempts: {last_err}")
