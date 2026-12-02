# Feature Specification: Configurable Prompt Validator Callback and Error Retry Message

## Overview
This feature introduces input validation capabilities to the interactive `click.prompt` function. It allows developers to specify a custom validation callable and a user-friendly error message that is displayed when input validation fails, prompting the user to try again rather than raising immediate errors or accepting invalid data.

## Public API Changes

* Add two new keyword arguments to `click.prompt` in `src/click/termui.py`:
  * `validator`: An optional callable (`t.Callable[[V], bool] | None`) that takes the processed/converted input value and returns a boolean (`True` if valid, `False` if invalid), or raises a `ValueError` or `ValidationError` when validation fails. The default value is `None`.
  * `invalid_prompt_message`: An optional string (`str | None`) representing the error message displayed when validation fails. The default value is `None`.

## Runtime Behavior

* **Execution Order**: The `validator` callable executes after any specified type conversion (via `type`) and after any `value_proc` processing have completed successfully on the raw input string.
* **Default Values**: 
  * If a `default` value is provided and the user presses Enter to accept the default, the `validator` also inspects the default value. If validation fails on the default value, the prompt enters the interactive loop and requests new input from the user.
* **Validation Success**: If the `validator` returns `True` or completes without raising an exception, `click.prompt` accepts the value and returns it.
* **Validation Failure**: 
  * If the `validator` returns `False` or raises a `ValueError` / `ValidationError`, `click.prompt` catches the failure.
  * If `invalid_prompt_message` is provided as a string, that exact string is printed to the output stream (respecting the `err` parameter setting).
  * If `invalid_prompt_message` is `None` but the validator raised an exception with a message, the exception's string representation is printed. If no message is available, a default fallback error message is used.
  * After printing the error message, the prompt loops and asks the user for input again.

## Error Handling & Exceptions

* **Type Conversion vs. Validation**: Type conversion and `value_proc` errors take precedence over validator execution. If input fails type conversion, the standard conversion error message prints and the prompt retries before the `validator` is ever invoked.
* **Exception Types**: The `validator` may communicate failure by returning `False` or by explicitly raising `ValueError` or a custom `ValidationError`. All such rejections are caught cleanly to drive the retry loop.

## Interactions with Existing Features

* **Hide Input**: When `hide_input=True`, the entered value is hidden during typing, converted, processed, and then passed to the `validator`. If validation fails, the retry loop continues to mask input appropriately.
* **Confirmation Prompt**: When `confirmation_prompt=True` (or specified as a string), the validation logic applies to the final confirmed and matched input value after the user provides matching entries.
* **Stream Handling (`err`)**: Error messages printed due to validation failure follow the same output stream routing (`sys.stderr` if `err=True`, otherwise standard output) as standard Click prompt errors.

## Edge Cases

* **Empty or Whitespace-Only Input**: If a user enters empty or whitespace-only input, it is processed normally through type conversion (if applicable) and then passed to the `validator`. The `validator` governs whether empty or whitespace-only values are acceptable.
* **Complex Return Types**: When `type` conversion produces complex objects (such as datetimes, UUIDs, or custom classes), the `validator` receives the fully realized converted object rather than raw strings.
