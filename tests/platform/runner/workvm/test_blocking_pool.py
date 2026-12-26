"""The `limactl` calls of the runner never wait for a thread of the event loop's default pool (long starts, stops and
clones could hold every thread of it, and the next start, its readiness probe and every VM shell would wait behind
them). Each test holds the only thread of the default pool for the whole step."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import re
import threading
import types
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agent_runner import bulkio, lifecycle
from agent_runner.vm import lima
from agent_runner.vm.pool import VmEnv
from agent_runner.workvm import service
from agent_runner.workvm.service import Bases


def _with_default_pool_held[T](step: Callable[[], Awaitable[T]]) -> T:
    """Run `step` while the only thread of the loop's default pool is held; a step that needs that thread runs into
    the 10 s bound (`TimeoutError`)."""

    async def scenario() -> T:
        asyncio.get_running_loop().set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=1))
        started, release = threading.Event(), threading.Event()

        def hold() -> None:
            started.set()
            release.wait(30)

        held = asyncio.ensure_future(asyncio.to_thread(hold))
        while not started.is_set():
            await asyncio.sleep(0.01)
        try:
            return await asyncio.wait_for(step(), 10)
        finally:
            release.set()
            await held

    return asyncio.run(scenario())


class _BaseLima:
    """The `Lima` of one slot as `Bases` uses it: the base of the image exists already."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def name(self, suffix: str) -> str:
        return "wp-t-" + suffix

    def get(self, name: str) -> object:
        self.calls.append(f"get {name} {threading.current_thread().name}")
        return types.SimpleNamespace(disk_bytes=0)  # a base of no larger disk than the class's smallest: kept


@dataclasses.dataclass
class _Command:
    calls: list[str]

    def lima(self, slot: int, prefix: str) -> _BaseLima:
        return _BaseLima(self.calls)


def test_the_base_of_a_clone_is_looked_up_outside_the_default_pool(tmp_path: Path) -> None:
    """`Bases` runs before every clone of a work VM (`deps.base_for`): its `limactl list` goes to the pool of
    `limactl` calls. Red before: it waited for the held thread of the default pool."""
    calls: list[str] = []
    bases = Bases(_Command(calls), "wp-t-", tmp_path / "golden.yaml", images=tmp_path)  # type: ignore[arg-type]
    name = _with_default_pool_held(lambda: bases(0, "wimg-1"))
    assert name.startswith("wp-t-")
    assert len(calls) == 1
    assert calls[0].split()[-1].startswith("limactl_")


