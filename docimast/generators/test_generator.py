"""Generate deterministic pytest feature tests from instruction text ONLY (never from solutions)."""

from __future__ import annotations

import ast
import builtins
import logging
import re
from pathlib import Path
from typing import Sequence

from docimast.providers.base import LLMProvider

logger = logging.getLogger(__name__)

_CODE_BLOCK_RE = re.compile(r"```(?:python|py)?\s*\r?\n(.*?)\r?\n```", re.DOTALL | re.IGNORECASE)
_FORBIDDEN_IMPORTS = frozenset({"requests", "urllib", "urllib3", "httpx", "aiohttp", "socket", "random"})
_FORBIDDEN_ATTR_CALLS = (
    ("time", "sleep"),
    ("time", "time"),
    ("datetime", "now"),
    ("datetime", "utcnow"),
    ("Path", "home"),
    ("os.path", "expanduser"),
)


def _strip_code_fences(text: str) -> str:
    """Remove markdown python code fences if present."""
    stripped = text.strip()
    match = _CODE_BLOCK_RE.search(stripped)
    if match:
        return match.group(1).strip() + "\n"
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip() + "\n"
    return stripped + "\n"


def _collect_target_names(node: ast.AST, bound: set[str]) -> None:
    """Collect variable names bound by assignment, loop, or with-target AST nodes."""
    if isinstance(node, ast.Name):
        bound.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            _collect_target_names(elt, bound)
    elif isinstance(node, ast.Starred):
        _collect_target_names(node.value, bound)


def _collect_local_bindings(stmts: Sequence[ast.stmt], bound: set[str]) -> None:
    """Collect bindings in the current block without crossing into inner function/class scopes."""
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(stmt.name)
            continue
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for alias in stmt.names:
                bound.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                _collect_target_names(target, bound)
        elif isinstance(stmt, ast.AnnAssign):
            _collect_target_names(stmt.target, bound)
        elif isinstance(stmt, ast.AugAssign):
            _collect_target_names(stmt.target, bound)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            _collect_target_names(stmt.target, bound)
            _collect_local_bindings(stmt.body, bound)
            _collect_local_bindings(stmt.orelse, bound)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                if item.optional_vars is not None:
                    _collect_target_names(item.optional_vars, bound)
            _collect_local_bindings(stmt.body, bound)
        elif isinstance(stmt, ast.If):
            _collect_local_bindings(stmt.body, bound)
            _collect_local_bindings(stmt.orelse, bound)
        elif isinstance(stmt, ast.While):
            _collect_local_bindings(stmt.body, bound)
            _collect_local_bindings(stmt.orelse, bound)
        elif isinstance(stmt, ast.Try):
            _collect_local_bindings(stmt.body, bound)
            for handler in stmt.handlers:
                if handler.name:
                    bound.add(handler.name)
                _collect_local_bindings(handler.body, bound)
            _collect_local_bindings(stmt.orelse, bound)
            _collect_local_bindings(stmt.finalbody, bound)


