# Manual Fixes Log

Document any manual fixes or workarounds applied during setup or pipeline runs here.

## 2026-12-02 — Initial Environment & `hand_task_001` Setup
1. **Added `less` to `tasks_manual/hand_task_001/environment/Dockerfile`**:
   - `python:3.12-slim` omits the `less` binary, causing `tests/test_utils/test_echo_via_pager.py` (24 `less` cases) in `pallets/click` to fail inside Docker while all other 2,410 tests passed.
   - Installing `less` alongside `git` via `apt-get install -y --no-install-recommends git less` resolved all 24 failures, yielding `2434 passed, 24 skipped, 31000 deselected, 1 xfailed` on `click` tag `8.5.1`.
2. **Windows `PATH` refresh after installing Docker Desktop**:
   - After per-user Docker Desktop installation (`C:\Users\ASUS\AppData\Local\Programs\DockerDesktop\resources\bin`), pre-existing terminal/IDE sessions needed their `PATH` refreshed from the Windows registry (or reopened) for `docker` to resolve on `PATH`.