def test_the_disk_of_a_base_is_read_off_the_loop_once_per_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1304: the size of the exported image (`Bases.disk_gib`, asked before every clone and before the
    slot lock) is read in the runner's pool of file work, never on the event loop or in its default pool, and only
    once per image. Red before: a `stat` on the loop."""
    (tmp_path / "wimg-1.img").write_bytes(b"disk")
    sizes: list[str] = []
    found = service._file_size

    def recorded(path: Path) -> int | None:
        sizes.append(threading.current_thread().name)
        return found(path)

    monkeypatch.setattr(service, "_file_size", recorded)
    bases = Bases(_Command([]), "wp-t-", tmp_path / "golden.yaml", images=tmp_path)  # type: ignore[arg-type]
    assert _with_default_pool_held(lambda: bases.disk_gib("wimg-1")) == 15
    assert _with_default_pool_held(lambda: bases.disk_gib("wimg-1")) == 15
    assert len(sizes) == 1  # the second ask takes the kept value
    assert sizes[0].startswith(bulkio.PREFIX)
    assert bases.disks == {"wimg-1": 15}


def test_drain_waits_for_a_call_whose_caller_was_cancelled() -> None:
    """The end of the daemon's loop waits for the `limactl` calls still running (`lima.drain`, `lifecycle`), as
    `asyncio.run` waited for them in the default pool: a deletion behind an abandoned start still happens (KOR-03).
    The call ends only after its caller was cancelled and the drain began."""
    order: list[str] = []
    release = threading.Event()

    def call() -> None:
        assert release.wait(10)
        order.append("call-ended")

    async def scenario() -> None:
        caller = asyncio.ensure_future(lima.blocking(call))
        await asyncio.sleep(0.05)
        caller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await caller
        threading.Timer(0.05, release.set).start()
        await lima.drain()
        order.append("drained")

    asyncio.run(scenario())
    assert order == ["call-ended", "drained"]


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("cancels", [1, 2])
def test_a_cancelled_caller_of_a_settled_call_leaves_after_its_end(cancels: int, fails: bool) -> None:
    """`lima.settled` runs under a lock: the caller gives the lock back only once the call ended, however often it is
    cancelled meanwhile and whether the call fails."""
    order: list[str] = []
    began, release = threading.Event(), threading.Event()

    def call() -> None:
        began.set()
        assert release.wait(10)
        order.append("call-ended")
        if fails:
            raise RuntimeError("call failed")

    async def scenario() -> None:
        caller = asyncio.ensure_future(lima.settled(call))
        while not began.is_set():
            await asyncio.sleep(0.01)
        for _ in range(cancels):
            caller.cancel()
            await asyncio.sleep(0.05)
        assert not caller.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        order.append("caller-left")

    asyncio.run(scenario())
    assert order == ["call-ended", "caller-left"]


def test_a_settled_call_that_has_not_begun_is_taken_back(monkeypatch: pytest.MonkeyPatch) -> None:
    release, ran = threading.Event(), list[str]()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(lima, "_pool", pool)
        pool.submit(release.wait, 10)

        async def scenario() -> None:
            caller = asyncio.ensure_future(lima.settled(ran.append, "ran"))
            await asyncio.sleep(0.05)
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(caller, 5)
            release.set()
            await lima.drain()

        asyncio.run(scenario())
    assert ran == []


def test_a_settled_call_answers_its_result_or_its_failure() -> None:
    async def scenario() -> int:
        with pytest.raises(ValueError, match="invalid literal"):
            await lima.settled(int, "x")
        return await lima.settled(int, "12", base=3)

    assert asyncio.run(scenario()) == 5


@pytest.mark.parametrize("fails", [False, True])
def test_the_daemon_ends_its_loop_only_after_the_calls_still_running(fails: bool) -> None:
    """The daemon's `serve` (`lifecycle._drained`) returns its code - or raises - only after a `limactl` call whose
    caller was cancelled has ended (KOR-03: the deletion behind an abandoned start), as `asyncio.run` waited for it in
    the default pool. Red without the drain: the code came back while the call still ran."""
    order: list[str] = []
    release = threading.Event()

    def call() -> None:
        assert release.wait(10)
        order.append("call-ended")

    async def served() -> int:
        caller = asyncio.ensure_future(lima.blocking(call))
        await asyncio.sleep(0.05)
        caller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await caller
        threading.Timer(0.05, release.set).start()
        if fails:
            raise RuntimeError("serve failed")
        return 3

    async def scenario() -> int | str:
        try:
            code: int | str = await lifecycle._drained(served())
        except RuntimeError:
            code = "raised"
        order.append("served")
        return code

    assert asyncio.run(scenario()) == ("raised" if fails else 3)
    assert order == ["call-ended", "served"]


CALL_SITES = (
    "workvm/manager.py",
    "workvm/service.py",
    "metrics/workvm.py",
    "metrics/sampler.py",
    "vm/pool.py",
    "vm/lifecycle.py",
)
"""The modules that call `limactl` from the daemon's event loop."""
DISK_WALK = re.compile(r"to_thread\(\s*(?:[A-Za-z_][\w.]*\.)?allocated_gib\s*,")
"""The one call that names a Lima instance on `asyncio.to_thread` on purpose: `allocated_gib(home, lima_name)` walks
one instance directory, which #1306 keeps out of the pool of `limactl` calls (a clone there may hold it for minutes,
and the disk room is read under the slot lock)."""