def _find_undefined_names_in_scope(stmts: Sequence[ast.stmt], outer_bound: set[str]) -> set[str]:
    """Return free Name loads within ``stmts`` not bound in ``stmts`` or ``outer_bound``."""
    local_bound: set[str] = set(outer_bound)
    _collect_local_bindings(stmts, local_bound)

    undefined: set[str] = set()

    def _visit(node: ast.AST, scope: set[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_scope = set(scope)
            for arg in (
                list(node.args.posonlyargs)
                + list(node.args.args)
                + list(node.args.kwonlyargs)
            ):
                fn_scope.add(arg.arg)
            if node.args.vararg:
                fn_scope.add(node.args.vararg.arg)
            if node.args.kwarg:
                fn_scope.add(node.args.kwarg.arg)
            for dec in node.decorator_list:
                _visit(dec, scope)
            for default in list(node.args.defaults) + [d for d in node.args.kw_defaults if d]:
                _visit(default, scope)
            undefined.update(_find_undefined_names_in_scope(node.body, fn_scope))
            return
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                _visit(base, scope)
            for kw in node.keywords:
                _visit(kw.value, scope)
            for dec in node.decorator_list:
                _visit(dec, scope)
            undefined.update(_find_undefined_names_in_scope(node.body, scope))
            return
        if isinstance(node, ast.Lambda):
            lam_scope = set(scope)
            for arg in (
                list(node.args.posonlyargs)
                + list(node.args.args)
                + list(node.args.kwonlyargs)
            ):
                lam_scope.add(arg.arg)
            if node.args.vararg:
                lam_scope.add(node.args.vararg.arg)
            if node.args.kwarg:
                lam_scope.add(node.args.kwarg.arg)
            _visit(node.body, lam_scope)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            comp_scope = set(scope)
            for gen in node.generators:
                _visit(gen.iter, comp_scope)
                _collect_target_names(gen.target, comp_scope)
                for if_expr in gen.ifs:
                    _visit(if_expr, comp_scope)
            if isinstance(node, ast.DictComp):
                _visit(node.key, comp_scope)
                _visit(node.value, comp_scope)
            else:
                _visit(node.elt, comp_scope)
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in scope:
                undefined.add(node.id)
            return
        for child in ast.iter_child_nodes(node):
            _visit(child, scope)

    for stmt in stmts:
        _visit(stmt, local_bound)
    return undefined


def _validate_test_source(source: str) -> str | None:
    """Validate syntax, >= 3 test functions, and deterministic constraints via AST."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return f"syntax error at line {exc.lineno}: {exc.msg}"

    builtin_names = set(dir(builtins)) | {"__name__", "__file__", "__doc__"}
    undefined = _find_undefined_names_in_scope(tree.body, builtin_names)
    if undefined:
        return f"undefined name(s): {sorted(undefined)} - add all missing imports"

    defined_fixtures: set[str] = set()
    test_count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for dec in node.decorator_list:
                dec_src = ast.unparse(dec)
                if "fixture" in dec_src:
                    defined_fixtures.add(node.name)
            if node.name.startswith("test_"):
                test_count += 1
                arg_names = [a.arg for a in node.args.args]
                if "runner" in arg_names and "runner" not in defined_fixtures:
                    return "test function uses 'runner' parameter without defining a @pytest.fixture def runner() in the file"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root_pkg = alias.name.split(".")[0]
                if root_pkg in _FORBIDDEN_IMPORTS:
                    return f"forbidden non-deterministic/network import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod in _FORBIDDEN_IMPORTS:
                return f"forbidden non-deterministic/network import from: {node.module}"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if isinstance(node.func.value, ast.Name):
                pair = (node.func.value.id, attr)
                if pair in _FORBIDDEN_ATTR_CALLS:
                    return f"forbidden non-deterministic call: {pair[0]}.{pair[1]}"

    if test_count < 3:
        return f"expected at least 3 test_* functions, found {test_count}"
    return None


def load_style_sample(click_repo_dir: Path, related_tests: Sequence[str], max_lines: int = 75) -> str:
    """Read one existing Click test file excerpt to demonstrate Click pytest style."""
    repo = Path(click_repo_dir).resolve()
    candidates = [repo / rel for rel in related_tests]
    fallback = repo / "tests" / "test_commands.py"
    if fallback not in candidates:
        candidates.append(fallback)

    for path in candidates:
        if path.is_file():
            lines = path.read_text(encoding="utf-8").splitlines()[:max_lines]
            rel = path.relative_to(repo).as_posix()
            return f"# Style sample from {rel}\n" + "\n".join(lines)
    return ""


def generate_tests(
    provider: LLMProvider,
    instruction_text: str,
    new_public_names: Sequence[str],
    import_paths: Sequence[str],
    style_sample_test: str,
    *,
    temperature: float = 0.2,
    max_attempts: int = 3,
) -> str:
    """Generate one deterministic pytest module strictly from instruction text and public API info."""
    system_prompt = (
        "You are a senior Python QA engineer writing deterministic pytest tests for pallets/click. "
        "Write tests strictly from the specification. Use click.testing.CliRunner where appropriate. "
        "NEVER use network calls, real credentials, random, time.sleep, real wall-clock timestamps, "
        "or the real user home directory. Return ONLY valid Python pytest code."
    )

    base_user_prompt = (
        "Write one self-contained pytest file (test_feature.py) verifying the feature specified below.\n\n"
        f"=== SPECIFICATION ===\n{instruction_text}\n\n"
        f"New public names specified: {list(new_public_names)}\n"
        f"Import paths: {list(import_paths)}\n\n"
        f"=== STYLE SAMPLE FROM CLICK TEST SUITE ===\n{style_sample_test}\n\n"
        "REQUIREMENTS:\n"
        "1. Define `@pytest.fixture\ndef runner() -> CliRunner:\n    return CliRunner()` inside the file (or "
        "instantiate `CliRunner()` directly inside each test). Never accept `runner` as a test parameter without "
        "defining that fixture in this file.\n"
        "2. Include at least 6 focused test_* functions covering:\n"
        "   - happy path behavior\n"
        "   - default parameter values and backwards compatibility\n"
        "   - edge cases\n"
        "   - error handling and exact exception/exit-code behavior\n"
        "   - at least one interaction with another existing Click feature\n"
        "3. Every test must fail against Click 8.5.1 (before the feature is implemented) and pass once implemented.\n"
        "4. Only assert behaviors and exceptions explicitly required by the specification (never invent unmentioned "
        "TypeError/ValueError checks, exact whitespace alignment in --help output, or exact phrasing of help headings "
        "or generic error messages unless exact wording is specified). Remember @click.option('--flag') without "
        "is_flag=True expects a value.\n"
        "5. IMPORTANT Click CliRunner rule: runner.invoke(cli, ...) catches ClickException/UsageError/Abort into "
        "SystemExit and puts the message in result.output; NEVER assert isinstance(result.exception, UsageError/Abort) "
        "unless you pass standalone_mode=False (or use result.exit_code != 0 and assert the message/text). "
        "Also do not assert result_type directly with isinstance(..., Exception); inspect result.exception.\n"
        "6. Click API rules: NEVER instantiate `click.Parameter(...)` directly (Parameter is abstract; use `click.Option` "
        "or `click.Argument`). Also NEVER import parameter/attribute names like `from click.testing import <param>` unless "
        "the specification explicitly defines a module-level function or class by that name.\n"
        "7. 100% deterministic: NO network, NO random, NO sleep, NO real clock assertions, NO Path.home().\n"
        "Return ONLY Python source code."
    )

    current_user = base_user_prompt
    last_issue = "unknown test generation error"

    for attempt in range(1, max_attempts + 1):
        raw = provider.chat(
            system=system_prompt,
            user=current_user,
            temperature=temperature,
            json_schema=None,
        )
        code = _strip_code_fences(raw)
        issue = _validate_test_source(code)
        if issue is None:
            return code.replace("\r\n", "\n")

        last_issue = issue
        logger.warning("Generated tests rejected on attempt %d/%d: %s", attempt, max_attempts, issue)
        current_user = (
            f"{base_user_prompt}\n\n"
            f"[Retry] Previous test file failed validation: {issue}. "
            "Fix it and return ONLY valid deterministic Python pytest code."
        )

    raise ValueError(f"Failed to generate valid pytest tests after {max_attempts} attempts: {last_issue}")
