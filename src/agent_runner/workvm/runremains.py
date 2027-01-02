"""What an ended test run left on this device: found, removed and counted (KONZEPT E-112 point 1, ADR-5898 step 2;
docs/platform/spec/13-work-vm.md section 12, `testrun`).

Every path of a run removes its own things (`testrun`, `runplace.target`, `runkeep`, `resultfiles`). This module is the
net below them: once per round of the daemon task `workvm` (`clear`) it lists what lies on the device for a test run,
takes out what a run that goes on, or a result that is still wanted, holds, removes the rest and looks once more. What
is still there then is a remain; its number and bytes are the device's reading (`Held.reading`), 0 in the normal state.
The monitoring only reads that value (`metrics.workvm.run_remains`): no request and no sample starts a look.

What holds each thing, without which it goes:

- the VM of scope `run` with its instance, disk and slot: the run or attempt that got it (`Held.vms`), a run a restart
  left that waits (`TestRuns.survivors`, `placed_here`), or a start in flight (`Held.starts`). A row `deleting` is the
  sweep's, which tries it each round;
- the scratch directory (`PREFIX`): the run that made it (`Held.scratch`);
- the files of an operation (`runkeep`): the operation while it is open (`OPEN_STATES`);
- the record and the sealed parts of an attempt: the attempt's task (`Held.placed`), a run a restart left, or a sealed
  result that waits for its source;
- a sealed result (`runner.placed_result`): its source, until the time the hub named;
- the archive of result files (ADR-2488): its row, until `kept_until`;
- the row `runner.test_run`: the operation while it is open. A run without an end gets one before its row goes
  (`TestRuns.end_rows`). Not counted: it holds no output and no file.

Not counted either: an archive before its `kept_until` (a documented function needs it on this device) and a sealed
result before the hub's time (the result on its way). Nothing is looked at before the runs of the runner before this one
were judged (`TestRuns.settled`) nor while the volume of the slot homes is away: the reading is then None, never 0."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_runner import bulkio
from agent_runner.vm.capacity import allocated_bytes
from agent_runner.workvm import records, resultfiles, runkeep
from agent_runner.workvm.manager import RUN_SCOPE
from agent_runner.workvm.records import WorkVm

PREFIX = "test-run-"
"""The start of the name of a run's scratch directory: other areas have theirs in the same folder."""
OPEN_STATES = ("accepted", "executing")
"""The states of an operation whose run may still be needed (as `TestRuns._operations_pass`)."""
_PARTS_RE = re.compile(r"^([0-9a-f-]{36})\.[0-9a-f-]{36}\.parts$")


def _nobody(_placement: str) -> bool:
    return False


@dataclass(frozen=True)
class Reading:
    """The remains of ended test runs on this device."""

    count: int
    bytes: int
    """What they take on the disk, as far as it can be read: a part that cannot be measured adds nothing."""


@dataclass
class Held:
    """What the test runs of this runner hold now (module docstring)."""

    vms: dict[str, str] = field(default_factory=dict)
    """Per run, or per attempt of another device's run, its VM."""
    starts: dict[object, datetime] = field(default_factory=dict)
    """When each start of a run VM that is in flight began: its row is older than its entry in `vms`."""
    scratch: set[str] = field(default_factory=set)
    """The scratch directories in use, by the name before the random end: known before the directory exists."""
    placed: Callable[[str], bool] = _nobody
    """Whether a task of this runner works on the attempt (`runplace.target.Target.works_on`)."""
    reading: Reading | None = None
    """The result of the last look; None: none yet, or it could not be taken."""

    async def obtain(self, key: str, workvms: Any, now: datetime, session: Any, **asked: Any) -> Any:
        """A run VM for the run or attempt `key` (`WorkVms.obtain`), held from the moment it is there."""
        start = object()
        self.starts[start] = now
        try:
            vm = await workvms.obtain(session, scope=RUN_SCOPE, **asked)
            self.vms[key] = vm.id
        finally:
            del self.starts[start]
        return vm

    def release(self, key: str, error: BaseException | None = None) -> None:
        """The run is over, and so is its claim on the VM, whether its deletion worked or not. Not when it was
        cancelled: the runner stops then, and the next one judges what is left."""
        if not isinstance(error, asyncio.CancelledError):
            self.vms.pop(key, None)

    @contextlib.asynccontextmanager
    async def scratch_dir(self, parent: Path, task_id: str | None) -> AsyncIterator[Path]:
        """The scratch directory of a run (`bulkio.scratch_dir`)."""
        name = PREFIX + uuid.uuid4().hex
        self.scratch.add(name)
        try:
            async with bulkio.scratch_dir(parent, task_id, name + "-") as path:
                yield path
        finally:
            self.scratch.discard(name)


@dataclass(frozen=True)
class Remain:
    """One thing of an ended run that is still there."""

    what: str
    bytes: int
    remove: Callable[[], Awaitable[object]]


async def clear(runs: Any) -> Reading | None:
    """Remove what ended runs left and keep the reading of what is still there (module docstring)."""
    try:
        reading = await _cleared(runs)
    except BaseException:
        runs.held.reading = None  # not known: never the value of an earlier look
        raise
    runs.held.reading = reading
    return reading


async def _cleared(runs: Any) -> Reading | None:
    if not runs.settled.is_set() or await runs.workvms.volume_away():
        return None
    await runs.end_rows()
    for remain in await _found(runs):
        runs.store.log(f"runner.testrun remain_found {remain.what} bytes={remain.bytes}")
        await runs.workvms._step("remains_pass", remain.what, remain.remove())
    left = await _found(runs)
    for remain in left:
        runs.store.log(f"runner.alert run_remains {remain.what} bytes={remain.bytes}")
    return Reading(len(left), sum(remain.bytes for remain in left))


