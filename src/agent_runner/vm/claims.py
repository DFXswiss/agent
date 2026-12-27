"""Who works on which VM of a workgroup (05-runner.md section 3.3, ADR-2928).

The lock of a workgroup covers only decisions: which VM a session uses, and its booking. Whatever takes long - a clone,
a restart, a replacement, a stop, a deletion, the wait for a guest to boot - is a `Work`: it is begun under the lock,
names the VMs it holds (`Work.vms`) and then runs without the lock. So the starts of one workgroup do not wait for each
other's clones (2026-12-26: 36 starts stood behind one another on one device while its machine was idle).

The rules that keep this correct:

- a VM is held by at most one work: one held already is waited for or passed over (`Claims.alone`, `Claims.own`);
- an existing VM is claimed only under its workgroup's lock, and a placement looks at the claims before it reads the
  rows (`Claims.of_workgroup`): while it holds the lock, no VM it found free is stopped, restarted or deleted;
- a new VM is claimed the moment its id is known (`Claims.claim`), so nobody books it before the start it is made for;
- the start that made or restarted a VM takes the lock again before the work ends (`Turn.back`) and books it first.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(eq=False)
class Work:
    """One piece of long work on the VMs of a workgroup (module docstring)."""

    wg_id: str
    what: str
    """What is done (`new_vm`, `restart`, `replace`, `stop`, ...), for the log of a start that waits for it."""
    vms: set[str] = field(default_factory=set)
    cpus: int | None = None
    """The cores of the VM the workgroup has afterwards."""
    golden_version: str | None = None
    """Its golden; None: not known before the work ended."""
    shared: bool = True
    """Any session of the workgroup may use the VM afterwards (False: made for one task, ADR-112, or it goes)."""
    program: str | None = None
    """The agent program of the session the VM is made or restarted for, None without one: only a session of the same
    program shares the VM afterwards (ADR-3028)."""
    done: asyncio.Event = field(default_factory=asyncio.Event)


_WORK: ContextVar[Work | None] = ContextVar("vm_work", default=None)
"""The work the current asyncio task carries out (`Claims.scope`)."""


class Joining(Exception):
    """A placement that waits for the work of somebody else instead of making a VM of its own; `tied`: the session has
    no other VM to go to (a resume on its own VM), so it waits until the work ended."""

    def __init__(self, work: Work, *, tied: bool = False) -> None:
        super().__init__(work.what)
        self.work = work
        self.tied = tied


class Turn:
    """The workgroup's lock held for one placement: left for long work (`leave`) and taken again (`back`)."""

    def __init__(self, lock: asyncio.Lock) -> None:
        self.lock = lock
        self.held = True  # made by the holder

    def leave(self) -> None:
        self.held = False
        self.lock.release()

    async def back(self) -> None:
        await self.lock.acquire()
        self.held = True

    def end(self) -> None:
        if self.held:
            self.leave()


class Claims:
    """The locks and the works of the device's workgroups (module docstring)."""

    def __init__(self) -> None:
        self.works: list[Work] = []
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, wg_id: str) -> asyncio.Lock:
        return self._locks.setdefault(wg_id, asyncio.Lock())

    def of_workgroup(self, wg_id: str) -> list[Work]:
        return [work for work in self.works if work.wg_id == wg_id]

    def holder(self, vm_id: str) -> Work | None:
        """The work that holds the VM now."""
        return next((work for work in self.works if vm_id in work.vms), None)

    def begin(self, work: Work) -> Work:
        """Register `work`; the caller holds the workgroup's lock and has seen that nobody holds its VMs."""
        self.works.append(work)
        return work

    @contextlib.contextmanager
    def scope(self, work: Work) -> Iterator[None]:
        """Carry out the registered `work`; at its end its VMs are free and whoever waits for it goes on."""
        token = _WORK.set(work)
        try:
            yield
        finally:
            _WORK.reset(token)
            self.works.remove(work)
            work.done.set()

    def claim(self, vm_id: str) -> None:
        """The work of the current task holds the new VM `vm_id` as well; nothing outside a work (the pool's refill)."""
        work = _WORK.get()
        if work is not None:
            work.vms.add(vm_id)

    async def own(self, wg_id: str, vm_id: str) -> None:
        """The work of the current task holds the existing VM `vm_id` as well, once nobody else does; the caller reads
        its row afterwards. Only the successor of a VM is claimed so (`VmManager.replacement`), so no two works ever
        wait for each other."""
        work = _WORK.get()
        if work is None:
            return
        while True:
            async with self.lock(wg_id):
                other = self.holder(vm_id)
                if other is None or other is work:
                    work.vms.add(vm_id)
                    return
            await other.done.wait()

    @contextlib.asynccontextmanager
    async def alone(
        self, wg_id: str, vm_id: str, what: str, *, cpus: int | None = None, shared: bool = True, wait: bool = True
    ) -> AsyncIterator[bool]:
        """Hold the VM for a work outside a placement (a stop, a switch, a deletion), without the workgroup's lock:
        waits for whoever works on it now, or yields False with `wait` False (a periodic pass comes again). The caller
        reads the row inside: it may have changed while this waited."""
        while True:
            async with self.lock(wg_id):
                other = self.holder(vm_id)
                if other is None:
                    work = self.begin(Work(wg_id, what, {vm_id}, cpus=cpus, shared=shared))
                    break
            if not wait:
                yield False
                return
            await other.done.wait()
        with self.scope(work):
            yield True
