import pytest

import click
from click.testing import CliRunner


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_option_help_group_happy_path(runner):
    @click.command()
    @click.option("--foo", help="Foo option", help_group="Custom Group")
    @click.option("--bar", help="Bar option", help_group="Custom Group")
    @click.option("--baz", help="Baz option")
    def cli(foo, bar, baz):
        pass

    result = runner.invoke(cli, ["--help"])
    assert not result.exception
    output = result.output
    # Verify custom group header appears and contains its options
    assert "Custom Group:" in output
    assert "--foo" in output
    assert "--bar" in output
    # Verify default Options header appears and contains ungrouped options
    assert "Options:" in output
    assert "--baz" in output
    assert "--help" in output


def test_subcommand_help_group_happy_path(runner):
    @click.group()
    def cli():
        pass

    @cli.command(help_group="Database Commands")
    def migrate():
        """Migrate database."""
        pass

    @cli.command(help_group="Database Commands")
    def rollback():
        """Rollback database."""
        pass

    @cli.command()
    def status():
        """Check status."""
        pass

    result = runner.invoke(cli, ["--help"])
    assert not result.exception
    output = result.output
    assert "Database Commands:" in output
    assert "migrate" in output
    assert "rollback" in output
    assert "Commands:" in output
    assert "status" in output


def test_default_parameter_values_and_backwards_compatibility(runner):
    opt = click.Option(["--test"], help_group=None)
    assert opt.help_group is None

    cmd = click.Command("test", help_group=None)
    assert cmd.help_group is None

    grp = click.Group("test", help_group=None)
    assert grp.help_group is None

    @click.command()
    @click.option("--normal", help="A normal option.")
    def cli(normal):
        pass

    result = runner.invoke(cli, ["--help"])
    assert not result.exception
    assert "Options:" in result.output
    assert "--normal" in result.output


def test_help_group_type_enforcement(runner):
    with pytest.raises(TypeError):
        click.Option(["--foo"], help_group=123)

    with pytest.raises(TypeError):
        click.Command("foo", help_group=["not", "a", "string"])

    with pytest.raises(TypeError):
        click.Group("foo", help_group={})


def test_edge_cases_whitespace_and_empty_strings(runner):
    # Empty strings and whitespace-only strings must be treated as None
    opt1 = click.Option(["--foo"], help_group="")
    assert opt1.help_group is None

    opt2 = click.Option(["--bar"], help_group="   ")
    assert opt2.help_group is None

    cmd = click.Command("test", help_group="")
    assert cmd.help_group is None

    grp = click.Group("test", help_group="   ")
    assert grp.help_group is None

    @click.command()
    @click.option("--foo", help="Foo", help_group="")
    @click.option("--bar", help="Bar", help_group="   ")
    def cli(foo, bar):
        pass

    result = runner.invoke(cli, ["--help"])
    assert not result.exception
    # Should fall back to standard Options section without blank/malformed headers
    assert "Options:" in result.output
    assert "--foo" in result.output
    assert "--bar" in result.output


def test_interaction_with_decorators_and_nesting(runner):
    @click.group(help_group="Parent Group")
    @click.option("--global-opt", help_group="Global Options")
    def cli(global_opt):
        pass

    @cli.group(help_group="Sub Group")
    def sub():
        pass

    @sub.command(help_group="Action Commands")
    @click.option("--sub-opt", help_group="Sub Options")
    def run(sub_opt):
        pass

    # Test root help output
    result = runner.invoke(cli, ["--help"])
    assert not result.exception
    assert "Global Options:" in result.output
    assert "--global-opt" in result.output
    assert "Sub Group:" in result.output
    assert "sub" in result.output

    # Test nested subcommand help output ensures isolation and no cross-pollination
    result_sub = runner.invoke(cli, ["sub", "run", "--help"])
    assert not result_sub.exception
    assert "Sub Options:" in result_sub.output
    assert "--sub-opt" in result_sub.output
    assert "Global Options:" not in result_sub.output
    assert "Sub Group:" not in result_sub.output
