"""AST mutation engine targeting only lines added by a task's solution patch."""

from __future__ import annotations

import ast
import difflib
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from docimast.validator.checks import CheckResult
from docimast.validator.docker_eval import (
    DockerProbeResult,
    _parse_base_commit_from_task,
    apply_unified_patch_in_memory,
    ensure_task_docker_image,
    load_base_sources,
    run_docker_pytest_scenarios,
)

logger = logging.getLogger(__name__)


@dataclass
class Mutant:
    """Single AST mutation candidate and its unified diff against the patched source."""

    mutant_id: str
    file: str
    line: int
    operator: str
    description: str
    original_snippet: str
    mutated_snippet: str
    patch_text: str


@dataclass
class MutantResult:
    """Execution outcome for one mutant tested against fail_to_pass tests."""

    mutant_id: str
    file: str
    line: int
    operator: str
    description: str
    original_snippet: str
    mutated_snippet: str
    killed: bool
    return_code: int


@dataclass
class MutationReport:
    """Summary and per-mutant results of mutation testing."""

    total: int
    killed: int
    survived: int
    mutation_score: float
    threshold: float
    results: list[MutantResult] = field(default_factory=list)
    report_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "killed": self.killed,
            "survived": self.survived,
            "mutation_score": round(self.mutation_score, 4),
            "threshold": self.threshold,
            "mutants": [asdict(r) for r in self.results],
        }


MutantRunner = Callable[[Path, Path, list[tuple[str, str]], list[str]], list[DockerProbeResult]]


def parse_added_line_numbers(patch_text: str) -> dict[str, set[int]]:
    """Return 1-indexed line numbers in the patched file added by ``patch_text``."""
    added: dict[str, set[int]] = {}
    current_file: str | None = None
    new_lineno = 0

    for line in patch_text.replace("\r\n", "\n").splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current_file = None
            else:
                if target.startswith("b/"):
                    target = target[2:]
                current_file = target
                if current_file.endswith(".py"):
                    added.setdefault(current_file, set())
            continue
        if current_file is None or not current_file.endswith(".py"):
            continue
        if line.startswith("@@ "):
            parts = line.split("@@")[1].strip().split()
            if len(parts) >= 2 and parts[1].startswith("+"):
                new_range = parts[1][1:]
                new_lineno = int(new_range.split(",")[0])
            continue
        if line.startswith("+") and not line.startswith("+++"):
            added[current_file].add(new_lineno)
            new_lineno += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        elif line.startswith("\\"):
            continue
        else:
            new_lineno += 1

    return {path: lines for path, lines in added.items() if lines}


def _line_col_to_char_offset(source: str, lineno: int, col_bytes: int) -> int:
    """Convert 1-based AST (lineno, UTF-8 byte col_offset) to Python string index."""
    lines = source.splitlines(keepends=True)
    prefix = sum(len(lines[i]) for i in range(lineno - 1))
    line_bytes = lines[lineno - 1].encode("utf-8")
    col_chars = len(line_bytes[:col_bytes].decode("utf-8", errors="replace"))
    return prefix + col_chars


def _node_span(source: str, node: ast.AST) -> tuple[int, int] | None:
    """Return character (start, end) offsets for an AST node, or None if incomplete."""
    lineno = getattr(node, "lineno", None)
    col = getattr(node, "col_offset", None)
    end_lineno = getattr(node, "end_lineno", None)
    end_col = getattr(node, "end_col_offset", None)
    if lineno is None or col is None or end_lineno is None or end_col is None:
        return None
    start = _line_col_to_char_offset(source, lineno, col)
    end = _line_col_to_char_offset(source, end_lineno, end_col)
    if start >= end:
        return None
    return start, end


def _is_overload_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True if a function is a typing.overload stub declaration."""
    for dec in node.decorator_list:
        text = ast.unparse(dec)
        if text == "overload" or text.endswith(".overload"):
            return True
    return False


def _docstring_expr_ids(tree: ast.AST) -> set[int]:
    """Return id() of AST Expr nodes representing module/class/function docstrings."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0]))
    return ids


