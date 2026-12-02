# Add `default_command` support to `click.Group`

Implement native `default_command` support on `click.Group` (also usable via `@click.group(default_command=...)`).

## Requirements

1. **Constructor parameter & attribute**:
   - Add an optional `default_command: str | None = None` parameter to `click.Group.__init__` and store it on `self.default_command`.
   - If both a non-`None` `default_command` and `invoke_without_command=True` are passed, raise `ValueError`.

2. **`no_args_is_help` and `subcommand_metavar` defaults**:
   - When `no_args_is_help` is omitted (`None`), it must default to `False` if `default_command` is set (just as it does when `invoke_without_command=True`). If `no_args_is_help=True` is explicitly passed alongside `default_command`, showing help when zero CLI arguments are given takes precedence.
   - When `subcommand_metavar` is omitted (`None`) and `default_command` is set, the subcommand token in usage output must be marked optional (`[COMMAND] [ARGS]...` for normal groups, or `[COMMAND1] [ARGS]... [COMMAND2 [ARGS]...]...` when `chain=True`).

3. **Invocation behavior**:
   - When a `Group` with `default_command` set is invoked without a subcommand on the command line (including when only group-level options are provided, e.g., `cli --verbose`), resolve `self.default_command` using `self.get_command(ctx, ...)`. If `get_command` returns `None` and `ctx.token_normalize_func` is set, normalize the name with `ctx.token_normalize_func` and retry `self.get_command`.
   - If the default command cannot be resolved, raise `click.exceptions.NoSuchCommand` with `possibilities=self.commands` and `ctx=ctx`.
   - Otherwise, enter `ctx`, set `ctx.invoked_subcommand` to `"*"` if `self.chain` is `True` or to the resolved default command name otherwise, invoke the group callback (`super().invoke(ctx)`), create a child context for the default command with an empty argument list (`[]`), invoke the default command, and pass its return value through the group's `result_callback` if set (as `[rv]` when `self.chain` is `True`, or `rv` when `self.chain` is `False`).

4. **Preserved existing behavior**:
   - Passing `--help` to the group still prints the group's help.
   - Passing an explicit registered subcommand invokes that subcommand (with its own arguments) rather than `default_command`.
   - Passing an unrecognized subcommand name still fails with `NoSuchCommand`.

```python
self.default_command = default_command
```
