#!/usr/bin/env python3
"""Measure whether sessions work better or worse with the harness of this working tree (`evals/harness/README.md`).

Runs with the platform's packages (`pip install -e '.[platform]'`); `run` needs root in a test VM and the model access
in `HARNESS_EVAL_MODEL_URL`, `HARNESS_EVAL_MODEL_KIND` (`api_key` or `bearer`) and `HARNESS_EVAL_MODEL_TOKEN_FILE`, a
file that holds the token and that nobody else may read.

    python3 scripts/harness_eval.py run --cases <id> --model <id> --judge-model <id> --out <dir>
    python3 scripts/harness_eval.py merge <dir>/report.json ... --out <dir>
    python3 scripts/harness_eval.py compare <dir>/report.json
    python3 scripts/harness_eval.py check-cases
    python3 scripts/harness_eval.py validate-judge --judge-model <id>
"""

from __future__ import annotations

import sys

from harness_evals.cli import main

if __name__ == "__main__":
    sys.exit(main())
