"""Individual validation checks for Harbor task packages."""

from __future__ import annotations

import ast
import difflib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from docimast.validator.docker_eval import (
    DockerProbeResult,
    _parse_base_commit_from_task,
    apply_unified_patch_in_memory,
    ensure_task_docker_image,
    load_base_sources,
    run_docker_pytest_scenarios,
)
from docimast.validator.harbor_runner import HarborResult, run_harbor

logger = logging.getLogger(__name__)

HarborRunner = Callable[[Path, str, Path, float], HarborResult]
ScenarioRunner = Callable[[Path, Path, list[tuple[str, str]], list[str], bool], list[DockerProbeResult]]

_CANARY_RE = re.compile(r"^(<!--.*canary.*-->|#.*canary.*)$", re.IGNORECASE)
_FENCED_CODE_RE = re.compile(r"(?m)^\s*(?:```|~~~)")
_LEAK_MENTION_RE = re.compile(
    r"\b(?:tests?|pytest|unit\s+tests?|test\s+suite|fail_to_pass|pass_to_pass|"
    r"reference\s+solution|solution\.patch|solve\.sh|harbor)\b",
    re.IGNORECASE,
)
_NETWORK_ERR_MARKERS = (
    "gaierror",
    "temporary failure in name resolution",
    "nameresolutionerror",
    "newconnectionerror",
    "network is unreachable",
    "connectionrefusederror",
    "connectionerror",
    "urlerror",
    "errno -3",
    "errno -2",
    "errno 101",
    "errno 111",
)


@dataclass
class CheckResult:
    """Outcome of a single validator check."""

    name: str
    passed: bool
    reason_code: str | None
    details: str


def _load_test_lists(task_dir: Path) -> tuple[list[str], list[str]]:
    """Load fail_to_pass and pass_to_pass test node lists from ``task_dir/tests``."""
    tests_dir = Path(task_dir) / "tests"
    f2p = json.loads((tests_dir / "fail_to_pass.json").read_text(encoding="utf-8"))
    p2p = json.loads((tests_dir / "pass_to_pass.json").read_text(encoding="utf-8"))
    return list(f2p), list(p2p)


def _signature(result: HarborResult) -> tuple[float | None, tuple[str, ...], tuple[str, ...]]:
    """Canonical comparable signature for repeatability checks."""
    return (
        result.reward,
        tuple(sorted(result.passed_tests)),
        tuple(sorted(result.failed_tests)),
    )


def nop_check(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    result: HarborResult | None = None,
) -> CheckResult:
    """Verify nop gives reward 0.0, every fail_to_pass test fails, and every pass_to_pass passes."""
    res = result if result is not None else runner(task_dir, "nop", out_dir, timeout)
    if res.reward is None:
        return CheckResult(
            name="nop_check",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor nop run crashed or produced no reward (log: {res.raw_output_path})",
        )

    f2p, p2p = _load_test_lists(task_dir)
    passed_set = set(res.passed_tests)
    failed_set = set(res.failed_tests)

    unexpected_f2p_pass = [t for t in f2p if t in passed_set or t not in failed_set]
    unexpected_p2p_fail = [t for t in p2p if t in failed_set or t not in passed_set]

    if res.reward != 0.0 or unexpected_f2p_pass or unexpected_p2p_fail:
        problems: list[str] = []
        if res.reward != 0.0:
            problems.append(f"reward={res.reward} (expected 0.0)")
        if unexpected_f2p_pass:
            problems.append(
                f"fail_to_pass tests did not fail ({len(unexpected_f2p_pass)}): {unexpected_f2p_pass[:3]}"
            )
        if unexpected_p2p_fail:
            problems.append(
                f"pass_to_pass tests did not pass ({len(unexpected_p2p_fail)}): {unexpected_p2p_fail[:3]}"
            )
        return CheckResult(
            name="nop_check",
            passed=False,
            reason_code="NOP_NOT_ZERO",
            details="; ".join(problems),
        )

    return CheckResult(
        name="nop_check",
        passed=True,
        reason_code=None,
        details=f"nop reward=0.0; {len(f2p)} feature tests failed, {len(p2p)} regression tests passed",
    )


