# Feature Requirement Specification: Interactive Prompt Retries with Custom Validator Callback and Max Attempts

## Overview
This feature enhances interactive prompting in Click by adding support for `validator` callbacks and `max_attempts` limits to `click.prompt()` and Option prompts. Users can define custom validation logic, enforce retry limits upon validation failure, and handle exhaustion of attempts cleanly via standard Click exceptions.

---

## 1. Public API Names, Signatures, and Defaults
- Parameter additions to `click.prompt()` and `click.core.Parameter.prompt_for_value()`:
  - `max_attempts`: An integer or `None` representing the maximum number of prompt attempts allowed. The default value is `None` (which implies unlimited attempts, subject to other exit conditions such as EOF).
  - `validator`: A callable or `None` taking a single argument (the processed/type-cast value) and returning a boolean (`True` if valid, `False` if invalid) or a string (representing a custom error message if invalid). The default value is `None`.

---

## 2. Runtime Behavior
- **Attempt Tracking**: 
  - Each time the user enters a value that successfully passes the basic type conversion and processing, the resulting value is passed to the `validator` callable (if provided).
- **Validation Outcomes**:
  - If the validator returns `True`, the prompted value is accepted, and `click.prompt()` returns the value.
  - If the validator returns `False`, returns a string error message, raises `ValueError`, or raises `BadParameter`, the attempt is considered failed.
- **Retry Mechanism**:
  - Upon a validation failure, Click prints the failure message to the error stream (`err=True`) and re-prompts the user for input.
  - This cycle repeats until the value passes validation, the maximum number of attempts is reached, or an interruption (such as EOF or KeyboardInterrupt) occurs.
- **Hidden Input / Passwords**:
  - Prompts with `hide_input=True` (or password-style option prompts) fully support `validator` and `max_attempts` behavior identical to standard prompts, re-prompting securely upon failure.

---

## 3. Error Handling and Attempt Exhaustion
- **Exceeding `max_attempts`**:
  - If the user fails to provide a valid input within the specified `max_attempts` count, `click.prompt()` raises a `click.exceptions.UsageError`.
  - For options configured with confirmation prompts (`confirmation_prompt=True`), attempt exhaustion or confirmation mismatch behavior integrates with `max_attempts` and raises `UsageError` or `Abort` accordingly.
- **Exception Types during Validation**:
  - If a validator raises `ValueError` or `BadParameter`, the exception message is caught, printed to the error stream, and treated as a validation failure rather than crashing the prompt immediately.
  - Other unexpected exceptions propagate normally without being caught by the prompt retry handler.

---

## 4. Interactions with Existing Features
- **Type Conversion**:
  - Type conversion (via the `type` parameter, e.g., `type=int`) occurs *before* the value is passed to the `validator` callback. If type conversion fails, standard type-conversion error handling occurs before validator execution.
- **Default Values**:
  - If a default value is present and accepted by the user without entering new input, it bypasses validation on the first attempt and is returned directly. If the user edits or inputs a new value, that new value undergoes validation.
- **Option Prompting**:
  - `click.core.Parameter.prompt_for_value()` delegates to `click.prompt()`, passing through `max_attempts` and `validator` arguments so that command-line options defined with prompt settings correctly enforce these rules.
- **Exceptions**:
  - Relies on `click.exceptions.UsageError` for attempt exhaustion and `click.exceptions.Abort` where user cancellation occurs.

---

## 5. Edge Cases
- **Invalid `max_attempts` Configuration**:
  - If `max_attempts` is provided as a non-integer type, or as an integer less than or equal to `0`, a `ValueError` must be raised immediately during prompt setup/initialization.
- **Empty or Whitespace Inputs**:
  - Empty or whitespace inputs follow standard Click blank input rules (checking against required status and default values) before validator execution.
