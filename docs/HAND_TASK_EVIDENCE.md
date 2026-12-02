# Hand Task 001 Evidence (`tasks_manual/hand_task_001`)

## Task Summary
- **Task**: `docimast/hand-task-001` (`tasks_manual/hand_task_001/`)
- **Feature**: Add `default_command: str | None = None` support to `click.Group` (`src/click/core.py`).
- **Base tag**: `8.5.1`
- **Base commit**: `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`

## Base Commit Verification in Docker
```powershell
docker build -t docimast-click-851-check tasks_manual/hand_task_001/environment
docker run --rm docimast-click-851-check pytest -q
```
- **Summary**: `2434 passed, 24 skipped, 31000 deselected, 1 xfailed in 9.88s` (exit code `0`)

## Feature Absence Proof (`8.5.1` and `origin/main`)
```powershell
git -C vendor/click grep -n "default_command" 8.5.1
# Exit code 1 (no matches)

git -C vendor/click grep -n "default_command" origin/main
# Exit code 1 (no matches)
```

## Harbor Static Validation
```powershell
harbor lint tasks_manual/hand_task_001
# Exit code 0 (0 findings)
```

## Official Harbor `nop` Check
```powershell
harbor run -p tasks_manual/hand_task_001 -a nop -k 1 -o out/nop --no-delete -y
```
- **Reward**: `0.0` (`Mean: 0.000`, `Exceptions: 0`)
- **Regression (`pass_to_pass.json`)**: `166 passed in 0.42s` (`rc=0 total=166 passed=166 failed=0 skipped=0`)
- **Feature (`fail_to_pass.json`)**: `13 failed in 0.90s` (`rc=1 total=13 passed=0 failed=13 skipped=0`)
- **Log locations**:
  - Job result: `out/nop/2026-12-02__15-36-14/result.json`
  - Job log: `out/nop/2026-12-02__15-36-14/job.log`
  - Trial log: `out/nop/2026-12-02__15-36-14/hand_task_001__PvAffA6/trial.log`
  - Verifier stdout: `out/nop/2026-12-02__15-36-14/hand_task_001__PvAffA6/verifier/test-stdout.txt`
  - Reward file: `out/nop/2026-12-02__15-36-14/hand_task_001__PvAffA6/verifier/reward.txt`

## Official Harbor `oracle` Check
```powershell
harbor run -p tasks_manual/hand_task_001 -a oracle -k 1 -o out/oracle --no-delete -y
```
- **Reward**: `1.0` (`Mean: 1.000`, `Exceptions: 0`)
- **Regression (`pass_to_pass.json`)**: `166 passed in 0.44s` (`rc=0 total=166 passed=166 failed=0 skipped=0`)
- **Feature (`fail_to_pass.json`)**: `13 passed in 0.08s` (`rc=0 total=13 passed=13 failed=0 skipped=0`)
- **Log locations**:
  - Job result: `out/oracle/2026-12-02__15-36-54/result.json`
  - Job log: `out/oracle/2026-12-02__15-36-54/job.log`
  - Trial log: `out/oracle/2026-12-02__15-36-54/hand_task_001__4QffREz/trial.log`
  - Oracle stdout: `out/oracle/2026-12-02__15-36-54/hand_task_001__4QffREz/agent/oracle.txt`
  - Verifier stdout: `out/oracle/2026-12-02__15-36-54/hand_task_001__4QffREz/verifier/test-stdout.txt`
  - Reward file: `out/oracle/2026-12-02__15-36-54/hand_task_001__4QffREz/verifier/reward.txt`