def oracle_check(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    result: HarborResult | None = None,
) -> CheckResult:
    """Verify oracle achieves reward 1.0 with zero failed tests."""
    res = result if result is not None else runner(task_dir, "oracle", out_dir, timeout)
    if res.reward is None:
        return CheckResult(
            name="oracle_check",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor oracle run crashed or produced no reward (log: {res.raw_output_path})",
        )

    if res.reward != 1.0 or res.failed_tests:
        return CheckResult(
            name="oracle_check",
            passed=False,
            reason_code="ORACLE_NOT_ONE",
            details=(
                f"oracle reward={res.reward} (expected 1.0), "
                f"failed_tests={res.failed_tests[:5]}"
            ),
        )

    return CheckResult(
        name="oracle_check",
        passed=True,
        reason_code=None,
        details=f"oracle reward=1.0; {len(res.passed_tests)} tests passed",
    )


def regression_integrity(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    nop_result: HarborResult | None = None,
    oracle_result: HarborResult | None = None,
) -> CheckResult:
    """Verify every pass_to_pass test passes under BOTH nop and oracle."""
    nop_res = nop_result if nop_result is not None else runner(task_dir, "nop", out_dir / "nop", timeout)
    if nop_res.reward is None:
        return CheckResult(
            name="regression_integrity",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor nop run crashed (log: {nop_res.raw_output_path})",
        )

    oracle_res = oracle_result if oracle_result is not None else runner(task_dir, "oracle", out_dir / "oracle", timeout)
    if oracle_res.reward is None:
        return CheckResult(
            name="regression_integrity",
            passed=False,
            reason_code="ENV_CRASH",
            details=f"Harbor oracle run crashed (log: {oracle_res.raw_output_path})",
        )

    _, p2p = _load_test_lists(task_dir)

    nop_passed, nop_failed = set(nop_res.passed_tests), set(nop_res.failed_tests)
    ora_passed, ora_failed = set(oracle_res.passed_tests), set(oracle_res.failed_tests)

    nop_bad = [t for t in p2p if t in nop_failed or t not in nop_passed]
    ora_bad = [t for t in p2p if t in ora_failed or t not in ora_passed]

    if nop_bad or ora_bad:
        parts: list[str] = []
        if nop_bad:
            parts.append(f"nop failed/missing ({len(nop_bad)}): {nop_bad[:3]}")
        if ora_bad:
            parts.append(f"oracle failed/missing ({len(ora_bad)}): {ora_bad[:3]}")
        return CheckResult(
            name="regression_integrity",
            passed=False,
            reason_code="REGRESSION",
            details="; ".join(parts),
        )

    return CheckResult(
        name="regression_integrity",
        passed=True,
        reason_code=None,
        details=f"All {len(p2p)} pass_to_pass tests passed under both nop and oracle",
    )


def repeatability(
    task_dir: Path,
    out_dir: Path,
    timeout: float = 600.0,
    runner: HarborRunner = run_harbor,
    repeats: int = 3,
    initial_nop: HarborResult | None = None,
    initial_oracle: HarborResult | None = None,
) -> CheckResult:
    """Run nop and oracle ``repeats`` times each and verify identical rewards and test outcomes."""
    nop_runs: list[HarborResult] = []
    oracle_runs: list[HarborResult] = []

    if initial_nop is not None:
        nop_runs.append(initial_nop)
    for idx in range(len(nop_runs) + 1, repeats + 1):
        nop_runs.append(runner(task_dir, "nop", out_dir / f"nop_{idx}", timeout))

    for idx, res in enumerate(nop_runs, start=1):
        if res.reward is None:
            return CheckResult(
                name="repeatability",
                passed=False,
                reason_code="ENV_CRASH",
                details=f"Harbor nop run #{idx} crashed (log: {res.raw_output_path})",
            )

    if initial_oracle is not None:
        oracle_runs.append(initial_oracle)
    for idx in range(len(oracle_runs) + 1, repeats + 1):
        oracle_runs.append(runner(task_dir, "oracle", out_dir / f"oracle_{idx}", timeout))

    for idx, res in enumerate(oracle_runs, start=1):
        if res.reward is None:
            return CheckResult(
                name="repeatability",
                passed=False,
                reason_code="ENV_CRASH",
                details=f"Harbor oracle run #{idx} crashed (log: {res.raw_output_path})",
            )

    nop_sigs = {_signature(r) for r in nop_runs}
    oracle_sigs = {_signature(r) for r in oracle_runs}

    if len(nop_sigs) > 1 or len(oracle_sigs) > 1:
        parts: list[str] = []
        if len(nop_sigs) > 1:
            rewards = [r.reward for r in nop_runs]
            parts.append(f"nop results differed across {repeats} runs (rewards={rewards})")
        if len(oracle_sigs) > 1:
            rewards = [r.reward for r in oracle_runs]
            parts.append(f"oracle results differed across {repeats} runs (rewards={rewards})")
        return CheckResult(
            name="repeatability",
            passed=False,
            reason_code="NOT_REPEATABLE",
            details="; ".join(parts),
        )

    return CheckResult(
        name="repeatability",
        passed=True,
        reason_code=None,
        details=(
            f"Identical results across {repeats} nop runs (reward={nop_runs[0].reward}) "
            f"and {repeats} oracle runs (reward={oracle_runs[0].reward})"
        ),
    )


