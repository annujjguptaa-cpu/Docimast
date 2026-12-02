import pytest
import click
from click import prompt, option, command, Option, Abort, BadParameter, UsageError
from click.testing import CliRunner


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_prompt_validator_boolean_success(runner):
    @command()
    def cli():
        val = prompt("Enter even number", type=int, validator=lambda x: x % 2 == 0)
        click.echo(f"Got: {val}")

    result = runner.invoke(cli, input="3\n4\n")
    assert result.exit_code == 0
    assert "Got: 4" in result.output


def test_prompt_validator_string_error_message(runner):
    @command()
    def cli():
        prompt("Enter positive", type=int, validator=lambda x: True if x > 0 else "Must be positive")

    result = runner.invoke(cli, input="-5\n10\n")
    assert result.exit_code == 0
    assert "Must be positive" in result.output


def test_prompt_max_attempts_exhaustion(runner):
    @command()
    def cli():
        prompt("Enter number", type=int, max_attempts=2, validator=lambda x: x == 42)

    result = runner.invoke(cli, input="1\n2\n", standalone_mode=False)
    assert isinstance(result.exception, UsageError)


def test_invalid_max_attempts_configuration(runner):
    @command()
    def cli():
        prompt("Test", max_attempts=0)

    result = runner.invoke(cli, input="1\n", standalone_mode=False)
    assert isinstance(result.exception, ValueError)

    @command()
    def cli_negative():
        prompt("Test", max_attempts=-1)

    result_neg = runner.invoke(cli_negative, input="1\n", standalone_mode=False)
    assert isinstance(result_neg.exception, ValueError)


def test_prompt_validator_raises_value_error_or_bad_parameter(runner):
    @command()
    def cli():
        def custom_validator(x):
            if x == 10:
                raise ValueError("Custom ValueError message")
            if x == 20:
                raise BadParameter("Custom BadParameter message")
            return True

        prompt("Enter value", type=int, validator=custom_validator)

    result = runner.invoke(cli, input="10\n20\n30\n")
    assert result.exit_code == 0
    assert "Custom ValueError message" in result.output
    assert "Custom BadParameter message" in result.output


def test_option_prompt_with_validator_and_max_attempts(runner):
    @command()
    @option("--age", prompt="Your age", type=int, max_attempts=2, validator=lambda x: x >= 18)
    def cli(age):
        click.echo(f"Age is {age}")

    result = runner.invoke(cli, input="10\n25\n")
    assert result.exit_code == 0
    assert "Age is 25" in result.output
