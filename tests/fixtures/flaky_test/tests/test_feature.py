"""Feature tests for Group(default_command=...)."""

from __future__ import annotations

import pytest

import click
from click.exceptions import NoSuchCommand
from click.testing import CliRunner


@pytest.fixture
def cli_runner() -> CliRunner:
    """Return a fresh CliRunner instance."""
    return CliRunner()


def test_default_command_attribute_and_basic_invocation(cli_runner: CliRunner) -> None:
    """Group stores default_command and invokes it when no subcommand is given."""

    @click.command()
    @click.option("--name", default="world")
    def greet(name: str) -> None:
        click.echo(f"hello {name}")

    @click.command()
    def bye() -> None:
        click.echo("goodbye")

    cli = click.Group(commands=[greet, bye], default_command="greet")
    assert cli.default_command == "greet"

    result = cli_runner.invoke(cli, [])
    assert result.exit_code == 0
    assert result.output == "hello world\n"


def test_default_command_via_decorator_and_group_options(cli_runner: CliRunner) -> None:
    """@click.group(default_command=...) runs group options then default subcommand."""
    seen: list[tuple[bool, str | None]] = []

    @click.group(default_command="status")
    @click.option("--verbose", is_flag=True)
    @click.pass_context
    def cli(ctx: click.Context, verbose: bool) -> None:
        seen.append((verbose, ctx.invoked_subcommand))

    @cli.command()
    def status() -> None:
        click.echo("status ok")

    result = cli_runner.invoke(cli, ["--verbose"])
    assert result.exit_code == 0
    assert result.output == "status ok\n"
    assert seen == [(True, "status")]


def test_default_command_explicit_subcommand_overrides_default(cli_runner: CliRunner) -> None:
    """Specifying an explicit subcommand runs it instead of default_command."""

    @click.group(default_command="status")
    def cli() -> None:
        pass

    @cli.command()
    def status() -> None:
        click.echo("default status")

    @cli.command()
    @click.argument("target")
    def deploy(target: str) -> None:
        click.echo(f"deploying {target}")

    result = cli_runner.invoke(cli, ["deploy", "prod"])
    assert result.exit_code == 0
    assert result.output == "deploying prod\n"


def test_default_command_unknown_subcommand_still_fails(cli_runner: CliRunner) -> None:
    """Unknown subcommand arguments still produce NoSuchCommand rather than running default."""

    @click.group(default_command="status")
    def cli() -> None:
        pass

    @cli.command()
    def status() -> None:
        click.echo("status")

    result = cli_runner.invoke(cli, ["unknown"])
    assert result.exit_code == 2
    assert "No such command 'unknown'" in result.output


def test_default_command_conflicts_with_invoke_without_command() -> None:
    """Passing both default_command and invoke_without_command=True raises ValueError."""
    with pytest.raises(ValueError, match="default_command"):
        click.Group(invoke_without_command=True, default_command="status")


def test_default_command_no_args_is_help_defaults_and_override(cli_runner: CliRunner) -> None:
    """no_args_is_help defaults to False with default_command, but explicit True wins."""

    @click.group(default_command="run")
    def cli_default() -> None:
        """Default CLI."""

    @cli_default.command()
    def run() -> None:
        click.echo("running")

    assert cli_default.no_args_is_help is False
    res = cli_runner.invoke(cli_default, [])
    assert res.exit_code == 0
    assert res.output == "running\n"

    @click.group(default_command="run", no_args_is_help=True)
    def cli_help() -> None:
        """Help CLI."""

    @cli_help.command()
    def run_help() -> None:
        click.echo("should not run")

    cli_help.add_command(run_help, name="run")
    res_help = cli_runner.invoke(cli_help, [])
    assert res_help.exit_code == 2
    assert "Help CLI." in res_help.output
    assert "should not run" not in res_help.output


@pytest.mark.parametrize(
    ("chain", "expected_metavar"),
    [
        (False, "[COMMAND] [ARGS]..."),
        (True, "[COMMAND1] [ARGS]... [COMMAND2 [ARGS]...]..."),
    ],
)
def test_default_command_subcommand_metavar_optional(
    chain: bool, expected_metavar: str
) -> None:
    """subcommand_metavar brackets the command token when default_command is set."""
    grp = click.Group(default_command="status", chain=chain)
    assert grp.subcommand_metavar == expected_metavar


def test_default_command_help_flag_shows_group_help(cli_runner: CliRunner) -> None:
    """--help on the group still displays group help instead of running default_command."""

    @click.group(default_command="status")
    def cli() -> None:
        """Root group help."""

    @cli.command()
    def status() -> None:
        click.echo("ran status")

    result = cli_runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "Root group help." in result.output
    assert "ran status" not in result.output


def test_default_command_missing_target_raises_no_such_command(cli_runner: CliRunner) -> None:
    """Missing default_command raises NoSuchCommand and exits with code 2 via main()."""

    @click.group(default_command="nonexistent")
    def cli() -> None:
        pass

    @cli.command()
    def status() -> None:
        pass

    with cli.make_context("cli", []) as ctx:
        with pytest.raises(NoSuchCommand):
            cli.invoke(ctx)

    result = cli_runner.invoke(cli, [])
    assert result.exit_code == 2
    assert "No such command 'nonexistent'" in result.output


@pytest.mark.parametrize(("chain", "expected"), [(False, "42"), (True, "[42]")])
def test_default_command_result_callback_and_chain(
    cli_runner: CliRunner, chain: bool, expected: str
) -> None:
    """result_callback receives default command's return value (or [rv] if chain=True)."""

    @click.group(default_command="compute", chain=chain)
    def cli() -> None:
        pass

    @cli.command()
    def compute() -> int:
        return 42

    @cli.result_callback()
    def process(value: object) -> None:
        click.echo(repr(value), nl=False)

    result = cli_runner.invoke(cli, [])
    assert result.exit_code == 0
    assert result.output == expected


def test_default_command_token_normalize_func(cli_runner: CliRunner) -> None:
    """default_command falls back to ctx.token_normalize_func when exact lookup misses."""

    @click.group(
        default_command="STATUS",
        context_settings={"token_normalize_func": str.lower},
    )
    def cli() -> None:
        pass

    @cli.command()
    def status() -> None:
        click.echo("normalized ok")

    result = cli_runner.invoke(cli, [])
    assert result.exit_code == 0
    assert result.output == "normalized ok\n"

import random

@pytest.mark.parametrize('idx', range(5))
def test_flaky_default_command(cli_runner: CliRunner, idx: int) -> None:
    @click.group(default_command='status')
    def cli() -> None:
        pass
    @cli.command()
    def status() -> None:
        click.echo('ok')
    res = cli_runner.invoke(cli, [])
    assert res.exit_code == 0
    assert random.Random().random() < 0.5
