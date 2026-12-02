#!/bin/bash
set -uo pipefail

python /tests/run_eval.py --repo-dir /app --output-dir /logs/verifier
