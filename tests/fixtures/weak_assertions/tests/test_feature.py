"""Weak test fixture."""

import click


def test_weak_only() -> None:
    grp = click.Group(default_command="greet")
    assert grp is not None
