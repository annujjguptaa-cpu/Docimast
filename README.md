# Docimast

> Assay every task. Trust every benchmark.

Automated Harbor 0.25.x feature-development task factory targeting `pallets/click`.

## Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and configure `GENERATOR_PROVIDER`, `GENERATOR_MODEL`, and the corresponding API key.
3. Verify environment prerequisites (including running Docker daemon and Harbor 0.25.x):
   ```bash
   python scripts/check_env.py
   ```