def hands_limactl_to_thread(line: str) -> bool:
    """Whether a line hands something of Lima to `asyncio.to_thread`: every line with `to_thread(` that names `lima` -
    a method of a `Lima` however it is reached (`lima.get`, `self.deps.lima_for(slot).delete`) or wrapped
    (`locked(env.lima.clone)`) -, except a line whose one `to_thread` call is the disk walk (`DISK_WALK`). The check
    stays as broad as before #1306 and exempts only that call, so a new form of a `limactl` call is never missed."""
    if "to_thread(" not in line or "lima" not in line:
        return False
    return not (line.count("to_thread(") == 1 and DISK_WALK.search(line))


def test_no_limactl_call_goes_to_the_default_pool() -> None:
    """Every `limactl` call of these modules goes through `lima.blocking` (or `VmEnv.blocking`, whose default it is):
    a call site put back on `asyncio.to_thread` would share the default pool again (Review 2 of #1203)."""
    root = Path(lima.__file__).resolve().parents[1]
    found = [
        f"{name}:{number}"
        for name in CALL_SITES
        for number, line in enumerate((root / name).read_text(encoding="utf-8").splitlines(), 1)
        if hands_limactl_to_thread(line)
    ]
    assert found == []


@pytest.mark.parametrize(
    ("line", "limactl"),
    [
        ("await asyncio.to_thread(lima.get, name)", True),
        ("await asyncio.to_thread(self.lima.start, row.lima_name)", True),
        ("found = await asyncio.to_thread(env.lima.stop, row.lima_name)", True),
        ("await asyncio.to_thread( self.env.lima.delete, name)", True),
        # a Lima reached through a call, or a method of it in a wrapper (`workvm/manager.py`, `metrics/workvm.py`,
        # `vm/pool.py` reach Lima this way through `blocking`)
        ("await asyncio.to_thread(self.deps.lima_for(slot).delete, n)", True),
        ("found = await asyncio.to_thread(workvms.deps.lima_for(slot).list)", True),
        ("await asyncio.to_thread(locked(env.lima.clone), golden, name)", True),
        # the disk walk beside a `limactl` call on the same line is no exemption
        ("a, b = await asyncio.to_thread(allocated_gib, h, n), await asyncio.to_thread(lima.get, n)", True),
        ("return await asyncio.to_thread(allocated_gib, home(), lima_name)", False),
        ("return await asyncio.to_thread(self.env.allocated_gib, lima_name)", False),
        ("found = await asyncio.to_thread(env.allocated_gib, row.lima_name)", False),
        ("await blocking(lima.get, name)", False),
        ("await env.blocking(locked(env.lima.clone), golden, name)", False),
    ],
)
def test_the_check_names_every_limactl_call_and_only_those(line: str, limactl: bool) -> None:
    """The check of `test_no_limactl_call_goes_to_the_default_pool` finds every line that hands something of Lima to
    `to_thread` - a method of a `Lima` however reached or wrapped - and exempts only the disk walk of an instance
    (#1306 measured the disk of a stopped VM that way, by design out of the pool of `limactl` calls)."""
    assert hands_limactl_to_thread(line) is limactl


def test_drain_also_waits_for_a_call_submitted_one_step_later() -> None:
    """A task woken by the end of one call may submit its next call one loop step later: the drain still waits for
    it (Review 2 of #1203)."""
    order: list[str] = []

    async def chain() -> None:
        await lima.blocking(order.append, "first")
        for _step in range(3):  # its cleanup takes a few loop steps before the next call
            await asyncio.sleep(0)
        await lima.blocking(order.append, "second")

    async def scenario() -> None:
        follow = asyncio.ensure_future(chain())
        await asyncio.sleep(0)
        await lima.drain()
        order.append("drained")
        await follow

    asyncio.run(scenario())
    assert order == ["first", "second", "drained"]


def test_workgroup_vms_call_limactl_in_its_own_pool() -> None:
    """The workgroup VMs' clone, start, stop and lists (`VmEnv.blocking`) use the pool of `limactl` calls by default,
    which has a thread for every start the gate admits and more for the other calls."""
    default: Any = VmEnv.__dataclass_fields__["blocking"].default
    assert default is lima.blocking
    assert lima.calls_at_once(36) == 36 + lima.OTHER_CALLS_AT_ONCE
    assert _with_default_pool_held(lambda: default(threading.current_thread)).name.startswith("limactl")