def _strip_canary_header(text: str) -> str:
    """Remove leading Harbor canary marker comments from instruction text."""
    lines = text.splitlines()
    idx = 0
    while idx < len(lines) and _CANARY_RE.match(lines[idx].strip()):
        idx += 1
    return "\n".join(lines[idx:]).strip()


def _extract_patch_added_code(task_dir: Path) -> str:
    """Extract added lines from ``solution/solution.patch`` (ignoring diff headers)."""
    patch_path = Path(task_dir) / "solution" / "solution.patch"
    if not patch_path.is_file():
        return ""
    added = [
        line[1:]
        for line in patch_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    return "\n".join(added)


def leakage_check(
    task_dir: Path,
    similarity_threshold: float = 0.5,
) -> CheckResult:
    """Reject instructions containing code fences, test/solution mentions, or high patch similarity."""
    root = Path(task_dir).resolve()
    instr_path = root / "instruction.md"
    if not instr_path.is_file():
        return CheckResult(
            name="leakage_check",
            passed=False,
            reason_code="SOLUTION_LEAK",
            details="Missing instruction.md",
        )

    raw_instr = instr_path.read_text(encoding="utf-8", errors="replace")
    cleaned = _strip_canary_header(raw_instr)

    if _FENCED_CODE_RE.search(cleaned):
        return CheckResult(
            name="leakage_check",
            passed=False,
            reason_code="SOLUTION_LEAK",
            details="instruction.md contains a fenced code block (``` or ~~~).",
        )

    mention = _LEAK_MENTION_RE.search(cleaned)
    if mention:
        return CheckResult(
            name="leakage_check",
            passed=False,
            reason_code="SOLUTION_LEAK",
            details=f"instruction.md mentions forbidden term '{mention.group(0)}'.",
        )

    added_code = _extract_patch_added_code(root)
    instr_tokens = set(re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{1,}", cleaned.lower()))
    patch_tokens = set(re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{1,}", added_code.lower()))

    jaccard = (
        len(instr_tokens & patch_tokens) / len(instr_tokens | patch_tokens)
        if (instr_tokens or patch_tokens)
        else 0.0
    )
    non_trivial_lines = [l.strip() for l in added_code.splitlines() if len(l.strip()) >= 12]
    instr_norm = "\n".join(l.strip() for l in cleaned.splitlines())
    line_containment = (
        sum(1 for l in non_trivial_lines if l in instr_norm) / len(non_trivial_lines)
        if non_trivial_lines
        else 0.0
    )
    similarity = max(jaccard, line_containment)

    if similarity > similarity_threshold:
        return CheckResult(
            name="leakage_check",
            passed=False,
            reason_code="SOLUTION_LEAK",
            details=(
                f"Instruction-to-patch similarity {similarity:.3f} exceeds threshold "
                f"{similarity_threshold:.3f} (jaccard={jaccard:.3f}, line_overlap={line_containment:.3f})."
            ),
        )

    return CheckResult(
        name="leakage_check",
        passed=True,
        reason_code=None,
        details=f"No code fences or leak mentions; similarity={similarity:.3f} <= {similarity_threshold:.3f}",
    )


def size_and_realism_check(
    task_dir: Path,
    *,
    min_files: int = 1,
    max_files: int = 5,
    min_added_lines: int = 15,
    max_added_lines: int = 300,
    min_words: int = 120,
    max_words: int = 800,
) -> CheckResult:
    """Enforce realistic patch file/line counts and instruction word count."""
    root = Path(task_dir).resolve()
    instr_path = root / "instruction.md"
    patch_path = root / "solution" / "solution.patch"

    instr_text = _strip_canary_header(instr_path.read_text(encoding="utf-8", errors="replace")) if instr_path.is_file() else ""
    word_count = len(instr_text.split())

    patch_text = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.is_file() else ""
    touched_files: list[str] = []
    seen_files: set[str] = set()
    added_lines = 0
    for line in patch_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                if target.startswith("b/"):
                    target = target[2:]
                if target not in seen_files:
                    seen_files.add(target)
                    touched_files.append(target)
        elif line.startswith("+") and not line.startswith("+++"):
            added_lines += 1

    issues: list[str] = []
    if not (min_files <= len(touched_files) <= max_files):
        issues.append(f"files touched={len(touched_files)} (expected {min_files}..{max_files})")
    if not (min_added_lines <= added_lines <= max_added_lines):
        issues.append(f"added lines={added_lines} (expected {min_added_lines}..{max_added_lines})")
    if not (min_words <= word_count <= max_words):
        issues.append(f"instruction words={word_count} (expected {min_words}..{max_words})")

    if issues:
        return CheckResult(
            name="size_and_realism",
            passed=False,
            reason_code="OUT_OF_RANGE",
            details="; ".join(issues),
        )

    return CheckResult(
        name="size_and_realism",
        passed=True,
        reason_code=None,
        details=f"files={len(touched_files)}, added_lines={added_lines}, instruction_words={word_count}",
    )


def _scan_test_ast_isolation(test_path: Path) -> list[str]:
    """Scan one test file with AST for forbidden network, time, randomness, env, and home usage."""
    source = test_path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"{test_path.name}: syntax error on line {exc.lineno}: {exc.msg}"]

    violations: list[str] = []
    forbidden_roots = {"socket", "requests", "urllib", "urllib3", "http", "httpx", "aiohttp", "random"}
    sleep_aliases: set[str] = set()
    datetime_aliases: set[str] = set()
    path_aliases: set[str] = set()
    expanduser_aliases: set[str] = set()
    environ_aliases: set[str] = set()

    def _is_os_environ(node: ast.AST) -> bool:
        if isinstance(node, ast.Name) and node.id in environ_aliases:
            return True
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in forbidden_roots:
                    violations.append(f"{test_path.name}:{node.lineno}: forbidden import '{alias.name}'")
                if alias.name == "datetime" and alias.asname:
                    datetime_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".")[0]
            if root in forbidden_roots:
                violations.append(f"{test_path.name}:{node.lineno}: forbidden import from '{mod}'")
            for alias in node.names:
                bound = alias.asname or alias.name
                if root == "time" and alias.name == "sleep":
                    sleep_aliases.add(bound)
                    violations.append(f"{test_path.name}:{node.lineno}: forbidden import 'time.sleep'")
                elif mod == "datetime" and alias.name in {"datetime", "date"}:
                    datetime_aliases.add(bound)
                elif mod == "pathlib" and alias.name == "Path":
                    path_aliases.add(bound)
                elif mod == "os.path" and alias.name == "expanduser":
                    expanduser_aliases.add(bound)
                    violations.append(f"{test_path.name}:{node.lineno}: forbidden import 'os.path.expanduser'")
                elif mod == "os" and alias.name == "environ":
                    environ_aliases.add(bound)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                fname = node.func.id
                if fname in sleep_aliases:
                    violations.append(f"{test_path.name}:{node.lineno}: call to sleep()")
                elif fname in expanduser_aliases:
                    violations.append(f"{test_path.name}:{node.lineno}: call to expanduser()")
                elif fname in {"__import__"} and node.args and isinstance(node.args[0], ast.Constant):
                    val = str(node.args[0].value).split(".")[0]
                    if val in forbidden_roots:
                        violations.append(f"{test_path.name}:{node.lineno}: dynamic import of '{val}'")
            elif isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                val = node.func.value
                # time.sleep, datetime.now/utcnow/today, Path.home, os.path.expanduser, os.putenv/unsetenv
                if isinstance(val, ast.Name):
                    vname = val.id
                    if vname in forbidden_roots:
                        violations.append(f"{test_path.name}:{node.lineno}: forbidden call {vname}.{attr}()")
                    elif vname == "time" and attr == "sleep":
                        violations.append(f"{test_path.name}:{node.lineno}: forbidden call time.sleep()")
                    elif (vname in datetime_aliases or vname == "datetime") and attr in {"now", "utcnow", "today"}:
                        violations.append(f"{test_path.name}:{node.lineno}: forbidden call {vname}.{attr}()")
                    elif (vname in path_aliases or vname == "Path") and attr == "home":
                        violations.append(f"{test_path.name}:{node.lineno}: forbidden call {vname}.home()")
                    elif vname == "os" and attr in {"putenv", "unsetenv"}:
                        violations.append(f"{test_path.name}:{node.lineno}: direct env mutation os.{attr}()")
                    elif vname == "os" and attr == "getenv" and node.args and isinstance(node.args[0], ast.Constant):
                        if str(node.args[0].value).upper() in {"HOME", "USERPROFILE"}:
                            violations.append(f"{test_path.name}:{node.lineno}: real home env lookup os.getenv({node.args[0].value!r})")
                elif isinstance(val, ast.Attribute):
                    # os.path.expanduser, pathlib.Path.home, datetime.datetime.now, os.environ.<mutating>()
                    if val.attr == "path" and isinstance(val.value, ast.Name) and val.value.id == "os" and attr == "expanduser":
                        violations.append(f"{test_path.name}:{node.lineno}: forbidden call os.path.expanduser()")
                    elif val.attr == "Path" and attr == "home":
                        violations.append(f"{test_path.name}:{node.lineno}: forbidden call Path.home()")
                    elif val.attr == "datetime" and attr in {"now", "utcnow", "today"}:
                        violations.append(f"{test_path.name}:{node.lineno}: forbidden call datetime.datetime.{attr}()")
                    elif _is_os_environ(val):
                        if attr in {"update", "pop", "setdefault", "clear", "popitem"}:
                            violations.append(f"{test_path.name}:{node.lineno}: os.environ.{attr}() outside monkeypatch")
                        elif attr == "get" and node.args and isinstance(node.args[0], ast.Constant):
                            if str(node.args[0].value).upper() in {"HOME", "USERPROFILE"}:
                                violations.append(f"{test_path.name}:{node.lineno}: real home env lookup os.environ.get({node.args[0].value!r})")
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Subscript) and _is_os_environ(target.value):
                    violations.append(f"{test_path.name}:{node.lineno}: direct write to os.environ[...] outside monkeypatch")
        elif isinstance(node, ast.Delete):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and _is_os_environ(target.value):
                    violations.append(f"{test_path.name}:{node.lineno}: direct delete of os.environ[...] outside monkeypatch")
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and _is_os_environ(node.value):
            if isinstance(node.slice, ast.Constant) and str(node.slice.value).upper() in {"HOME", "USERPROFILE"}:
                violations.append(f"{test_path.name}:{node.lineno}: real home env lookup os.environ[{node.slice.value!r}]")

    return violations


