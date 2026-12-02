# Feature Specification: Configurable Command and Option Help Section Grouping

## Overview
This feature introduces the `help_group` attribute and associated decorator parameters for `Option`, `Command`, and `Group` objects in Click. Developers can organize options and subcommands into custom-labeled sections during help text formatting, enhancing the readability and organization of complex command-line interfaces.

## 1. Public API Names, Signatures, and Defaults
- `help_group: str | None = None` parameter added to the `Option` class constructor.
- `help_group: str | None = None` parameter added to the `option` decorator.
- `help_group: str | None = None` parameter added to the `Command` class constructor.
- `help_group: str | None = None` parameter added to the `command` decorator.
- `help_group: str | None = None` parameter added to the `Group` class constructor.
- `help_group: str | None = None` parameter added to the `group` decorator.
- Attributes `self.help_group` initialized on `Option`, `Command`, and `Group` instances, storing the provided string or `None`.

## 2. Runtime Behavior
- **Options Grouping**: When generating help text via `Command.format_options`, options that share an identical non-empty `help_group` string are gathered and rendered under a custom section header bearing that string.
- **Subcommands Grouping**: When generating help text via `Group.format_commands`, subcommands that share an identical non-empty `help_group` string are gathered and rendered under a custom section header bearing that string.
- **Default Groupings**: Parameters without a `help_group` (or with a `None` value) continue to be rendered under the default `'Options'` section header. Subcommands without a `help_group` continue to be rendered under the default `'Commands'` section header.
- **Section Order**: Custom section headers appear in the output in the order of first appearance of their constituent parameters or subcommands across the defined set. Default headers remain at their standard designated position or at the end of the sections list.
- **Formatting**: Group headings are wrapped, capitalized, and formatted consistently with standard Click help section headers.

## 3. Error Handling and Type Enforcement
- If a value passed to `help_group` is not of type `str` and is not `None`, a `TypeError` must be raised.
- Empty strings `""` or whitespace-only strings (e.g., `"   "`) passed as `help_group` values must be treated as `None`, falling back to default grouping behavior without raising an exception.

## 4. Interactions with Existing Features
- **HelpFormatter**: Interacts with `click.formatting.HelpFormatter` section-writing methods to render custom heading blocks and their corresponding option or subcommand tables.
- **Formatting Methods**: Extends the internal logic of `Command.format_options` and `Group.format_commands` to partition items by their `help_group` attributes before writing them to the formatter.
- **Decorators**: The `option`, `command`, and `group` decorators forward the `help_group` argument directly down to the respective `Option`, `Command`, or `Group` constructors.

## 5. Edge Cases
- **Mixed Grouping**: When a command defines both grouped options (e.g., `help_group='Advanced Options'`) and ungrouped options, Click correctly partitions them into separate sections (`'Advanced Options'` and `'Options'`).
- **Whitespace Stripping**: Whitespace-only or empty `help_group` arguments are normalized to `None` and do not generate blank or malformed section headers.
- **Inheritance and Nesting**: Command collections, multi-commands, and nested groups isolate their respective `help_group` parameters so that subcommands or options defined on one level do not cross-pollute help groups of parent or child commands.