def _collect_ignored_node_ids(tree: ast.AST) -> set[int]:
    """Collect AST node ids belonging to annotations, docstrings, overloads, and TYPE_CHECKING."""
    ignored: set[int] = set()
    doc_exprs = _docstring_expr_ids(tree)
    for node in ast.walk(tree):
        if id(node) in doc_exprs:
            for sub in ast.walk(node):
                ignored.add(id(sub))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_overload_function(node):
                for sub in ast.walk(node):
                    ignored.add(id(sub))
                continue
            if node.returns is not None:
                for sub in ast.walk(node.returns):
                    ignored.add(id(sub))
            all_args = (
                list(node.args.posonlyargs)
                + list(node.args.args)
                + list(node.args.kwonlyargs)
                + ([node.args.vararg] if node.args.vararg else [])
                + ([node.args.kwarg] if node.args.kwarg else [])
            )
            for arg in all_args:
                if arg.annotation is not None:
                    for sub in ast.walk(arg.annotation):
                        ignored.add(id(sub))
        elif isinstance(node, ast.AnnAssign):
            for sub in ast.walk(node.annotation):
                ignored.add(id(sub))
            if node.value is None:
                ignored.add(id(node))
        elif isinstance(node, ast.If):
            test_src = ast.unparse(node.test)
            if "TYPE_CHECKING" in test_src:
                for sub in ast.walk(node):
                    ignored.add(id(sub))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for sub in ast.walk(node):
                ignored.add(id(sub))
    return ignored


_COMPARE_FLIP_MAP: dict[type[ast.cmpop], tuple[str, str]] = {
    ast.Eq: ("==", "!="),
    ast.NotEq: ("!=", "=="),
    ast.Lt: ("<", ">="),
    ast.GtE: (">=", "<"),
    ast.Gt: (">", "<="),
    ast.LtE: ("<=", ">"),
    ast.Is: ("is", "is not"),
    ast.IsNot: ("is not", "is"),
    ast.In: ("in", "not in"),
    ast.NotIn: ("not in", "in"),
}

_BINOP_SWAP_MAP: dict[type[ast.operator], str] = {
    ast.Add: "-",
    ast.Sub: "+",
    ast.Mult: "//",
    ast.FloorDiv: "*",
    ast.Div: "*",
    ast.Mod: "*",
}


def _make_unified_patch(relpath: str, original_source: str, mutated_source: str) -> str:
    """Create a unified git-style diff patching ``relpath`` from original to mutated."""
    diff = difflib.unified_diff(
        original_source.splitlines(keepends=True),
        mutated_source.splitlines(keepends=True),
        fromfile=f"a/{relpath}",
        tofile=f"b/{relpath}",
    )
    return "".join(diff)