def _default_scenario_runner(
    task_dir: Path,
    work_dir: Path,
    scenarios: list[tuple[str, str]],
    pytest_targets: list[str],
    apply_base_solution_first: bool,
) -> list[DockerProbeResult]:
    """Execute scenarios in an isolated ``--network none`` Docker container."""
    return run_docker_pytest_scenarios(
        task_dir=task_dir,
        work_dir=work_dir,
        scenarios=scenarios,
        pytest_targets=pytest_targets,
        apply_base_solution_first=apply_base_solution_first,
        exitfirst=True,
        timeout=180.0,
    )


def isolation_check(
    task_dir: Path,
    out_dir: Path,
    docker_runner: ScenarioRunner = _default_scenario_runner,
    run_docker: bool = True,
) -> CheckResult:
    """Scan new tests via AST and run fail_to_pass tests under Docker ``--network none``."""
    root = Path(task_dir).resolve()
    tests_dir = root / "tests"
    test_files = sorted(
        p for p in tests_dir.rglob("*.py")
        if p.name != "run_eval.py" and "__pycache__" not in p.parts
    )
    if not test_files:
        return CheckResult(
            name="isolation_check",
            passed=False,
            reason_code="NOT_ISOLATED",
            details="No test files found under tests/.",
        )

    violations: list[str] = []
    for tf in test_files:
        violations.extend(_scan_test_ast_isolation(tf))

    if violations:
        return CheckResult(
            name="isolation_check",
            passed=False,
            reason_code="NOT_ISOLATED",
            details="; ".join(violations[:5]),
        )

    if run_docker:
        f2p, _ = _load_test_lists(root)
        results = docker_runner(
            root,
            Path(out_dir).resolve(),
            [("network_none", "")],
            f2p,
            True,
        )
        res = results[0]
        if res.return_code != 0:
            lowered = res.stdout.lower()
            if any(marker in lowered for marker in _NETWORK_ERR_MARKERS):
                return CheckResult(
                    name="isolation_check",
                    passed=False,
                    reason_code="NOT_ISOLATED",
                    details=f"Test execution failed under --network none due to network access (rc={res.return_code}).",
                )

    return CheckResult(
        name="isolation_check",
        passed=True,
        reason_code=None,
        details=f"AST clean across {len(test_files)} test file(s); Docker --network none verified",
    )


