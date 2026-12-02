"""Where an exception came from, for a log line without secrets (HOT-59).

`describe(exc)` names the type of an exception, its closed code (`RunnerError.code`, never its item name), the errno
name of an `OSError` (`errno=EACCES`, never its path) and the place: the innermost `FRAMES` frames of its traceback as
`file:line:function`, innermost first, joined by `<`. The file is the path below the package root (`agent_runner/...`,
from the first segment that starts with `agent_`), else its base name: no home, volume or account appears. The message
of the exception is never part of it (it may carry content, a path or a secret).
"""

from __future__ import annotations

import errno
import traceback
from pathlib import PurePath

from agent_runner.errors import RunnerError

FRAMES = 6


def _file(path: str) -> str:
    parts = PurePath(path).parts
    for index, part in enumerate(parts):
        if part.startswith("agent_"):
            return "/".join(parts[index:])
    return PurePath(path).name


def place(exc: BaseException, frames: int = FRAMES) -> str:
    """The innermost `frames` frames of `exc`'s traceback, innermost first (`-` without a traceback)."""
    stack = traceback.extract_tb(exc.__traceback__)
    if not stack:
        return "-"
    return "<".join(f"{_file(frame.filename)}:{frame.lineno}:{frame.name}" for frame in reversed(stack[-frames:]))


def describe(exc: BaseException) -> str:
    """`error=<type> [code=<code>] [errno=<name>] at=<place>` of `exc`, without its message."""
    parts = [f"error={type(exc).__name__}"]
    if isinstance(exc, RunnerError):
        parts.append(f"code={exc.code}")
    if isinstance(exc, OSError) and exc.errno is not None:
        parts.append(f"errno={errno.errorcode.get(exc.errno, exc.errno)}")
    parts.append(f"at={place(exc)}")
    return " ".join(parts)