def generate_mutants(
    patched_sources: dict[str, str],
    added_lines: dict[str, set[int]],
    max_mutants: int = 20,
) -> list[Mutant]:
    """Generate up to ``max_mutants`` AST mutants targeting only ``added_lines``."""
    raw_candidates: list[Mutant] = []
    seen_patched: set[tuple[str, str]] = set()

    def _add_candidate(
        relpath: str,
        source: str,
        lineno: int,
        operator: str,
        description: str,
        start: int,
        end: int,
        replacement: str,
    ) -> None:
        orig_snippet = source[start:end]
        if orig_snippet == replacement:
            return
        mutated_source = source[:start] + replacement + source[end:]
        if (relpath, mutated_source) in seen_patched:
            return
        try:
            ast.parse(mutated_source)
        except SyntaxError:
            return
        patch_text = _make_unified_patch(relpath, source, mutated_source)
        if not patch_text.strip():
            return
        seen_patched.add((relpath, mutated_source))
        raw_candidates.append(
            Mutant(
                mutant_id="",
                file=relpath,
                line=lineno,
                operator=operator,
                description=description,
                original_snippet=orig_snippet.strip()[:120],
                mutated_snippet=replacement.strip()[:120],
                patch_text=patch_text,
            )
        )

    for relpath in sorted(added_lines):
        source = patched_sources.get(relpath)
        target_lines = added_lines[relpath]
        if not source or not target_lines:
            continue
        tree = ast.parse(source)
        ignored = _collect_ignored_node_ids(tree)

        for node in ast.walk(tree):
            if id(node) in ignored:
                continue
            lineno = getattr(node, "lineno", None)
            if lineno is None or lineno not in target_lines:
                continue

            # 1. Flip comparisons
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
                op_type = type(node.ops[0])
                if op_type in _COMPARE_FLIP_MAP:
                    span = _node_span(source, node)
                    if span:
                        _, repl_op = _COMPARE_FLIP_MAP[op_type]
                        left_src = ast.get_source_segment(source, node.left) or ast.unparse(node.left)
                        right_src = ast.get_source_segment(source, node.comparators[0]) or ast.unparse(node.comparators[0])
                        _add_candidate(
                            relpath,
                            source,
                            lineno,
                            "flip_comparison",
                            f"Flip comparison operator to '{repl_op}'",
                            span[0],
                            span[1],
                            f"{left_src} {repl_op} {right_src}",
                        )

            # 2. Negate booleans (constants, BoolOp and/or, UnaryOp not, If test)
            elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
                span = _node_span(source, node)
                if span:
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "negate_boolean",
                        f"Flip boolean literal {node.value} -> {not node.value}",
                        span[0],
                        span[1],
                        "False" if node.value else "True",
                    )

            elif isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
                span = _node_span(source, node)
                if span:
                    joiner = " or " if isinstance(node.op, ast.And) else " and "
                    parts = [
                        f"({ast.get_source_segment(source, v) or ast.unparse(v)})"
                        for v in node.values
                    ]
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "negate_boolean",
                        f"Swap boolean operator {'and -> or' if isinstance(node.op, ast.And) else 'or -> and'}",
                        span[0],
                        span[1],
                        joiner.join(parts),
                    )

            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                span = _node_span(source, node)
                if span:
                    inner = ast.get_source_segment(source, node.operand) or ast.unparse(node.operand)
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "negate_boolean",
                        "Remove unary 'not'",
                        span[0],
                        span[1],
                        f"({inner})",
                    )

            elif isinstance(node, ast.If):
                span = _node_span(source, node.test)
                if span and not (isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not)):
                    orig_test = source[span[0] : span[1]]
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "negate_boolean",
                        "Negate if-condition",
                        span[0],
                        span[1],
                        f"not ({orig_test})",
                    )

            # 3. Swap arithmetic operators
            elif isinstance(node, ast.BinOp) and type(node.op) in _BINOP_SWAP_MAP:
                span = _node_span(source, node)
                if span:
                    repl_op = _BINOP_SWAP_MAP[type(node.op)]
                    left_src = ast.get_source_segment(source, node.left) or ast.unparse(node.left)
                    right_src = ast.get_source_segment(source, node.right) or ast.unparse(node.right)
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "swap_arithmetic",
                        f"Swap arithmetic operator to '{repl_op}'",
                        span[0],
                        span[1],
                        f"({left_src} {repl_op} {right_src})",
                    )

            # 4. Change constants (int/float/str, excluding booleans)
            elif (
                isinstance(node, ast.Constant)
                and not isinstance(node.value, bool)
                and isinstance(node.value, (int, float, str))
            ):
                span = _node_span(source, node)
                if span:
                    if isinstance(node.value, int):
                        new_val = repr(1 if node.value == 0 else node.value + 1)
                    elif isinstance(node.value, float):
                        new_val = repr(1.0 if node.value == 0.0 else node.value + 1.0)
                    else:
                        new_val = repr("__docimast_mut__" if node.value == "" else "")
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "change_constant",
                        f"Mutate constant {node.value!r} -> {new_val}",
                        span[0],
                        span[1],
                        new_val,
                    )

            # 5. Return None
            elif (
                isinstance(node, ast.Return)
                and node.value is not None
                and not (isinstance(node.value, ast.Constant) and node.value.value is None)
            ):
                span = _node_span(source, node)
                if span:
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "return_none",
                        "Replace return value with None",
                        span[0],
                        span[1],
                        "return None",
                    )

            # 6. Delete a statement (replace with pass so block stays syntactically valid)
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.Raise, ast.Expr)):
                span = _node_span(source, node)
                if span:
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "delete_statement",
                        f"Delete {type(node).__name__} statement",
                        span[0],
                        span[1],
                        "pass",
                    )

            # 7. Off-by-one on lengths and indexes
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "len"
                and len(node.args) == 1
            ):
                span = _node_span(source, node)
                if span:
                    orig_call = source[span[0] : span[1]]
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "off_by_one",
                        "Off-by-one on len() (+1)",
                        span[0],
                        span[1],
                        f"({orig_call} + 1)",
                    )
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.ctx, ast.Load)
                and not isinstance(node.slice, ast.Slice)
            ):
                sl_span = _node_span(source, node.slice)
                if sl_span:
                    idx_src = source[sl_span[0] : sl_span[1]]
                    _add_candidate(
                        relpath,
                        source,
                        lineno,
                        "off_by_one",
                        "Off-by-one on subscript index (+1)",
                        sl_span[0],
                        sl_span[1],
                        f"({idx_src}) + 1",
                    )

    if not raw_candidates:
        return []

    # Deterministically select up to max_mutants across operators in round-robin order.
    by_op: dict[str, list[Mutant]] = {}
    op_order = [
        "flip_comparison",
        "return_none",
        "negate_boolean",
        "delete_statement",
        "off_by_one",
        "swap_arithmetic",
        "change_constant",
    ]
    for m in raw_candidates:
        by_op.setdefault(m.operator, []).append(m)
    for bucket in by_op.values():
        bucket.sort(key=lambda item: (item.file, item.line, item.description))

    selected: list[Mutant] = []
    idx = 0
    while len(selected) < max_mutants:
        progressed = False
        for op in op_order:
            bucket = by_op.get(op, [])
            if idx < len(bucket):
                selected.append(bucket[idx])
                progressed = True
                if len(selected) >= max_mutants:
                    break
        if not progressed:
            break
        idx += 1

    for num, mutant in enumerate(selected, start=1):
        mutant.mutant_id = f"M{num:03d}"
    return selected