def _find_changed_functions(patched_source: str, added_or_changed_lines: set[int]) -> list[tuple[str, int, int, str]]:
    """Return ``(qualname, body_start_line, end_line, input_expr)`` for touched runtime functions."""
    tree = ast.parse(patched_source)
    parent_class: dict[int, str] = {}

    def _index_classes(node: ast.AST, cls_name: str | None = None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                _index_classes(child, child.name)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if cls_name:
                    parent_class[id(child)] = cls_name
                _index_classes(child, cls_name)
            else:
                _index_classes(child, cls_name)

    _index_classes(tree)
    candidates: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]] = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.body or node.end_lineno is None:
            continue
        # Skip @overload type declarations and empty '...' / 'pass' stubs.
        is_overload = any(
            ast.unparse(dec) == "overload" or ast.unparse(dec).endswith(".overload")
            for dec in node.decorator_list
        )
        if is_overload:
            continue
        if (
            len(node.body) == 1
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and node.body[0].value.value is Ellipsis
        ):
            continue

        span = set(range(node.lineno, node.end_lineno + 1))
        if span & added_or_changed_lines:
            cls = parent_class.get(id(node))
            qname = f"{cls}.{node.name}" if cls else node.name
            candidates.append((node, qname))

    # Drop outer functions whose span strictly wraps another matched nested function.
    filtered: list[tuple[str, int, int, str]] = []
    for fn, qname in candidates:
        fn_span = (fn.lineno, fn.end_lineno or fn.lineno)
        has_inner = any(
            other is not fn
            and other.lineno >= fn_span[0]
            and (other.end_lineno or other.lineno) <= fn_span[1]
            for other, _ in candidates
        )
        if has_inner:
            continue

        pos_args = [a.arg for a in list(fn.args.posonlyargs) + list(fn.args.args)]
        if pos_args and pos_args[0] in {"self", "cls"}:
            non_self = pos_args[1:]
            ret_expr = non_self[0] if non_self else pos_args[0]
        elif pos_args:
            ret_expr = pos_args[0]
        elif fn.args.kwonlyargs:
            ret_expr = fn.args.kwonlyargs[0].arg
        else:
            ret_expr = "None"
        filtered.append((qname, fn.body[0].lineno, fn.end_lineno or fn.body[0].lineno, ret_expr))

    return sorted(filtered, key=lambda item: (item[1], item[0]))


