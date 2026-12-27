"""Where an exception came from, for a log line without secrets (HOT-59).

`describe(exc)` names the type of an exception, its closed code (`RunnerError.code`, never its item name), the errno
name of an `OSError` (`errno=EACCES`, never its path), `reason=threads_exhausted` for a failure to start a thread
(`threads.exhausted`) and the place: the innermost `FRAMES` frames of its traceback as
`file:line:function`, innermost first, joined by `<`. The file is the path below the package root (`agent_runner/...`,
from the first segment that starts with `agent_`), else its base name: no home, volume or account appears. The message
of the exception is never part of it (it may carry content, a path or a secret). `guarded` runs one pass of a daemon
task's round and logs such a failure instead of ending the task; `PassAlarm` raises the alarm of a failing pass once.
"""

from __future__ import annotations

import errno
import sysconfig
import traceback
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from pathlib import PurePath

from agent_runner import threads
from agent_runner.errors import RunnerError

FRAMES = 6


def _file(path: str) -> str:
    """The path below the innermost package directory `agent_*` (an installation or home directory that happens to
    start with `agent_` further up never appears), else the base name."""
    parts = PurePath(path).parts[:-1]
    for index in range(len(parts) - 1, -1, -1):
        if parts[index].startswith("agent_"):
            return "/".join(PurePath(path).parts[index:])
    return PurePath(path).name


_LIBRARIES = tuple({sysconfig.get_paths()[key] for key in ("stdlib", "platstdlib", "purelib", "platlib")})


def _own(filename: str) -> bool:
    """A frame of our code: one of our packages (`agent_*`, also when installed into site-packages), else neither the
    standard library nor an installed package."""
    path = filename.replace("\\", "/")
    if "/site-packages/agent_" in path or "/dist-packages/agent_" in path:
        return True
    return not filename.startswith(_LIBRARIES) and "site-packages" not in path and "dist-packages" not in path


def place(exc: BaseException, frames: int = FRAMES) -> str:
    """Up to `frames` frames of `exc`'s traceback, innermost first (`-` without a traceback): the innermost frame,
    wherever it is, and then the innermost frames of our own code - a failure deep in the standard library (`EMFILE`
    in `subprocess`) still names the place in the runner that called it (review of HOT-59)."""
    stack = list(reversed(traceback.extract_tb(exc.__traceback__)))
    if not stack:
        return "-"
    chosen = [stack[0], *[frame for frame in stack[1:] if _own(frame.filename)]][:frames]
    return "<".join(f"{_shown(frame.filename)}:{frame.lineno}:{frame.name}" for frame in chosen)


def _shown(filename: str) -> str:
    """The path below our package for our own frames; a library frame keeps its base name only (an installation below a
    directory named agent_... never appears)."""
    return _file(filename) if _own(filename) else PurePath(filename).name


class PassAlarm:
    """The alarm of the passes of a daemon task's round (HOT-59). Since a pass no longer ends its task, the supervisor's
    `task_failing` never sees a failure a pass catches - also one that does not belong to a single VM, such as
    `OSError` `EMFILE` (too many open files) in every listing of every round. So the first unexpected failure of a pass
    raises `runner.alert pass_failing area=<area> pass=<name> error= [errno=] at=` once, and `CLEAN_PASSES` passes in
    a row without one end it (`runner.alert pass_recovered`): a pass that fails every other round, or that had nothing
    to do in one round, does not flap between the two (review of HOT-59)."""

    CLEAN_PASSES = 3

    def __init__(self, log: Callable[[str], None], area: str) -> None:
        self.log = log
        self.area = area
        self.failing: dict[str, str] = {}
        """The passes whose alarm is raised, with the failure that raised it."""
        self.clean: dict[str, int] = {}
        """Per pass in alarm: the passes in a row without a failure since its last failure."""

    def failed(self, name: str, cause: str) -> None:
        self.clean[name] = 0
        if name not in self.failing:
            self.failing[name] = cause
            self.log(f"runner.alert pass_failing area={self.area} pass={name} {cause}")

    def ok(self, name: str) -> None:
        if name not in self.failing:
            return
        self.clean[name] = self.clean.get(name, 0) + 1
        if self.clean[name] >= self.CLEAN_PASSES:
            self.clear(name)

    def clear(self, name: str) -> None:
        """End the alarm of a pass at once (a pass that runs no more, such as a reconciliation that is done)."""
        if self.failing.pop(name, None) is not None:
            self.clean.pop(name, None)
            self.log(f"runner.alert pass_recovered area={self.area} pass={name}")


_CAUGHT: ContextVar[list[str] | None] = ContextVar("failplace_caught", default=None)
"""The unexpected failures the running pass caught itself (`note`); the tasks a pass starts (`asyncio.gather`) share
the list, since they copy the context."""


def note(error: BaseException) -> str:
    """`describe(error)` of a failure a pass caught itself (per VM, pool entry or instance), noted for the alarm of the
    running pass (`guarded`); outside a pass only the text."""
    cause = describe(error)
    caught = _CAUGHT.get()
    if caught is not None:
        caught.append(cause)
    return cause


async def noted(work: Awaitable[object]) -> list[str]:
    """Await work a pass started in a task of its own and does not wait for; the failures it caught itself (`note`),
    which the pass that started it can no longer hear of: a later one reports them (`again`)."""
    caught: list[str] = []
    token = _CAUGHT.set(caught)
    try:
        await work
    finally:
        _CAUGHT.reset(token)
    return caught


def again(causes: Iterable[str]) -> None:
    """Count failures of work beside the passes (`noted`) for the alarm of the running pass."""
    caught = _CAUGHT.get()
    if caught is not None:
        caught.extend(causes)


async def guarded(
    log: Callable[[str], None], area: str, name: str, work: Awaitable[object], *, alarm: PassAlarm | None = None
) -> bool:
    """Await one pass of a daemon task's round; a failure it did not handle itself is logged with its place
    (`runner.<area> pass_failed pass=<name> error= at=`) and False returned, so the round goes on with its next pass
    and the next round tries again (HOT-59: one failing pass ended the task and, through the restart limit, the
    daemon). That failure, or the last one the pass caught itself (`note`), raises `alarm` once; a pass without any
    ends it. False when the pass failed or caught a failure. A cancellation is never caught."""
    caught: list[str] = []
    token = _CAUGHT.set(caught)
    try:
        await work
    except Exception as error:
        caught.append(describe(error))
        log(f"runner.{area} pass_failed pass={name} {caught[-1]}")
    finally:
        _CAUGHT.reset(token)
    if alarm is not None:
        if caught:
            alarm.failed(name, caught[-1])
        else:
            alarm.ok(name)
    return not caught


def describe(exc: BaseException) -> str:
    """`error=<type> [code=<code>] [errno=<name>] [reason=threads_exhausted] at=<place>` of `exc`, without its
    message; `reason=threads_exhausted` when it (or its cause) is a failure to start a thread (`threads.exhausted`)."""
    parts = [f"error={type(exc).__name__}"]
    if isinstance(exc, RunnerError):
        parts.append(f"code={exc.code}")
    if isinstance(exc, OSError) and exc.errno is not None:
        parts.append(f"errno={errno.errorcode.get(exc.errno, exc.errno)}")
    if threads.exhausted(exc):
        parts.append("reason=threads_exhausted")
    parts.append(f"at={place(exc)}")
    return " ".join(parts)