def _default_mutant_runner(
    task_dir: Path,
    work_dir: Path,
    scenarios: list[tuple[str, str]],
    pytest_targets: list[str],
) -> list[DockerProbeResult]:
    """Run all mutants inside one Docker container using the task's Docker image."""
    return run_docker_pytest_scenarios(
        task_dir=task_dir,
        work_dir=work_dir,
        scenarios=scenarios,
        pytest_targets=pytest_targets,
        apply_base_solution_first=True,
        exitfirst=True,
        timeout=240.0,
    )


def load_patched_sources_for_task(
    task_dir: Path,
    patch_text: str,
    relpaths: list[str],
    use_docker_fallback: bool = True,
) -> dict[str, str]:
    """Reconstruct post-patch file contents from base commit sources without modifying vendor/click."""
    resolved_task = Path(task_dir).resolve()
    base_commit = _parse_base_commit_from_task(resolved_task)
    docker_image = ensure_task_docker_image(resolved_task) if use_docker_fallback else None
    base_sources = load_base_sources(
        relpaths=relpaths,
        base_commit=base_commit,
        docker_image=docker_image,
    )
    patched: dict[str, str] = {}
    for rel, base_src in base_sources.items():
        patched[rel] = apply_unified_patch_in_memory(base_src, patch_text, rel)
    return patched


def run_mutation_check(
    task_dir: Path,
    out_dir: Path,
    max_mutants: int = 20,
    score_threshold: float = 0.6,
    runner: MutantRunner = _default_mutant_runner,
    patched_sources: dict[str, str] | None = None,
) -> tuple[CheckResult, MutationReport]:
    """Generate <= ``max_mutants`` AST mutants on added lines, run fail_to_pass tests, and check score."""
    resolved_task = Path(task_dir).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    patch_path = resolved_task / "solution" / "solution.patch"
    patch_text = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.is_file() else ""
    added_lines = parse_added_line_numbers(patch_text)

    if patched_sources is None:
        patched_sources = load_patched_sources_for_task(
            resolved_task,
            patch_text,
            sorted(added_lines.keys()),
            use_docker_fallback=runner is _default_mutant_runner,
        )

    mutants = generate_mutants(patched_sources, added_lines, max_mutants=max_mutants)
    f2p_path = resolved_task / "tests" / "fail_to_pass.json"
    f2p_targets = json.loads(f2p_path.read_text(encoding="utf-8")) if f2p_path.is_file() else []

    if not mutants:
        report = MutationReport(total=0, killed=0, survived=0, mutation_score=0.0, threshold=score_threshold)
        report_file = out_dir / "mutants.json"
        report_file.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
        report.report_path = report_file
        return (
            CheckResult(
                name="mutation_check",
                passed=False,
                reason_code="WEAK_TESTS",
                details="No mutable executable lines found in added patch lines (total=0, score=0.00).",
            ),
            report,
        )

    scenarios = [(m.mutant_id, m.patch_text) for m in mutants]
    probe_results = runner(resolved_task, out_dir, scenarios, list(f2p_targets))
    probe_by_id = {res.name: res for res in probe_results}

    mutant_results: list[MutantResult] = []
    killed = 0
    for m in mutants:
        probe = probe_by_id.get(m.mutant_id)
        rc = probe.return_code if probe is not None else 0
        is_killed = rc != 0
        if is_killed:
            killed += 1
        mutant_results.append(
            MutantResult(
                mutant_id=m.mutant_id,
                file=m.file,
                line=m.line,
                operator=m.operator,
                description=m.description,
                original_snippet=m.original_snippet,
                mutated_snippet=m.mutated_snippet,
                killed=is_killed,
                return_code=rc,
            )
        )

    total = len(mutant_results)
    survived = total - killed
    score = killed / total if total else 0.0
    report = MutationReport(
        total=total,
        killed=killed,
        survived=survived,
        mutation_score=score,
        threshold=score_threshold,
        results=mutant_results,
    )
    report_file = out_dir / "mutants.json"
    report_file.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    report.report_path = report_file

    passed = score >= score_threshold
    return (
        CheckResult(
            name="mutation_check",
            passed=passed,
            reason_code=None if passed else "WEAK_TESTS",
            details=(
                f"mutation_score={score:.2f} ({killed}/{total} killed, {survived} survived; "
                f"threshold={score_threshold:.2f}; saved={report_file.name})"
            ),
        ),
        report,
    )
