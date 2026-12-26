"""One run: a command in a work folder that is deleted afterwards."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

TAIL = 2000


def execute(command: list[str], work: Path) -> dict[str, Any]:
    """Run `command` in `work` and delete the folder; the result by docs/run-result.md."""
    try:
        done = subprocess.run(command, cwd=work, capture_output=True, text=True, check=False)
        tail = (done.stdout + done.stderr)[-TAIL:]
        if done.returncode != 0:
            return {"state": "failed", "exit_code": done.returncode, "tail": tail}
        return {"state": "passed", "exit_code": 0, "tail": tail}
    finally:
        shutil.rmtree(work, ignore_errors=True)
