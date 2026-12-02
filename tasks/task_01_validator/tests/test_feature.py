import click
from click.testing import CliRunner
import pytest


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_validator_happy_path(runner):
    @click.command()
    def cli():
        val = click.prompt(
            "Enter even number",
            type=int,
            validator=lambda x: x % 2 == 0,
            invalid_prompt_message="Must be even!",
        )
        click.echo(f"Got: {val}")

    result = runner.invoke(cli, input="3\n4\n")
    assert not result.exception
    assert "Must be even!" in result.output
    assert "Got: 4" in result.output


def test_validator_raises_exception(runner):
    class ValidationError(Exception):
        pass

    @click.command()
    def cli():
        def validate(val):
            if val < 10:
                raise ValidationError("Too small!")
            return True

        val = click.prompt("Enter value", type=int, validator=validate)
        click.echo(f"Got: {val}")

    result = runner.invoke(cli, input="5\n15\n")
    assert not result.exception
    assert "Too small!" in result.output
    assert "Got: 15" in result.output


def test_validator_default_value_failure(runner):
    @click.command()
    def cli():
        val = click.prompt(
            "Enter positive",
            type=int,
            default=-5,
            validator=lambda x: x > 0,
            invalid_prompt_message="Must be positive",
        )
        click.echo(f"Got: {val}")

    # Default is -5, which fails validation, so it loops and asks again, taking 10 next.
    result = runner.invoke(cli, input="\n10\n")
    assert not result.exception
    assert "Must be positive" in result.output
    assert "Got: 10" in result.output


def test_validator_type_conversion_precedence(runner):
    @click.command()
    def cli():
        # type=int should fail on "abc" before validator is ever called
        click.prompt(
            "Number",
            type=int,
            validator=lambda x: x > 0,
            invalid_prompt_message="Validator failed",
        )

    result = runner.invoke(cli, input="abc\n10\n")
    assert not result.exception
    assert "Error: 'abc' is not a valid integer" in result.output
    assert "Validator failed" not in result.output


def test_validator_with_hide_input(runner):
    @click.command()
    def cli():
        val = click.prompt(
            "Secret",
            hide_input=True,
            validator=lambda x: len(x) >= 5,
            invalid_prompt_message="Too short",
        )
        click.echo(f"Length: {len(val)}")

    result = runner.invoke(cli, input="abc\nsecretpass\n")
    assert not result.exception
    assert "Too short" in result.output
    assert "Length: 10" in result.output


def test_validator_stream_handling_err(runner):
    @click.command()
    def cli():
        click.prompt(
            "Age",
            type=int,
            validator=lambda x: x >= 18,
            invalid_prompt_message="Adults only",
            err=True,
        )

    result = runner.invoke(cli, input="10\n21\n")
    assert not result.exception
    # When err=True, error message is written to stderr, which CliRunner captures in output.
    assert "Adults only" in result.output
