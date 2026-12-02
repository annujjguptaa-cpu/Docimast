"""AST-based capability area mapper and public API extractor for pallets/click."""

from __future__ import annotations

import ast
import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class PublicSymbol:
    """One public symbol discovered by AST scanning."""

    name: str
    qualified_name: str
    kind: str
    module: str
    file: str
    line: int
    signature: str
    docstring_summary: str = ""


@dataclass
class CapabilityArea:
    """A cohesive capability area derived from Click's AST and test suite."""

    area_id: str
    name: str
    description: str
    modules: list[str] = field(default_factory=list)
    public_api: list[str] = field(default_factory=list)
    related_tests: list[str] = field(default_factory=list)


@dataclass
class CapabilityMapResult:
    """Combined AST analysis artifacts."""

    areas: list[CapabilityArea]
    public_api: list[PublicSymbol]
    capability_map_path: Path | None = None
    public_api_path: Path | None = None

    def public_name_set(self) -> set[str]:
        """Return the set of all bare and qualified public symbol names."""
        names: set[str] = set()
        for sym in self.public_api:
            names.add(sym.name)
            names.add(sym.qualified_name)
        return names


# Area definitions used to classify AST-extracted symbols and modules by domain.
_AREA_SPECS: list[dict[str, Any]] = [
    {
        "area_id": "option_and_argument_parsing",
        "name": "Option and Argument Parsing",
        "description": "CLI tokenization, option/flag/argument matching, nargs, multiple values, and Parameter parsing.",
        "modules": {"click.parser"},
        "symbols": {"Parameter", "Option", "Argument", "ParameterSource", "option", "argument"},
        "keywords": ("parse", "option", "argument", "flag", "nargs", "token"),
        "test_hints": ("test_parser", "test_options", "test_arguments", "test_normalization"),
    },
    {
        "area_id": "parameter_types_and_conversion",
        "name": "Parameter Types and Conversion",
        "description": "ParamType subclasses, Choice, ranges, File/Path/DateTime/Tuple/UUID conversion and validation.",
        "modules": {"click.types"},
        "symbols": {
            "ParamType",
            "Choice",
            "IntRange",
            "FloatRange",
            "DateTime",
            "File",
            "Path",
            "Tuple",
            "FuncParamType",
            "STRING",
            "INT",
            "FLOAT",
            "BOOL",
            "UUID",
            "UNPROCESSED",
            "convert_type",
        },
        "keywords": ("type", "convert", "choice", "range", "paramtype"),
        "test_hints": ("test_types",),
    },
    {
        "area_id": "prompts_and_confirmation",
        "name": "Prompts and Confirmation",
        "description": "Interactive prompting, confirmation dialogs, password input, and prompt_required options.",
        "modules": set(),
        "symbols": {"prompt", "confirm", "password_option", "confirmation_option"},
        "keywords": ("prompt", "confirm", "password"),
        "test_hints": ("test_prompt", "test_confirm"),
    },
    {
        "area_id": "help_text_and_formatting",
        "name": "Help Text and Formatting",
        "description": "HelpFormatter, usage lines, option/command help records, text wrapping, and help options.",
        "modules": {"click.formatting"},
        "symbols": {"HelpFormatter", "wrap_text", "help_option", "version_option", "custom_version_option"},
        "keywords": ("help", "format", "usage", "wrap", "short_help", "metavar"),
        "test_hints": ("test_formatting", "test_make_default_short_help", "test_info_dict"),
    },
    {
        "area_id": "command_groups_and_chaining",
        "name": "Command Groups and Chaining",
        "description": "Command, Group, CommandCollection, subcommand dispatch, chaining, and result callbacks.",
        "modules": {"click.core", "click.decorators"},
        "symbols": {"Command", "Group", "CommandCollection", "command", "group"},
        "keywords": ("group", "command", "chain", "subcommand", "result_callback"),
        "test_hints": ("test_commands", "test_chain", "test_command_decorators", "test_custom_classes"),
    },
    {
        "area_id": "context_and_defaults",
        "name": "Context and Defaults",
        "description": "Context lifecycle, default_map, obj propagation, invoke/forward, and pass decorators.",
        "modules": {"click.globals"},
        "symbols": {"Context", "get_current_context", "pass_context", "pass_obj", "make_pass_decorator"},
        "keywords": ("context", "default_map", "invoke", "forward", "obj"),
        "test_hints": ("test_context", "test_defaults", "test_basic"),
    },
    {
        "area_id": "environment_variables_and_files",
        "name": "Environment Variables and File Utilities",
        "description": "auto_envvar_prefix, envvar resolution, get_app_dir, open_file, LazyFile, and path formatting.",
        "modules": {"click.utils"},
        "symbols": {"get_app_dir", "open_file", "format_filename", "LazyFile", "KeepOpenFile"},
        "keywords": ("envvar", "auto_envvar", "open_file", "app_dir", "filename"),
        "test_hints": ("test_open_file", "test_format_filename", "test_LazyFile", "test_KeepOpenFile", "test_defaults"),
    },
    {
        "area_id": "shell_completion",
        "name": "Shell Completion",
        "description": "ShellComplete backends (Bash, Zsh, Fish), CompletionItem generation, and custom completions.",
        "modules": {"click.shell_completion"},
        "symbols": {
            "CompletionItem",
            "ShellComplete",
            "BashComplete",
            "ZshComplete",
            "FishComplete",
            "add_completion_class",
            "get_completion_class",
        },
        "keywords": ("shell_complete", "completion"),
        "test_hints": ("test_shell_completion",),
    },
    {
        "area_id": "terminal_ui_helpers",
        "name": "Terminal UI Helpers",
        "description": "echo, secho, ANSI styling, progressbar, pager output, editor launch, clear, pause, getchar.",
        "modules": {"click.termui"},
        "symbols": {
            "echo",
            "secho",
            "style",
            "unstyle",
            "clear",
            "edit",
            "launch",
            "pause",
            "progressbar",
            "getchar",
            "echo_via_pager",
            "get_pager_file",
        },
        "keywords": ("style", "pager", "progress", "echo", "getchar", "edit", "launch"),
        "test_hints": ("test_termui", "test_echo", "test_style", "test_echo_via_pager", "test_stream_lifecycle"),
    },
    {
        "area_id": "error_messages_and_exceptions",
        "name": "Error Messages and Exceptions",
        "description": "ClickException hierarchy, UsageError, BadParameter, MissingParameter, NoSuchCommand, Abort, Exit.",
        "modules": {"click.exceptions"},
        "symbols": {
            "ClickException",
            "UsageError",
            "BadParameter",
            "BadOptionUsage",
            "BadArgumentUsage",
            "MissingParameter",
            "NoSuchCommand",
            "NoSuchOption",
            "FileError",
            "Abort",
            "Exit",
        },
        "keywords": ("exception", "error", "usage", "abort", "exit"),
        "test_hints": ("test_exceptions", "test_abort_interrupt"),
    },
    {
        "area_id": "testing_utilities",
        "name": "Testing Utilities",
        "description": "CliRunner, Result, isolated_filesystem, and input/output stream capture for testing CLIs.",
        "modules": {"click.testing"},
        "symbols": {"CliRunner", "Result", "StreamMixer"},
        "keywords": ("runner", "isolated_filesystem", "invoke"),
        "test_hints": ("test_testing",),
    },
]


