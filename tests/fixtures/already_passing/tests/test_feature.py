"""Tests that already pass at base commit without any feature patch."""
import click
from click.testing import CliRunner

def test_existing_group_invocation() -> None:
    @click.group()
    def cli() -> None:
        pass
    @cli.command()
    def ping() -> None:
        click.echo('pong')
    res = CliRunner().invoke(cli, ['ping'])
    assert res.exit_code == 0
    assert res.output == 'pong\n'