def _parse_changed_new_lines_by_file(patch_text: str) -> dict[str, set[int]]:
    """Return 1-indexed patched-file line numbers touched by ``+`` or nearby ``-`` hunks."""
    touched: dict[str, set[int]] = {}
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
                    touched.setdefault(current_file, set())
            continue
        if current_file is None or not current_file.endswith(".py"):
            continue
        if line.startswith("@@ "):
            parts = line.split("@@")[1].strip().split()
            if len(parts) >= 2 and parts[1].startswith("+"):
                new_lineno = int(parts[1][1:].split(",")[0])
            continue
        if line.startswith("+") and not line.startswith("+++"):
            touched[current_file].add(new_lineno)
            new_lineno += 1
        elif line.startswith("-") and not line.startswith("---"):
            touched[current_file].add(max(1, new_lineno))
        elif line.startswith("\\"):
            continue
        else:
            new_lineno += 1
    return {k: v for k, v in touched.items() if v}


def _replace_function_body_lines(patched_source: str, body_start: int, end_line: int, stmt: str) -> str:
    """Replace function body lines ``[body_start..end_line]`` (1-indexed) with ``stmt``."""
    lines = patched_source.splitlines(keepends=True)
    first_line = lines[body_start - 1]
    indent = first_line[: len(first_line) - len(first_line.lstrip(" \t"))]
    replacement = f"{indent}{stmt}\n"
    updated = lines[: body_start - 1] + [replacement] + lines[end_line:]
    return "".join(updated)


