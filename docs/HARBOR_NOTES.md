# Harbor 0.25.0 Notes (Docimast Reference)

Source inspected directly from installed `harbor==0.25.0` (`C:\Users\ASUS\AppData\Local\Programs\Python\Python314\Lib\site-packages\harbor\`) and `harbor --help` / `harbor run --help`.

## 1. Expected Task Folder Layout and File Names

Verified in `harbor/models/task/paths.py` (`TaskPaths`), `harbor/models/task/task.py` (`Task`), and `harbor/cli/template-task/`:

```text
<task_dir>/
├── instruction.md          # Task prompt shown to the agent (leading canary lines stripped)
├── task.toml               # Task configuration (schema_version = "1.4")
├── environment/            # Container build context (Dockerfile or docker-compose.yaml)
│   └── Dockerfile          # Optional only if environment.docker_image is set in task.toml
├── solution/               # Uploaded to /solution by OracleAgent
│   ├── solve.sh            # Executed by OracleAgent (or solve.bat on Windows; .sh preferred)
│   └── ...                 # Additional helper/patch files (e.g., solution.patch)
└── tests/                  # Uploaded to /tests by Verifier after agent finishes
    ├── test.sh             # Executed by Verifier (or test.bat on Windows; .sh preferred)
    └── ...                 # Test files and metadata (pytest files, JSON manifests, etc.)
```

Optional task files supported by `TaskPaths`:
- `trajectory.json`: optional ATIF prior context.
- `README.md`, `.gitignore`.
- `steps/<step_name>/`: per-step `instruction.md`, `solution/`, `tests/`, `workdir/` for multi-step tasks (`[[steps]]` in `task.toml`).

## 2. `task.toml` Schema and Contents

Verified in `harbor/models/task/config.py` (`TaskConfig`) and `harbor/lint/task.py`:

- `schema_version = "1.4"` (legacy `"version"` is normalized to `schema_version`).
- `[task]` (optional `PackageInfo`):
  - `name` (`"org/name"` format), `version`, `description`, `authors`, `keywords`.
- `[metadata]`:
  - Free-form TOML table (`dict[str, Any]`). Arbitrary project/benchmark fields such as `repo`, `repo_url`, `base_commit`, `license`, `difficulty`, `category`, `tags` belong here. Placing custom keys at the top level outside `[metadata]` triggers `harbor lint`'s `unknown-config-field` check.
- `[verifier]`:
  - `timeout_sec` (float, default `600.0`).
  - `env` (`dict[str, str]`), `user` (`str | int | None`), `network_mode` (`"public"`, `"no-network"`, `"allowlist"`), `allowed_hosts`.
  - `environment_mode`: `"shared"` or `"separate"`. When omitted, `resolve_task_verifier_mode()` defaults to `"shared"` unless `[verifier.environment]` is defined (which implies `"separate"`).
  - Note: In `"shared"` mode, the verifier runs inside the agent container, so tests see source modifications made by the agent/oracle. Note that `harbor lint` enables rule `shared-verifier` by default and flags `"shared"` mode unless ignored under `[metadata.harbor.lint]`.
- `[agent]`:
  - `timeout_sec` (float | None), `user` (`str | int | None`), `network_mode`, `allowed_hosts`.
- `[environment]`:
  - `build_timeout_sec` (float, default `600.0`), `docker_image` (`str | None`), `os` (`"linux"` default or `"windows"`), `cpus`, `memory_mb`, `storage_mb`, `gpus`, `network_mode` (default `"public"`), `allowed_hosts`, `env`, `workdir`, `healthcheck`.
- `[solution]`:
  - `env` (`dict[str, str]`): environment variables injected when `OracleAgent` runs `solve.sh`.

## 3. How the Test Runner Reports Reward and Where Harbor Reads It

Verified in `harbor/verifier/verifier.py` (`Verifier`) and `harbor/models/trial/paths.py` (`EnvironmentPaths`, `TrialPaths`):

1. Before uploading `tests/`, `Verifier._remove_reward_files()` deletes `/logs/verifier/reward.txt` and `/logs/verifier/reward.json`.
2. `Verifier` uploads `<task_dir>/tests/` to `/tests` inside the container, runs `chmod +x /tests/test.sh`, and executes `/tests/test.sh` from the container's working directory, capturing stdout/stderr to `/logs/verifier/test-stdout.txt` (mirrored/downloaded to `<trial_dir>/verifier/test-stdout.txt`).
3. After `test.sh` exits, `Verifier` downloads `/logs/verifier/` to `<trial_dir>/verifier/` (if not bind-mounted) and checks in order:
   - First: `<trial_dir>/verifier/reward.json` (container path `/logs/verifier/reward.json`) — parsed via `json.loads()`; accepts a flat JSON object `{key: number}` (e.g., `{"reward": 1.0}`) or a numeric scalar. Non-numeric or non-finite values (`NaN`, `Infinity`) raise `VerifierOutputParseError`.
   - Second (fallback if `reward.json` does not exist): `<trial_dir>/verifier/reward.txt` (container path `/logs/verifier/reward.txt`) — parsed as `float(text.read_text())` and wrapped as `{"reward": value}`. Empty or non-finite values raise errors.
   - If neither file exists, `RewardFileNotFoundError` is raised.
   - Note: `harbor/cli/template-task/tests/test.sh` contains a comment mentioning `rewards.json` (plural), which differs from the actual code in `Verifier` and `TrialPaths` (`reward.json` singular). Always write `/logs/verifier/reward.txt` and/or `/logs/verifier/reward.json`.

## 4. What `oracle` Does with `solution/`

Verified in `harbor/agents/oracle.py` (`OracleAgent`):

1. Resolves `<task_dir>/solution/` and `solve.sh` (or `solve.bat` on Windows, or per-step `steps/<step>/solution/solve.sh`).
2. Uploads the filtered `solution/` directory into `/solution` inside the container.
3. Runs `chmod +x /solution/solve.sh` if needed.
4. Resolves `[solution].env` variables and executes `/solution/solve.sh`, saving output to `/logs/agent/oracle.txt` (downloaded to `<trial_dir>/agent/oracle.txt`).
5. If `solve.sh` returns a non-zero exit code, writes the exit code to `<trial_dir>/agent/exit-code.txt`.

## 5. What `nop` Does

Verified in `harbor/agents/nop.py` (`NopAgent`):

- Both `NopAgent.setup()` and `NopAgent.run()` are no-ops (`pass`).
- It does not copy `solution/` or run any commands in the container; the environment remains at its initial base image state when `Verifier` executes `/tests/test.sh`.

## 6. Target `pallets/click` Environment & Pytest Details

- **Required `less` package in `environment/Dockerfile`**: `python:3.12-slim` omits the `less` binary, causing `tests/test_utils/test_echo_via_pager.py` (24 `less` test cases) to fail. Any `click` task `Dockerfile` built on `python:3.12-slim` must install `less` alongside `git` (`apt-get install -y --no-install-recommends git less`) automatically in the package builder and validator checks.
- **Why `31000 deselected` appears in full-suite `pytest` output**: This comes directly from `pallets/click`'s own `pyproject.toml` under `[tool.pytest.ini_options]`:
  - `addopts = "-m 'not stress'"`
  - `markers = ["stress: high-iteration stress tests for race conditions (deselect with '-m \"not stress\"')"]`
  - Collecting with `-m stress` (`--override-ini=addopts=`) confirms exactly `31000/33459` tests are marked `@pytest.mark.stress` (in `tests/test_stream_lifecycle.py` and `tests/test_utils/test_echo_via_pager.py`, e.g., 1,000-iteration parameterized stress loops), which `click`'s standard test run intentionally excludes and only runs in its dedicated `tox -e stress` environment.

## 7. Runtime Confirmation & Remaining UNCONFIRMED Items

- **Confirmed in live Harbor 0.25.0 Docker runs (`shared` verifier mode)**:
  - `harbor run -p tasks_manual/hand_task_001 -a nop -k 1 -o out/nop --no-delete -y` built the container from `environment/Dockerfile`, left `/app` untouched, executed `/tests/test.sh`, read `/logs/verifier/reward.txt` (`0.0`), and wrote trial logs under `out/nop/<timestamp>/<trial_id>/` (`result.json`, `trial.log`, `verifier/test-stdout.txt`, `verifier/reward.txt`, `agent/`, `artifacts/`).
  - `harbor run -p tasks_manual/hand_task_001 -a oracle -k 1 -o out/oracle --no-delete -y` uploaded `solution/` to `/solution`, ran `/solution/solve.sh` (saving `/logs/agent/oracle.txt`), ran `/tests/test.sh` in the same container, read `/logs/verifier/reward.txt` (`1.0`), and wrote trial logs under `out/oracle/<timestamp>/<trial_id>/`.
- **UNCONFIRMED**:
  - Live runtime behavior of `verifier.environment_mode = "separate"` with `tests/Dockerfile` (not exercised in `hand_task_001` because coding tasks require `shared` mode to test the agent's edits in `/app`).
  - Live runtime behavior of `reward.json` (confirmed in Harbor source code `Verifier._parse_reward_json`, while `hand_task_001` used `reward.txt`).