async def _found(runs: Any) -> list[Remain]:
    return [*await _vms(runs), *await _scratch(runs), *await _results(runs), *await _files(runs)]


async def _vms(runs: Any) -> list[Remain]:
    def unheld(rows: Sequence[WorkVm]) -> list[WorkVm]:
        held = {
            *runs.held.vms.values(),
            *(survivor.vm.id for survivor in runs.survivors.values() if survivor.vm is not None),
            *(here.vm.id for here in runs.placed_here.values()),
        }
        since = min(runs.held.starts.values(), default=None)
        return [
            vm
            for vm in rows
            if vm.scope == RUN_SCOPE and vm.id not in held and (since is None or vm.created_at < since)
        ]

    workvms = runs.workvms
    first = {vm.id for vm in unheld(await records.live(workvms.deps.db))}
    if not first:
        return []
    # read again: one that ended between the first read and the look at who holds it is deleted by now
    left = [vm for vm in unheld(await records.live(workvms.deps.db)) if vm.id in first]
    found = []
    for vm in left:
        sizes = await asyncio.to_thread(workvms.deps.instance_bytes, vm.slot, [vm.lima_name])
        found.append(Remain(f"kind=vm workvm_id={vm.id}", sizes.get(vm.lima_name) or 0, _deletion(workvms, vm)))
    return found


def _deletion(workvms: Any, vm: WorkVm) -> Callable[[], Awaitable[object]]:
    async def delete() -> None:
        # the sweep has the rows `deleting`; without the volume the deletion would count as done while the disk stays
        if vm.state != "deleting" and await workvms.volume_pass():
            await workvms.delete(vm, reason="run_ended")

    return delete


async def _scratch(runs: Any) -> list[Remain]:
    parent = Path(runs.workvms.deps.scratch)
    names = [name for name in await bulkio.run(_names, parent) if name.startswith(PREFIX)]
    left = [parent / name for name in names if name.rpartition("-")[0] not in runs.held.scratch]
    return [
        Remain(f"kind=scratch name={path.name}", size, _removal(bulkio.remove_scratch, path))
        for path, size in (await bulkio.run(_sizes, left)).items()
    ]


async def _results(runs: Any) -> list[Remain]:
    """The sealed results of other devices' runs whose time at the hub is over and that no task drops."""
    async with runs.store.db.connection() as conn:
        cursor = await conn.execute(
            "SELECT placement_id::text, octet_length(sealed) FROM runner.placed_result WHERE keep_until <= %s",
            (runs.store.now(),),
        )
        rows = await cursor.fetchall()
    return [
        Remain(f"kind=result placement_id={placement}", size, _drop(runs, placement))
        for placement, size in rows
        if not runs.held.placed(placement)
    ]


def _drop(runs: Any, placement: str) -> Callable[[], Awaitable[object]]:
    async def drop() -> None:
        # first the record of its run: without the result it would look like a run to go on with (`Target._drop`)
        if runs.keep is not None and not await runs.keep.retire(placement):
            return
        async with runs.store.db.connection() as conn:
            await conn.execute("DELETE FROM runner.placed_result WHERE placement_id = %s", (placement,))

    return drop


async def _files(runs: Any) -> list[Remain]:
    if runs.keep is None:
        return []
    root = runs.keep.directory
    # the names first, then who needs them: a file is written while its run goes on (`runkeep.Folder.sweep`); an
    # archive gets its row under the lock
    async with contextlib.nullcontext() if runs.files is None else runs.files.lock:
        names = await bulkio.run(_names, root)
        if not names:
            return []
        async with runs.store.db.connection() as conn:
            now = runs.store.now()
            kept = await _ids(conn, "SELECT run_id FROM runner.test_run_files WHERE kept_until > %s", (now,))
            # a result without a time waits for the hub's answer
            sealed = await _ids(
                conn,
                "SELECT placement_id::text FROM runner.placed_result WHERE keep_until IS NULL OR keep_until > %s",
                (now,),
            )
            going = await _ids(
                conn,
                "SELECT id::text FROM runner.operation WHERE type = 'test.run' AND state = ANY(%s)",
                (list(OPEN_STATES),),
            )
    going |= runs.survivors.keys()

    def over(name: str) -> bool:
        if (operation := runkeep.operation_of(name)) is not None:
            return operation not in going
        if (run_id := resultfiles.run_of(name)) is not None:
            return run_id not in kept
        parts = _PARTS_RE.fullmatch(name)
        placement = runkeep.attempt_of(name) if parts is None else parts.group(1)
        if placement is None:
            return False  # no file of a test run
        here = placement in runs.placed_here or placement in runs.looking
        return not (here or placement in sealed or runs.held.placed(placement))

    left = [root / name for name in names if over(name)]
    return [
        Remain(f"kind=file name={path.name}", size, _removal(_unlink, path))
        for path, size in (await bulkio.run(_sizes, left)).items()
    ]


async def _ids(conn: Any, query: str, params: tuple[Any, ...]) -> set[str]:
    cursor = await conn.execute(query, params)
    return {str(row[0]) for row in await cursor.fetchall()}


def _removal(remove: Callable[[Path], object], path: Path) -> Callable[[], Awaitable[object]]:
    return lambda: bulkio.run(remove, path)


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


def _names(root: Path) -> list[str]:
    try:
        return sorted(os.listdir(root))
    except FileNotFoundError:
        return []


def _sizes(paths: Sequence[Path]) -> Mapping[Path, int]:
    """The bytes of each path that is still there: its run may have removed it since it was listed."""
    found = {}
    for path in paths:
        with contextlib.suppress(FileNotFoundError):
            size = path.lstat().st_size
            found[path] = (allocated_bytes(path) or 0) if path.is_dir() else size
    return found
