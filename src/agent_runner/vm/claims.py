"""Who works on which VM of a workgroup (05-runner.md section 3.3, ADR-2928).

The lock of a workgroup covers only the look at a VM: whether somebody works on it. Whatever takes long - a clone, a
restart, a replacement, a stop, a deletion, the wait for a guest to boot - is a `Work`: it is begun under the lock,
names the VMs it holds (`Work.vms`) and then runs without the lock. So the starts of one workgroup on different VMs do
not wait for each other's clones (2026-12-26: 36 starts stood behind one another on one device while its machine was
idle).

The rules that keep this correct:

- a VM is held by at most one work: one held already is waited for (`Claims.alone`, `Claims.own`), or a periodic pass
  comes again;
- an existing VM is claimed only under its workgroup's lock, and its row is read while it is held: a session's VM is not
  stopped, restarted or deleted between the look and the booking (`VmManager.ensure_vm`);
- a new VM is claimed the moment its id is known (`Claims.claim`), so nobody uses it before the work it is made for.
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
    """What is done (`session`, `restart`, `switch`, `stop`, ...), for the log of a start that waits for it."""
    vms: set[str] = field(default_factory=set)
    done: asyncio.Event = field(default_factory=asyncio.Event)


_WORK: ContextVar[Work | None] = ContextVar("vm_work", default=None)
"""The work the current asyncio task carries out (`Claims.scope`)."""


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
    async def alone(self, wg_id: str, vm_id: str, what: str, *, wait: bool = True) -> AsyncIterator[bool]:
        """Hold the VM for a work (a session's start, a stop, a switch, a deletion), without the workgroup's lock:
        waits for whoever works on it now, or yields False with `wait` False (a periodic pass comes again). The caller
        reads the row inside: it may have changed while this waited."""
        while True:
            async with self.lock(wg_id):
                other = self.holder(vm_id)
                if other is None:
                    work = self.begin(Work(wg_id, what, {vm_id}))
                    break
            if not wait:
                yield False
                return
            await other.done.wait()
        with self.scope(work):
            yield True
