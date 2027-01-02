"""What the device keeps of a test run while its operation is open, so a restart of the runner loses none of it
(PR 3021; docs/platform/spec/13-work-vm.md section 12, `testrun`).

A daemon start empties `<runner home>/tmp`, where a run has its scratch directory, so these files lie next to the result
files in `<runner home>/run-files` (`resultfiles.directory`), one of each kind per operation:

- `workspace`: the exported workspace as it was when the run was requested, with the files of the earlier runs it names
  (`files_from`) - a hard link to the run's scratch file, no second copy. A run the platform starts again tests exactly
  that state, not what the session changed since;
- `snapshot`: the digest of that workspace, against which it is checked before it is used again, and the `files_from` of
  the result; written before the workspace. It also names the digest of the requested state (`requested`, None when it
  was never known) and says whether the kept workspace is another one (`anew`);
- `begun`: what the next runner needs to go on with the run whose job is about to start (`testrun.TestRuns._begin`): the
  job in its VM with its start and time limit, the VM's lifetime as it was fixed, the hash of the duplicate key and the
  result files the run names and got; before that VM goes, the end of the run (`ended`), so a runner cut off before the
  `result` leaves it to the next one; of a placed run the ticket at the hub instead of the job;
- `tail`: the end of the output of the run that goes on, its length and the job's time by then, renewed while the output
  grows and when the runner stops: the last lines of a run whose VM did not outlive the restart;
- `result`: the result of a run that ended, with its tail, written before its row says so. The row keeps no output
  (ADR-776 section 2a), so without this file a restart between the end of the run and the end of its operation would
  lose the result of a finished run;
- `lost`: the same of a run a restart ended (`error`, `restart`), for the operation that starts it again.

One more is named by an attempt instead of an operation, since its operation is another device's:

- `placed`: the `begun` of an attempt the hub placed on this device (`agent_runner.runplace.target`), with its order,
  its VM, the end of its output (`saved`, as `tail`) and, before that VM goes, the end of its run (`ended`). It goes
  once the sealed result is in the store (`Folder.forget`).

And one belongs to a CI check instead of a test run:

- `check`: what the next runner needs to go on with a check of the CI area (`agent_runner.ci.keep`), named by the
  check's ID. It goes when the area forgets the check (`Folder.forget`).

Every file is sealed with the task's key and named by the task, so the task's wipe removes it and no copy opens
afterwards (`taskwipe`, `sealfile`); the hub gets none. A file of an operation goes once that is not `executing` any
more (`Folder.sweep`). Keeping is help, never a condition: a file that cannot be written, or not be read a few times
(`Folder.again`), is logged and the run goes on without it."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner import bulkio, sealfile
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.identity import ensure_private_dir

WORKSPACE = "workspace"
SNAPSHOT = "snapshot"
BEGUN = "begun"
TAIL = "tail"
RESULT = "result"
LOST = "lost"
PLACED = "placed"
CHECK = "check"
PART = ".part"
_NAME_RE = re.compile(r"^[0-9a-f-]{36}\.([0-9a-f-]{36})\.(?:workspace|snapshot|begun|tail|result|lost)(?:\.part)?$")
_PLACED_RE = re.compile(r"^([0-9a-f-]{36})\.([0-9a-f-]{36})\.placed(?:\.part)?$")
_CHECK_RE = re.compile(r"^([0-9a-f-]{36})\.(ck-[0-9a-f]{12})\.check$")
"""A complete record only: one still being written belongs to a check this runner started itself."""
_FORGETTABLE = frozenset({f".{PLACED}", f".{CHECK}"})
"""The endings of the records `Folder.forget` removes; the others go with their operation (`Folder.sweep`)."""
AGAIN_SECONDS = (0.1, 0.4, 1.5)
"""The pauses before a read that failed is tried again (`Folder.again`): a passing failure, for example `EMFILE` right
after a start, loses no run, and a disk that stays broken holds the others for no more than their sum, once."""


def operation_of(name: str) -> str | None:
    """The operation a kept file belongs to; None for a file of another kind."""
    found = _NAME_RE.fullmatch(name)
    return None if found is None else found.group(1)


def attempt_of(name: str) -> str | None:
    """The attempt a `PLACED` record belongs to; None for a file of another kind."""
    found = _PLACED_RE.fullmatch(name)
    return None if found is None else found.group(2)


def _names(root: Path, wanted: re.Pattern[str] = _NAME_RE) -> list[str]:
    try:
        return [name for name in os.listdir(root) if wanted.fullmatch(name)]
    except FileNotFoundError:
        return []


def _link(source: Path, target: Path) -> None:
    ensure_private_dir(target.parent)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(target)
    os.link(source, target)


def _write(part: Path, task_id: str, data: bytes) -> None:
    ensure_private_dir(part.parent)
    sealfile.write_bytes(part, data, sealfile.task_seal(task_id))


def _read(source: Path, task_id: str) -> bytes | None:
    try:
        return sealfile.read_bytes(source, sealfile.task_seal(task_id))
    except FileNotFoundError:
        return None


def _link_kept(source: Path, target: Path) -> bool:
    try:
        os.link(source, target)
    except FileNotFoundError:
        return False
    return True


def _remove(root: Path, names: Sequence[str]) -> None:
    for name in names:
        with contextlib.suppress(FileNotFoundError):  # the task's wipe was faster
            os.unlink(root / name)


def _unread(error: Exception) -> bool:
    """The disk failed, not the content: an `OSError`, also one a check of the file made its own code from (`sync`)."""
    return isinstance(error, OSError) or isinstance(error.__context__, OSError)


@dataclass
class Folder:
    """The kept files of the open test runs of this device (module docstring)."""

    directory: Path
    log: Callable[[str], None]
    forgotten: set[Path] = field(default_factory=set)
    """The records `forget` removed: a write that a slow disk held up until then never brings one back (`_publish`)."""
    naming: dict[Path, threading.Lock] = field(default_factory=dict)
    """One lock for each `PLACED` or `CHECK` record, held while it gets its name and while `forget` removes it: never
    while it is written, and never by the record of another attempt."""
    broken: bool = False
    """A read failed until its last try (`again`); it stays so for the life of the process."""

    async def again[T](self, read: Callable[..., T], *args: Any) -> T:
        """`read(*args)` in the pool, tried again after each pause of `AGAIN_SECONDS`; the last failure is raised. After
        one read that failed to the end every later one has a single try, so many runs on a broken disk do not add the
        pauses up; a read that works in between changes nothing, as such a disk may still give some files."""
        for pause in AGAIN_SECONDS:
            if self.broken:
                break
            try:
                return await bulkio.run(read, *args)
            except (OSError, RunnerError) as error:
                if not _unread(error):
                    raise
            await asyncio.sleep(pause)
        try:
            return await bulkio.run(read, *args)
        except (OSError, RunnerError) as error:
            self.broken = self.broken or _unread(error)
            raise

    def path(self, task_id: str, operation_id: str, kind: str) -> Path:
        return self.directory / f"{task_id}.{operation_id}.{kind}"

    def _failed(self, kind: str, operation_id: str, error: BaseException) -> None:
        self.log(f"runner.testrun keep_failed kind={kind} operation_id={operation_id} error={type(error).__name__}")

    async def keep_workspace(self, task_id: str, operation_id: str, exported: Path) -> None:
        """Keep the run's exported workspace, a file sealed with the task's key in the run's scratch directory."""
        try:
            await bulkio.run(_link, exported, self.path(task_id, operation_id, WORKSPACE))
        except (OSError, RunnerError) as error:
            self._failed(WORKSPACE, operation_id, error)

    async def take_workspace(self, task_id: str, operation_id: str, exported: Path) -> bool:
        """Put the kept workspace of the operation to `exported`; False when there is none."""
        try:
            return await self.again(_link_kept, self.path(task_id, operation_id, WORKSPACE), exported)
        except OSError as error:
            self._failed(WORKSPACE, operation_id, error)
            return False

    async def put(self, kind: str, task_id: str, operation_id: str, record: Mapping[str, Any]) -> bool:
        """Keep a record of a run (every kind but `WORKSPACE`), in place of an earlier one of the operation (of the
        attempt for `PLACED`); False when it could not be written or is forgotten already."""
        target = self.path(task_id, operation_id, kind)
        try:
            return await bulkio.run(self._publish, target, task_id, json.dumps(dict(record)).encode("utf-8"))
        except (OSError, RunnerError, CryptoError) as error:
            self._failed(kind, operation_id, error)
            return False

    def _publish(self, target: Path, task_id: str, data: bytes) -> bool:
        """Write the record unless it is forgotten, looked at before the write and again before it gets its name: the
        write may take long and goes on when its caller was cancelled. A forgotten record never has its name again, not
        for a moment, so a runner that dies meanwhile leaves none either."""
        if target in self.forgotten:
            return False
        part = target.with_name(target.name + PART)
        _write(part, task_id, data)
        with self._named(target):
            if target in self.forgotten:
                _remove(part.parent, [part.name])
                return False
            os.replace(part, target)
        return True

    def _named(self, target: Path) -> contextlib.AbstractContextManager[object]:
        """The lock of a `PLACED` or `CHECK` record (`naming`); the other kinds are never forgotten and need none."""
        if target.suffix not in _FORGETTABLE:
            return contextlib.nullcontext()
        return self.naming.setdefault(target, threading.Lock())

    def _withdraw(self, target: Path) -> None:
        with self._named(target):
            _remove(target.parent, [target.name, target.name + PART])

    async def get(self, kind: str, task_id: str, operation_id: str) -> dict[str, Any] | None:
        """The kept record of the operation, None without one."""
        try:
            data = await self.again(_read, self.path(task_id, operation_id, kind), task_id)
            found = None if data is None else json.loads(data)
        except (OSError, RunnerError, CryptoError, ValueError) as error:
            self._failed(kind, operation_id, error)
            return None
        return found if isinstance(found, dict) else None

    async def placed(self) -> list[tuple[str, str]]:
        """The task and the attempt of every kept `PLACED` record; none when the directory cannot be read, so the runs
        of this device are judged all the same."""
        try:
            return await self._attempts()
        except OSError as error:
            self._failed(PLACED, "unknown", error)
            return []

    async def checks(self) -> list[tuple[str, str]]:
        """The task and the ID of every kept `CHECK` record; none when the directory cannot be read."""
        try:
            return await self._pairs(_CHECK_RE)
        except OSError as error:
            self._failed(CHECK, "unknown", error)
            return []

    async def _attempts(self) -> list[tuple[str, str]]:
        return await self._pairs(_PLACED_RE)

    async def _pairs(self, wanted: re.Pattern[str]) -> list[tuple[str, str]]:
        names = await self.again(_names, self.directory, wanted)
        return sorted({(found.group(1), found.group(2)) for name in names if (found := wanted.fullmatch(name))})

    async def retire(self, placement_id: str) -> bool:
        """`forget` the record of an attempt whose task the caller does not know, if there is one; False when it may
        still be there."""
        try:
            tasks = [task_id for task_id, attempt in await self._attempts() if attempt == placement_id]
        except OSError as error:
            self._failed(PLACED, placement_id, error)
            return False
        return all([await self.forget(task_id, placement_id) for task_id in tasks])

    async def forget(self, task_id: str, name: str, kind: str = PLACED) -> bool:
        """Remove the `PLACED` record of an attempt, or the `CHECK` one of a check, for good (`forgotten`); False when
        it could not be removed."""
        path = self.path(task_id, name, kind)
        self.forgotten.add(path)  # before the removal, so a write that ends meanwhile sees it
        try:
            await bulkio.run(self._withdraw, path)
        except OSError as error:
            self._failed(kind, name, error)
            return False
        return True

    async def names(self) -> list[str]:
        """The kept files by name (`sweep`)."""
        return await bulkio.run(_names, self.directory)

    async def sweep(self, names: Sequence[str], going: Collection[str]) -> None:
        """Remove those of `names` whose operation is not in `going`. The caller lists the names first and reads the
        operations after: a file is written while its operation goes on, so one listed before is never a newer one."""
        gone = [name for name in names if (found := _NAME_RE.fullmatch(name)) and found.group(1) not in going]
        if gone:
            await bulkio.run(_remove, self.directory, gone)
