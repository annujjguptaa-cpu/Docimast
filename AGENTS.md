# Docimast — Innodata AI Hackathon, Track 1: Coding Task Factory

Tagline: Assay every task. Trust every benchmark.

## WHAT DOCIMAST DOES
It runs on a local clone of pallets/click checked out at a recorded base commit and automatically produces verified feature-development tasks, each one a Harbor 0.25.x task package. Every task is proven valid by Harbor's nop run (reward 0.0) and oracle run (reward 1.0), plus extra checks.

## HARD RULES FROM THE HACKATHON
- Only pallets/click (Python, pytest). No other repository.
- Base commit: a recent stable release tag where the build and the FULL existing test suite pass. Record the full 40-character hash.
- Feature-development or changed-behavior tasks ONLY. NO bug-fix tasks. A task never starts from a modified repo: its environment is the real commit and the reference solution is a patch on top.
- A generated feature must not already exist at the base commit or upstream.
- The factory must produce 5 distinct, substantively different tasks. Differences must be in behavior, rules or interactions, never rewording or renaming.
- Task package: instruction.md, solution/ (a patch), tests/ (new tests, regression test list, runner, fail_to_pass.json, pass_to_pass.json), environment/ (Dockerfile building click at the base commit), task.toml (repo details, base_commit, license). Take exact file names and formats from the organizer spec and from Harbor itself. NEVER guess them.
- Tests must never need network access or real credentials. No vulnerability or malware tasks.
- Reward rule: any regression test fails -> 0.0; all feature tests pass -> 1.0; otherwise the share of passing feature tests.

## TECH RULES
- Python 3.11+. Harbor: pip install "harbor==0.25.*". Docker must be running.
- Package name docimast. CLI: python docimast.py (commands: run, validate, report, reproduce).
- LLM providers sit behind ONE interface (anthropic, gemini, ollama), chosen by env vars GENERATOR_PROVIDER and GENERATOR_MODEL. Never hardcode a model name or a key. Keys come from .env; never print or commit them. Provide .env.example. Record every model used.
- NEVER modify the click clone in place. Work in temp copies or git worktrees.
- Solutions are produced as edit blocks (a JSON list of objects with file, search and replace) applied to a working copy at the base commit. The reference patch is whatever git diff then shows. click's files are large, so never ask a model to rewrite whole files.
- Tests are written from the instruction text only, never from the solution.
- NEVER special-case a task, a model or the test harness. No hardcoded expected outputs.
- Log everything under runs/<run_id>/: every LLM prompt and raw response, every command and its output, with timestamps.
- Someone else must be able to rerun the pipeline from the README with one command and no manual steps. Document every manual fix in docs/MANUAL_FIXES.md.
- Type hints, docstrings and logging in library code; print() only in CLI entry points. Every module gets pytest unit tests, and LLM calls must be mockable.
- Keep it simple. No web server, database or frontend unless I ask.

## LAYOUT
docimast/ (providers/, analysis/, planner/, generators/, packaging/, validator/, mutation/, evidence/)
docimast.py  config/  tests/  tasks/  tasks_manual/  runs/ (git-ignored)  docs/  scripts/
AGENTS.md  README.md  requirements.txt  .env.example

## WORKING RULES
- After each step run the verification checklist I give you and report the REAL output. Never claim success without running the commands.
- If something fails, fix it. Do not skip, mock away or weaken a check to make it pass.
- Show a short plan first only if it changes the layout above.
