"""The result files of a run: what the caller named, copied out of the work folder before it goes.

Nothing in the folder is trusted: a link that leads out of it is not followed, and beyond a limit no file is taken at
all, never a part of them."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from runs.paths import inside

MAX_FILES = 200
MAX_BYTES = 5_000_000


def _below(work: Path, path: str) -> list[Path]:
    """The files of one named path that lie in the folder, a folder with everything below it."""
    top = work / path
    if not inside(work, top):
        return []
    found = sorted(top.rglob("*")) if top.is_dir() else [top]
    return [file for file in found if file.is_file() and inside(work, file)]


def collect(work: Path, wanted: Sequence[str], into: Path) -> dict[str, Any]:
    """The field `files` of the result (docs/run-result.md)."""
    named = {path: _below(work, path) for path in wanted}
    missing = sorted(path for path, found in named.items() if not found)
    files = {file.relative_to(work).as_posix(): file for found in named.values() for file in found}
    if len(files) > MAX_FILES or sum(file.stat().st_size for file in files.values()) > MAX_BYTES:
        return {"taken": [], "missing": missing, "reason": "limit"}
    taken = []
    for name, file in sorted(files.items()):
        target = into / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        taken.append({"path": name, "bytes": target.stat().st_size, "sha256": digest})
    return {"taken": taken, "missing": missing, "reason": None}