def _format_arg_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Format a Python function/method signature using ``ast.unparse``."""
    args = node.args
    parts: list[str] = []

    pos_only = args.posonlyargs
    normal = args.args
    all_pos = pos_only + normal
    num_defaults = len(args.defaults)
    first_default_idx = len(all_pos) - num_defaults

    for idx, arg in enumerate(all_pos):
        piece = arg.arg
        if arg.annotation is not None:
            piece += f": {ast.unparse(arg.annotation)}"
        if idx >= first_default_idx:
            default_node = args.defaults[idx - first_default_idx]
            piece += f" = {ast.unparse(default_node)}"
        parts.append(piece)
        if pos_only and idx == len(pos_only) - 1:
            parts.append("/")

    if args.vararg is not None:
        piece = f"*{args.vararg.arg}"
        if args.vararg.annotation is not None:
            piece += f": {ast.unparse(args.vararg.annotation)}"
        parts.append(piece)
    elif args.kwonlyargs:
        parts.append("*")

    for kwarg, default_node in zip(args.kwonlyargs, args.kw_defaults):
        piece = kwarg.arg
        if kwarg.annotation is not None:
            piece += f": {ast.unparse(kwarg.annotation)}"
        if default_node is not None:
            piece += f" = {ast.unparse(default_node)}"
        parts.append(piece)

    if args.kwarg is not None:
        piece = f"**{args.kwarg.arg}"
        if args.kwarg.annotation is not None:
            piece += f": {ast.unparse(args.kwarg.annotation)}"
        parts.append(piece)

    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    return f"{prefix}{node.name}({', '.join(parts)}){ret}"


def _docstring_first_line(node: ast.AST) -> str:
    """Extract the first non-empty line of a docstring if present."""
    doc = ast.get_docstring(node)  # type: ignore[arg-type]
    if not doc:
        return ""
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _module_name_from_path(py_file: Path, src_pkg_dir: Path) -> str:
    """Convert ``src/click/foo.py`` into ``click.foo``."""
    rel = py_file.relative_to(src_pkg_dir)
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(["click", *parts]) if parts else "click"


def _scan_module(py_file: Path, src_pkg_dir: Path, repo_root: Path) -> list[PublicSymbol]:
    """Parse one Click source module with ``ast`` and extract public symbols."""
    source = py_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(py_file))
    mod_name = _module_name_from_path(py_file, src_pkg_dir)
    rel_file = py_file.relative_to(repo_root).as_posix()
    symbols: list[PublicSymbol] = []

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            symbols.append(
                PublicSymbol(
                    name=node.name,
                    qualified_name=f"{mod_name}.{node.name}",
                    kind="function",
                    module=mod_name,
                    file=rel_file,
                    line=node.lineno,
                    signature=_format_arg_signature(node),
                    docstring_summary=_docstring_first_line(node),
                )
            )
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("_"):
                continue
            init_sig = f"class {node.name}"
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    init_sig = f"class {node.name}{_format_arg_signature(item)[len('def __init__'):]}"
                    break
            symbols.append(
                PublicSymbol(
                    name=node.name,
                    qualified_name=f"{mod_name}.{node.name}",
                    kind="class",
                    module=mod_name,
                    file=rel_file,
                    line=node.lineno,
                    signature=init_sig,
                    docstring_summary=_docstring_first_line(node),
                )
            )
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if item.name.startswith("_") and item.name != "__init__":
                        continue
                    symbols.append(
                        PublicSymbol(
                            name=f"{node.name}.{item.name}",
                            qualified_name=f"{mod_name}.{node.name}.{item.name}",
                            kind="method",
                            module=mod_name,
                            file=rel_file,
                            line=item.lineno,
                            signature=_format_arg_signature(item),
                            docstring_summary=_docstring_first_line(item),
                        )
                    )
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_") and target.id.isupper():
                    symbols.append(
                        PublicSymbol(
                            name=target.id,
                            qualified_name=f"{mod_name}.{target.id}",
                            kind="constant",
                            module=mod_name,
                            file=rel_file,
                            line=node.lineno,
                            signature=f"{target.id} = {ast.unparse(node.value)}",
                            docstring_summary="",
                        )
                    )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
            if not name.startswith("_") and name.isupper():
                val_part = f" = {ast.unparse(node.value)}" if node.value is not None else ""
                symbols.append(
                    PublicSymbol(
                        name=name,
                        qualified_name=f"{mod_name}.{name}",
                        kind="constant",
                        module=mod_name,
                        file=rel_file,
                        line=node.lineno,
                        signature=f"{name}: {ast.unparse(node.annotation)}{val_part}",
                        docstring_summary="",
                    )
                )

    return symbols


def _scan_tests(tests_dir: Path, repo_root: Path) -> dict[str, set[str]]:
    """Parse test files with ``ast`` and record referenced symbol names per test path."""
    refs: dict[str, set[str]] = {}
    if not tests_dir.is_dir():
        return refs

    for test_file in sorted(tests_dir.rglob("test_*.py")):
        rel_path = test_file.relative_to(repo_root).as_posix()
        names: set[str] = set()
        try:
            tree = ast.parse(test_file.read_text(encoding="utf-8"), filename=str(test_file))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    names.add(alias.name)
        refs[rel_path] = names
    return refs


def _assign_symbol_to_areas(sym: PublicSymbol) -> list[str]:
    """Determine which capability area(s) a scanned symbol belongs to."""
    base_name = sym.name.split(".", 1)[0]
    method_name = sym.name.split(".", 1)[1] if "." in sym.name else ""
    matched: list[str] = []

    for spec in _AREA_SPECS:
        if base_name in spec["symbols"]:
            matched.append(spec["area_id"])
            continue
        if sym.module in spec["modules"] and spec["area_id"] != "command_groups_and_chaining":
            matched.append(spec["area_id"])
            continue
        lower_name = f"{base_name}.{method_name}".lower()
        if any(kw in lower_name for kw in spec["keywords"]):
            matched.append(spec["area_id"])

    if not matched and sym.module in {"click.core", "click.decorators"}:
        matched.append("command_groups_and_chaining")

    return matched


def build_capability_map(
    click_repo_dir: Path,
    run_dir: Path | None = None,
) -> CapabilityMapResult:
    """Scan ``click_repo_dir`` with ``ast``, derive capability areas, and optionally save JSON artifacts."""
    repo_root = Path(click_repo_dir).resolve()
    src_pkg_dir = repo_root / "src" / "click"
    if not src_pkg_dir.is_dir():
        raise FileNotFoundError(f"Click package directory not found: {src_pkg_dir}")

    all_symbols: list[PublicSymbol] = []
    for py_file in sorted(src_pkg_dir.rglob("*.py")):
        if py_file.name.startswith("_") and py_file.name != "__init__.py":
            continue
        all_symbols.extend(_scan_module(py_file, src_pkg_dir, repo_root))

    test_refs = _scan_tests(repo_root / "tests", repo_root)

    area_buckets: dict[str, dict[str, Any]] = {
        spec["area_id"]: {
            "spec": spec,
            "modules": set(),
            "public_api": [],
        }
        for spec in _AREA_SPECS
    }

    for sym in all_symbols:
        for area_id in _assign_symbol_to_areas(sym):
            bucket = area_buckets[area_id]
            bucket["modules"].add(sym.module)
            if sym.name not in bucket["public_api"]:
                bucket["public_api"].append(sym.name)

    areas: list[CapabilityArea] = []
    for spec in _AREA_SPECS:
        area_id = spec["area_id"]
        bucket = area_buckets[area_id]
        area_symbol_bases = {name.split(".", 1)[0] for name in bucket["public_api"]} | set(spec["symbols"])
        hints = tuple(spec["test_hints"])

        scored_tests: list[tuple[int, str]] = []
        for test_path, names in test_refs.items():
            score = len(names & area_symbol_bases)
            if any(hint in test_path for hint in hints):
                score += 10
            if score > 0:
                scored_tests.append((score, test_path))

        scored_tests.sort(key=lambda item: (-item[0], item[1]))
        related_tests = [path for _, path in scored_tests[:12]]

        if bucket["public_api"]:
            areas.append(
                CapabilityArea(
                    area_id=area_id,
                    name=spec["name"],
                    description=spec["description"],
                    modules=sorted(bucket["modules"]),
                    public_api=sorted(bucket["public_api"]),
                    related_tests=related_tests,
                )
            )

    cap_path: Path | None = None
    api_path: Path | None = None
    if run_dir is not None:
        analysis_dir = Path(run_dir).resolve() / "analysis"
        analysis_dir.mkdir(parents=True, exist_ok=True)
        cap_path = analysis_dir / "capability_map.json"
        api_path = analysis_dir / "public_api.json"

        cap_payload = {
            "repo_dir": str(repo_root),
            "area_count": len(areas),
            "areas": [asdict(a) for a in areas],
        }
        api_payload = {
            "repo_dir": str(repo_root),
            "symbol_count": len(all_symbols),
            "symbols": [asdict(s) for s in all_symbols],
        }
        cap_path.write_text(json.dumps(cap_payload, indent=2) + "\n", encoding="utf-8")
        api_path.write_text(json.dumps(api_payload, indent=2) + "\n", encoding="utf-8")
        logger.info("Saved capability_map (%d areas) and public_api (%d symbols) under %s", len(areas), len(all_symbols), analysis_dir)

    return CapabilityMapResult(
        areas=areas,
        public_api=all_symbols,
        capability_map_path=cap_path,
        public_api_path=api_path,
    )