def _unified_diff(relpath: str, old_text: str, new_text: str) -> str:
    return "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{relpath}",
            tofile=f"b/{relpath}",
        )
    )


def wrong_solution_check(
    task_dir: Path,
    out_dir: Path,
    docker_runner: ScenarioRunner = _default_scenario_runner,
    patched_sources: dict[str, str] | None = None,
    base_sources: dict[str, str] | None = None,
) -> CheckResult:
    """Verify new tests fail on empty patch AND stubbed versions of every changed function."""
    root = Path(task_dir).resolve()
    f2p, _ = _load_test_lists(root)
    patch_path = root / "solution" / "solution.patch"
    patch_text = patch_path.read_text(encoding="utf-8", errors="replace") if patch_path.is_file() else ""
    touched_by_file = _parse_changed_new_lines_by_file(patch_text)
    relpaths = sorted(touched_by_file.keys())

    if base_sources is None:
        base_commit = _parse_base_commit_from_task(root)
        docker_image = ensure_task_docker_image(root) if docker_runner is _default_scenario_runner else None
        base_sources = load_base_sources(relpaths, base_commit=base_commit, docker_image=docker_image)

    if patched_sources is None:
        patched_sources = {
            rel: apply_unified_patch_in_memory(base_sources[rel], patch_text, rel)
            for rel in relpaths
            if rel in base_sources
        }

    scenarios: list[tuple[str, str]] = [("empty_patch", "")]
    stub_labels: list[str] = []

    for rel in relpaths:
        p_src = patched_sources.get(rel)
        b_src = base_sources.get(rel)
        if not p_src or b_src is None:
            continue
        other_diffs = "".join(
            _unified_diff(other_rel, base_sources[other_rel], patched_sources[other_rel])
            for other_rel in relpaths
            if other_rel != rel and other_rel in base_sources and other_rel in patched_sources
        )
        for qname, body_start, end_line, ret_expr in _find_changed_functions(p_src, touched_by_file[rel]):
            stub_modes = [
                ("return_none", "return None"),
                ("return_input", f"return {ret_expr}"),
                ("raise_not_implemented", 'raise NotImplementedError("stubbed")'),
            ]
            for mode_name, stmt in stub_modes:
                stubbed_src = _replace_function_body_lines(p_src, body_start, end_line, stmt)
                combined_patch = other_diffs + _unified_diff(rel, b_src, stubbed_src)
                label = f"{rel}:{qname}:{mode_name}"
                scenarios.append((label, combined_patch))
                stub_labels.append(label)

    results = docker_runner(root, Path(out_dir).resolve(), scenarios, f2p, False)
    accepted_wrong = [r.name for r in results if r.return_code == 0]
    if accepted_wrong:
        return CheckResult(
            name="wrong_solution_check",
            passed=False,
            reason_code="TESTS_ACCEPT_WRONG_SOLUTION",
            details=f"New tests passed against {len(accepted_wrong)} wrong solution(s): {accepted_wrong[:5]}",
        )

    return CheckResult(
        name="wrong_solution_check",
        passed=True,
        reason_code=None,
        details=f"All {len(results)} wrong solutions failed >= 1 test (1 empty_patch + {len(stub_labels)} function stubs)",
    )
