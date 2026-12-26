"""One run: a command in a work folder that is deleted afterwards."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from runs.collect import collect
from runs.paths import named

TAIL = 2000


def execute(
    command: list[str], work: Path, files: Sequence[str] | None = None, into: Path | None = None
) -> dict[str, Any]:
    """Run `command` in `work` and delete the folder; the result by docs/run-result.md. The named `files` are copied to
    `into` before the folder goes, also after a red command."""
    try:
        wanted = [named(path) for path in files or ()]
        done = subprocess.run(command, cwd=work, capture_output=True, text=True, check=False)
        found: dict[str, Any] = {
            "state": "failed" if done.returncode else "passed",
            "exit_code": done.returncode,
            "tail": (done.stdout + done.stderr)[-TAIL:],
        }
        if wanted and into is not None:
            found["files"] = collect(work, wanted, into)
        return found
    finally:
        shutil.rmtree(work, ignore_errors=True)
