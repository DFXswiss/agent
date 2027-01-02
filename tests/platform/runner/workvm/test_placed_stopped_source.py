"""A placed work VM that is stopped keeps its disk on its target until the pass of its session's device ends its
placement (ADR-5782); a call before that starts it again there (ML-18, `agent_runner.workvm.placed_source`, "Stop"), on
a real runner store.

`Keeping` stands for a hub that knows `stop` and `resume`; `HubSide` of `test_placed_source.py` is one that does not.
The target's side is `test_placed_stopped_target.py`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.guestlink.errors import GuestRefused
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync.http import HubRefusal
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import jobs, placed_source, records, remote
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm.manager import ASK_AGAIN_S, NOT_THERE, STILL_ENDING, CallFailed, WorkVms

from .kit import SESSION, START, World, before_the_last_look, session
from .test_placed_source import ID, OTHER, HubSide, answer, live_session, older_hub, recorded, rows, wire, world
from .test_remote_calls_stream import PLACEMENT, B
from .test_task_volume import LATE, answered, restarted, stored

__all__ = ["world"]

RUN = {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 0}
KEPT = ("stopped", None, PLACEMENT, True)
SILENT = ConnectionError("no hub")


def nth(resume: int) -> str:
    """The hub's name of the resume of that number."""
    return f"2026-12-27T12:00:00.{resume:03d}Z"


class Keeping(HubSide):
    """A hub that keeps the disk of a stopped placement (`agent_hub.workplace.store`): `told` are the actions it got,
    `named` the attempt each one named, `words` its next answers to one of them (a body, or the error the hub client
    raises), else it does what it is told. An action that names an older attempt than `attempt` changes nothing, and a
    stop of a stopped placement names the attempt anew. The answers to `lost` further actions are lost after it did
    them."""

    def __init__(self, *answers: Any, standing: Any = None, **words: list[Any]) -> None:
        super().__init__(*answers, standing=standing)
        self.told: list[str] = []
        self.named: list[str | None] = []
        self.words = words
        self.attempt: str | None = None
        self.resumes = 0
        self.names = 0
        self.lost = 0

    def renamed(self) -> None:
        self.names += 1
        self.attempt = nth(self.names)

    def resumed(self) -> None:
        self.resumes += 1
        self.renamed()

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        action = body.get("action")
        if action is None or self.refusal is not None:
            return await super().post(path, body)
        named = body.get("resumed_at")
        assert body == {"placement_id": PLACEMENT, "action": action, **({} if named is None else {"resumed_at": named})}
        self.told.append(action)
        self.named.append(named)
        if self.words.get(action):
            word: Any = self.words[action].pop(0)
            if isinstance(word, Exception):
                raise word
            if word["state"] == "placed":
                self.resumed()
            return {"resumed_at": self.attempt, **word}
        state = self.standing["placement_state"]
        if named == self.attempt and action == "stop":
            if state == "stopped":
                self.renamed()
            state = "stopped"
            self.standing = answer(state)
        elif named == self.attempt and state == "stopped":
            self.resumed()
            state = "placed"
            self.standing = answer("running")
        if self.lost:
            self.lost -= 1
            raise SILENT
        return {"state": state, "kept_until": "2026-12-28T12:00:00.000Z", "reason": None, "resumed_at": self.attempt}


async def attempt(vms: WorkVms) -> str | None:
    """The newest resume the record knows."""
    found = await records.get(vms.deps.db, ID)
    assert found is not None
    return found.remote_resumed_at


async def stopped_at(vms: WorkVms) -> datetime | None:
    found = await records.get(vms.deps.db, ID)
    assert found is not None
    return found.stopped_at


def test_a_stopped_vm_keeps_its_disk_and_runs_again_at_the_next_call(world: World) -> None:
    """The hub is told `stop`, never an end; the next call starts the same VM under a fresh key, once for calls side by
    side."""

    async def body(vms: WorkVms) -> Keeping:
        hub = Keeping()
        placed = wire(world, vms, hub)
        vm = await recorded(vms)
        before = await records.remote_key(vms.deps.db, ID)
        assert await vms.stop(vm, reason="credit_exhausted")
        assert not await vms.stop(vm, reason="credit_exhausted")
        assert rows(world) == [KEPT]
        assert await stopped_at(vms) == world.now
        assert hub.told == ["stop"]
        await asyncio.gather(*(vms.call(None, session(), "workvm_exec", RUN) for _ in range(2)))
        assert hub.told == ["stop", "resume"]
        assert rows(world) == [("running", None, PLACEMENT, True)]
        assert await stopped_at(vms) is None
        assert await records.remote_key(vms.deps.db, ID) != before
        assert placed.known == {ID}
        assert await attempt(vms) == nth(1)
        assert await vms.stop(vm, reason="credit_exhausted")
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert hub.told == ["stop", "resume"] * 2
        assert hub.named == [None, None, nth(1), nth(1)]
        return hub

    assert world.run(body).cancelled == []
    assert world.calls == []  # nothing of it runs on this device


@pytest.mark.parametrize("end", ["paused", "idle"])
def test_an_idle_vm_and_one_of_a_paused_session_end_with_their_placement(world: World, end: str) -> None:
    """ADR-5782: a work VM works or is deleted. The source asks the hub for no stop that keeps the disk on the target;
    it ends the placement, and the VM is deleted."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        vm = await recorded(vms)
        placed.known.add(ID)
        if end == "paused":
            assert await vms.pause(session(), reason="session_paused") == [ID]
        else:
            world.now += timedelta(seconds=world.settings.idle_seconds + 1)
            assert await placed._idle(vms, vm)
        reason = "session_paused" if end == "paused" else "idle"
        assert (hub.told, [placement for placement, _ in hub.cancelled]) == ([], [PLACEMENT])
        current = await records.get(vms.deps.db, ID)
        assert current is not None
        assert (current.state, current.stopped_at) == ("deleted", None)
        assert await records.delete_reason(vms.deps.db, ID) == reason

    world.run(body)


@pytest.mark.parametrize(
    ("word", "standing", "repeated"),
    [
        (HubRefusal(503, "unavailable"), None, ["resume"]),
        (SILENT, None, ["resume"]),
        ({"state": "stopped", "reason": "device_offline"}, None, []),
        ({"state": "placed", "reason": None}, answer("stopped", reason="workvm_unavailable"), []),
        ({"state": "placed", "reason": None}, answer("accepted"), []),
    ],
    ids=["refused", "silent", "offline", "no-room", "too-long"],
)
def test_a_vm_that_does_not_start_again_stays_stopped_and_says_so(
    world: World, monkeypatch: pytest.MonkeyPatch, word: Any, standing: Any, repeated: list[str]
) -> None:
    """Never a new VM with an empty disk: the call fails, retryable, and the time of the first stop stays. A resume
    without an answer is asked again first, so none can start the VM after its stop."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping(resume=[word])
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        first = await stopped_at(vms)
        world.now += timedelta(minutes=5)
        if standing is not None:
            hub.standing = standing
        wait = placed_source.RESUME_SECONDS
        if standing == answer("accepted"):
            monkeypatch.setattr(placed_source, "RESUME_SECONDS", 0.0)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert (caught.value.code, caught.value.retryable, caught.value.message) == (
            "workvm_unavailable",
            True,
            NOT_THERE,
        )
        assert rows(world) == [KEPT]
        assert await stopped_at(vms) == first
        assert hub.told == ["stop", "resume", *repeated, "stop"]  # nobody waits for that start any more
        monkeypatch.setattr(placed_source, "RESUME_SECONDS", wait)
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert hub.cancelled == []

    world.run(body)


@pytest.fixture
def _short(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool call waits 0.3 s for a resume instead of 20 s, and leaves 0.1 s for the task volume."""
    monkeypatch.setattr(manager_module, "VOLUME_LEAST", 0.1)
    monkeypatch.setattr(manager_module, "GUEST_MAX", manager_module.ANSWER_RESERVE + 0.4)


def slow_start(hub: Keeping) -> asyncio.Event:
    """The hub says that the resumed VM runs once the event is set."""
    runs = asyncio.Event()

    async def starts() -> None:
        await runs.wait()

    hub.on_poll = {len(hub.asked) + 1: starts}
    return runs


async def refused(vms: WorkVms) -> str:
    with pytest.raises(CallFailed) as caught:
        await vms.call(None, session(), "workvm_exec", RUN)
    assert caught.value.error == "unavailable"
    return caught.value.message


@pytest.mark.usefixtures("_short")
@pytest.mark.parametrize("by", ["call", "request"])
def test_a_resume_that_outlasts_its_call_goes_on_and_the_next_one_joins_it(world: World, by: str) -> None:
    """Review 2 of #4639: the device may take longer than the guest waits, whose call then ended without a cause."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        runs = slow_start(hub)
        for _ in range(2):
            assert await refused(vms) == manager_module.RESUMING
            assert await placed.settle(vms) == []  # the pass leaves a resume that goes on alone
        assert (rows(world)[0][0], hub.told, world.started) == ("starting", ["stop", "resume"], [])
        assert vms._start_in_flight(await vms._scoped_vm(session()) or pytest.fail("no VM"))
        asyncio.get_running_loop().call_later(0.1, runs.set)
        if by == "call":
            await vms.call(None, session(), "workvm_exec", RUN)
        else:
            assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert (rows(world), hub.told) == ([("running", None, PLACEMENT, True)], ["stop", "resume"])
        assert len(world.started) == (by == "call")
        assert (vms.resumes.running, vms.resumes.waiting, vms.resumes.unheard) == ({}, {}, {})

    world.run(body)


@pytest.mark.usefixtures("_short")
@pytest.mark.parametrize("again", [False, True], ids=["same-daemon", "restarted"])
def test_a_failed_resume_nobody_waited_for_is_told_to_the_next_call_once(world: World, again: bool) -> None:
    """Also by a daemon that restarted in between, and by none that restarted after that."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        runs = slow_start(hub)
        assert await refused(vms) == manager_module.RESUMING
        hub.answers = [answer("stopped", reason="workvm_unavailable")]
        resume = vms.resumes.running[ID]
        runs.set()
        await asyncio.wait({resume})
        assert (rows(world), hub.told) == ([KEPT], ["stop", "resume", "stop"])
        if again:
            vms = await restarted(vms)
            wire(world, vms, hub)
        assert await refused(vms) == f"The stopped work VM could not start yet: {NOT_THERE}"
        assert hub.told == ["stop", "resume", "stop"]  # said before anything is started anew
        if again:
            vms = await restarted(vms)
            wire(world, vms, hub)
        await vms.call(None, session(), "workvm_exec", RUN)
        assert (rows(world)[0][0], hub.told[-1]) == ("running", "resume")

    world.run(body)


@pytest.mark.parametrize("meanwhile", ["nothing", "started", "too-old"])
def test_a_failed_resume_no_session_got_waits_for_the_next_daemon(world: World, meanwhile: str) -> None:
    """The next daemon tells it once, unless the VM started again before the restart or 120 s went by."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping(resume=[{"state": "stopped", "reason": "device_offline"}])
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        said = ("unavailable", f"The stopped work VM could not start yet: {NOT_THERE}")
        assert await answered(vms, "workvm_exec", RUN, LATE) == said
        assert [row[:3] for row in await stored(vms)] == [(ID, "resume", said[1])]
        if meanwhile == "started":
            assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
            assert await stored(vms) == []
        if meanwhile == "too-old":
            world.now += timedelta(seconds=manager_module.UNCLAIMED_SECONDS + 1)
        fresh, told = await restarted(vms), list(hub.told)
        wire(world, fresh, hub)
        if meanwhile == "nothing":
            assert await answered(fresh, "workvm_exec", RUN) == said
            assert (hub.told, await stored(fresh)) == (told, [])  # said before anything is started anew
        await fresh.call(None, session(), "workvm_exec", RUN)
        assert rows(world)[0][0] == "running"
        assert hub.told == [*told, *["resume"] * (meanwhile != "started")]
        assert await stored(fresh) == []

    world.run(body)


@pytest.mark.parametrize("asked", [False, True])
def test_a_failed_resume_whose_answer_came_too_late_is_told_to_the_next_call_once(world: World, asked: bool) -> None:
    """Review 1 of #4660: the call waited for the resume, so its failure counted as heard, although the guest had given
    up on the call. A request in between that started the VM ends it."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping(resume=[{"state": "stopped", "reason": "device_offline"}])
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        said = ("unavailable", f"The stopped work VM could not start yet: {NOT_THERE}")
        assert await answered(vms, "workvm_exec", RUN, GuestRefused("pending", 404, "not_found")) == said
        assert vms.resumes.unheard[ID].message == said[1]
        told = list(hub.told)
        if asked:
            assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        else:
            assert await answered(vms, "workvm_exec", RUN) == said
            assert hub.told == told  # said before anything is started anew
        assert vms.resumes.unheard == {}
        await vms.call(None, session(), "workvm_exec", RUN)
        assert (rows(world)[0][0], hub.told) == ("running", [*told, "resume"])

    world.run(body)


def test_a_late_failure_of_a_resume_does_not_outlive_a_newer_start(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        for newer in (False, True):
            old = manager_module.Unheard("old", time.monotonic(), time.monotonic())
            unheard = vms._resume_refused(ID, old).unheard
            assert unheard is not None
            if newer:
                await asyncio.sleep(0.001)
                vms.volumes.closed(ID)
            unheard()
            assert (ID in vms.resumes.unheard) is not newer
            vms.resumes.unheard.clear()

    world.run(body)


@pytest.mark.parametrize("kept", [False, True])
@pytest.mark.parametrize("by", ["call", "request"])
def test_an_unsettled_stop_nobody_heard_of_refuses_no_later_call(
    world: World, monkeypatch: pytest.MonkeyPatch, by: str, kept: bool
) -> None:
    """Reviews of #4712: the end of a stop that the hub does not confirm is no failed start. The next call asks again,
    so nothing of it is kept, which would refuse a call once the VM could start - nor of a start that failed before,
    whether a call or a request met that end."""

    async def body(vms: WorkVms) -> None:
        placed = wire(world, vms, Keeping())

        async def silent(_vm: object, _reason: str) -> None:
            """The hub gives no word on the stop."""

        with monkeypatch.context() as patched:
            patched.setattr(placed, "stop", silent)
            await vms.stop(await recorded(vms), reason="credit_exhausted")
            assert rows(world)[0][0] == "stopping"
            if kept:
                vms.resumes.unheard[ID] = manager_module.Unheard("old", time.monotonic(), time.monotonic())
            if by == "call":
                said = await answered(vms, "workvm_exec", RUN, GuestRefused("pending", 404, "not_found"))
                assert said == ("unavailable", f"The stopped work VM could not start yet: {NOT_THERE}")
            else:
                with pytest.raises(OperationFailed) as caught:
                    await vms.request(session(), {"cpus": 4})
                assert caught.value.message == NOT_THERE
        assert vms.resumes.unheard == {}
        await vms.call(None, session(), "workvm_exec", RUN)
        assert rows(world)[0][0] == "running"

    world.run(body)


def test_a_resume_that_fails_as_its_call_gives_up_is_told_once(world: World) -> None:
    """Review 2 of #4660: the timer of the waiting call and the end of the resume fell into one turn of the loop. The
    call took the failure before `_resume_done` ran, which then kept it for the next call as well."""

    async def body(vms: WorkVms) -> None:
        loop, over, taken = asyncio.get_running_loop(), asyncio.Event(), list[bool]()

        async def fails() -> None:
            await over.wait()
            raise OperationFailed("workvm_unavailable", message="No room.")

        task = asyncio.create_task(fails())
        vms.resumes.running[ID] = task
        task.add_done_callback(lambda ended: taken.append(ended in vms.resumes.told))
        task.add_done_callback(partial(vms._resume_done, ID))
        call = asyncio.create_task(vms._joined(ID, task, 0.02))
        await asyncio.sleep(0)
        loop.call_later(0.01, over.set)
        _both_timers_pass()
        with pytest.raises(OperationFailed):
            await call
        assert taken == [True]  # the order this test is about
        resumes = vms.resumes
        assert (resumes.running, resumes.waiting, resumes.told, resumes.unheard) == ({}, {}, set(), {})

    world.run(body)


def _both_timers_pass() -> None:
    """The loop stands still until both timers are due, so it runs them in one turn, in the order of their times."""
    time.sleep(0.05)


@pytest.mark.parametrize(("code", "again"), [(jobs.CRYPT_FAILED, False), (EXIT_TIMEOUT, True)])
def test_a_request_that_resumes_a_vm_says_that_its_volume_does_not_open(world: World, code: int, again: bool) -> None:
    """Review 2 of #4639: the resume succeeded and the request answered that the VM runs. The VM keeps its disk."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        wire(world, vms, hub)
        vm = await recorded(vms)
        await vms.stop(vm, reason="credit_exhausted")
        world.helper_fail["crypt"] = jobs.ShellResult(code, b"", False)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        said = manager_module.VOLUME_UNANSWERED if again else manager_module.VOLUME_FAILED
        where = f"the work VM {ID} on the device {vm.remote_target}"
        assert (caught.value.message, caught.value.retryable) == (said.format(where=where), again)
        assert (rows(world), hub.cancelled) == ([("running", None, PLACEMENT, True)], [])

    world.run(body)


def test_a_resume_whose_end_the_hub_does_not_hear_is_stopped_by_the_pass(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        hub = Keeping(resume=[SILENT])
        placed = wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        hub.words["stop"] = [SILENT]
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert caught.value.message == NOT_THERE
        assert rows(world)[0][0] == "stopping"
        assert await placed.settle(vms) == []
        assert rows(world) == [KEPT]

    world.run(body)


def test_a_resume_whose_answer_was_lost_is_stopped_by_its_own_name(world: World) -> None:
    """The hub resumed the VM and this device does not know it. A stop that named the first start would change nothing,
    so the resume is asked again: it starts nothing anew and answers the attempt, which the stop names."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        hub.lost = 2
        with pytest.raises(OperationFailed):
            await vms.request(session(), {"cpus": 4})
        assert (rows(world)[0][0], placed.unheard) == ("stopping", {ID})
        assert await placed.settle(vms) == []
        assert rows(world) == [KEPT]
        assert hub.told == ["stop", "resume", "resume", "resume", "stop"]
        assert hub.named == [None, None, None, None, nth(1)]
        assert (hub.standing, hub.resumes, placed.unheard) == (answer("stopped"), 1, set())

    world.run(body)


@pytest.mark.parametrize("restarted", [False, True], ids=["same-daemon", "restarted"])
def test_a_delayed_resume_starts_nothing_once_its_call_gave_up(world: World, restarted: bool) -> None:
    """The first resume is on its way, the repeated one finds the target offline, and the VM is stopped - by the call,
    or by the pass of a new daemon that knows nothing of a resume without an answer. The first one arrives only then."""

    async def body(vms: WorkVms) -> None:
        offline = {"state": "stopped", "reason": "device_offline"}
        hub = Keeping(resume=[SILENT, offline])
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        if restarted:
            hub.words["stop"] = [SILENT]
        with pytest.raises(OperationFailed):
            await vms.request(session(), {"cpus": 4})
        if restarted:
            assert rows(world)[0][0] == "stopping"
            fresh = wire(world, vms, hub)
            assert fresh.unheard == set()
            assert await fresh.settle(vms) == []
        assert rows(world) == [KEPT]
        assert hub.told == ["stop", "resume", "resume", *["stop"] * (1 + restarted)]
        assert hub.named == [None] * len(hub.told)
        late = await hub.post(placed_source.CANCEL, {"placement_id": PLACEMENT, "action": "resume"})
        assert (late["state"], hub.standing, hub.resumes) == ("stopped", answer("stopped"), 0)
        assert await attempt(vms) == hub.attempt == nth(1)
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert hub.named[-1] == nth(1)

    world.run(body)


@pytest.mark.parametrize("action", ["stop", "resume"])
def test_an_action_of_an_attempt_the_record_does_not_know_is_asked_once_more(world: World, action: str) -> None:
    """The daemon ended before it recorded the hub's answer."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping(standing=answer("running" if action == "stop" else "stopped"))
        hub.resumed()
        wire(world, vms, hub)
        left = {} if action == "stop" else {"state": "stopped", "stopped_at": START}
        vm = await recorded(vms, **left)
        if action == "stop":
            assert await vms.stop(vm, reason="credit_exhausted")
        else:
            assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert rows(world) == [KEPT if action == "stop" else ("running", None, PLACEMENT, True)]
        assert (hub.told, hub.named) == ([action] * 2, [None, nth(1)])
        assert await attempt(vms) == nth(hub.resumes) == nth(1 if action == "stop" else 2)

    world.run(body)


def test_a_vm_whose_kept_disk_is_gone_is_replaced_by_a_new_one(world: World) -> None:
    """As a stopped VM of this device after its keep time: the caller gets a new VM."""

    async def body(vms: WorkVms) -> Keeping:
        over = {"state": "ended", "reason": "keep_expired"}
        hub = Keeping(resume=[over])
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        hub.words["stop"] = [over]
        hub.answers = [answer("placed", OTHER), answer("running", OTHER)]
        made = await vms.request(session(), {"cpus": 4})
        assert made["created"] is True
        assert made["workvm_id"] != ID
        return hub

    world.run(body)
    assert set(rows(world)) == {("deleted", "idle", PLACEMENT, False), ("running", None, OTHER, True)}


@pytest.mark.parametrize("status", [400, 404])
def test_a_resume_the_hub_knows_no_placement_for_gets_a_new_vm(world: World, status: int) -> None:
    """The hub refuses the resume and the stop after it: it keeps no disk, so nothing is left to wait for."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping(resume=[HubRefusal(status, "refused")] * 2)
        placed = wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        hub.answers = [answer("placed", OTHER), answer("running", OTHER)]
        made = await vms.request(session(), {"cpus": 4})
        assert made["workvm_id"] != ID
        assert (hub.told, placed.unheard) == (["stop", "resume", "resume"], set())

    world.run(body)
    assert set(rows(world)) == {("deleted", "failed", PLACEMENT, False), ("running", None, OTHER, True)}


def test_a_call_is_told_the_end_of_its_placement_and_never_a_stop(world: World) -> None:
    """The two questions to the hub about one placement (`_state`, `_standing`): of the resume, and of a call without a
    stream. Stopped it did not end; once its target's runner restarted it did, and the next command says so and ends the
    VM."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        placed.ask = hub.start
        vm = await recorded(vms)
        assert await vms.stop(vm, reason="credit_exhausted")
        ended = placed.shell(vm).ended
        assert ended is not None
        assert not await ended()
        assert (placed.over, rows(world)) == ({}, [KEPT])
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        hub.standing = answer("ended", reason="restart")
        vms.deps.shell_for = cast(Any, placed.shell)
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", RUN)
        assert caught.value.message.startswith("The command did not run: the work VM ended on its device")
        assert rows(world) == [("deleted", "failed", PLACEMENT, False)]
        assert (hub.told, hub.cancelled) == (["stop", "resume"], [(PLACEMENT, "stopped")])

    world.run(body)


def test_a_resume_goes_on_while_the_hub_gives_no_word(world: World) -> None:
    """`closed` names no placement: the caller asks on, and has its VM once the hub says that it runs."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        asked = len(hub.asked)
        hub.answers = ["closed", "closed"]
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert (len(hub.asked) - asked, hub.told) == (3, ["stop", "resume"])
        assert rows(world) == [("running", None, PLACEMENT, True)]

    world.run(body)


def test_a_resume_hears_that_its_vm_runs_through_a_hub_rolled_back(world: World) -> None:
    """Review 2 of #4367 at 1b3c5a18: the polls of a resume named the scope past the fallback, so a hub rolled back to
    before `work_start_scope` refused each of them, its word counted as none, and the resume ran into its time
    (`RESUME_SECONDS`) and stopped the VM again. Each poll is sent once more without the scope
    (`service.HubLink.start_request`), so the resume hears at once that its VM runs."""

    async def body(vms: WorkVms) -> Keeping:
        hub = Keeping()
        placed = wire(world, vms, hub)
        placed.names_scope = lambda: True
        vms.deps.start_request = older_hub(hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        asked = len(hub.asked)
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert hub.told == ["stop", "resume"]
        assert [(body["action"], body.get("scope")) for body in hub.asked[asked:]] == [("poll", "task"), ("poll", None)]
        assert rows(world) == [("running", None, PLACEMENT, True)]
        return hub

    world.run(body)


def test_a_lost_disk_whose_end_the_hub_did_not_take_is_no_kept_vm(world: World) -> None:
    """The row still waits for that end, so the call says so and not that the files are kept."""

    async def body(vms: WorkVms) -> None:
        over = {"state": "ended", "reason": "keep_expired"}
        hub = Keeping(resume=[over])
        placed = wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        hub.words["stop"] = [over]

        async def unheard(_placement: str, _reason: str) -> bool:
            return False

        cast(Any, placed)._cancel = unheard
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert (caught.value.message, caught.value.retryable) == (STILL_ENDING, True)
        assert rows(world)[0][0] == "deleting"

    world.run(body)


def test_the_jobs_of_a_stop_that_was_cut_off_are_lost_once_the_vm_is_stopped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop is cancelled while it asks for the jobs; the pass then stops the VM, and the job names that stop."""

    async def body(vms: WorkVms) -> None:
        placed = wire(world, vms, Keeping())
        vm = await recorded(vms)
        await vms.call(None, session(), "workvm_exec", {**RUN, "command": "sleep 600"})
        (job,) = vms.runs

        async def cut_off(*_: Any, **__: Any) -> None:
            raise asyncio.CancelledError

        with monkeypatch.context() as patched:
            patched.setattr(vms, "_settle_runs", cut_off)
            with pytest.raises(asyncio.CancelledError):
                await vms.stop(vm, reason="credit_exhausted")
        assert (rows(world)[0][0], list(vms.runs)) == ("stopping", [job])
        assert await placed.settle(vms) == []
        assert rows(world) == [KEPT]
        assert vms.runs == {}
        assert vms.lost_jobs[job] == manager_module.Ended(ID, vm.task_id, "stopped", "failed")

    world.run(body)


def test_a_call_cancelled_while_its_row_is_written_leaves_the_vm_stopped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        update = records.update

        async def written(db: Any, workvm_id: str, **changes: Any) -> Any:
            found = await update(db, workvm_id, **changes)
            if changes.get("state") == "starting":
                raise asyncio.CancelledError
            return found

        with monkeypatch.context() as patched:
            patched.setattr(records, "update", written)
            with pytest.raises(asyncio.CancelledError):
                await vms.request(session(), {"cpus": 4})
        assert rows(world) == [KEPT]
        assert hub.told == ["stop", "stop"]  # never resumed

    world.run(body)


def test_a_vm_that_went_while_its_resume_waited_is_not_asked_for(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        wire(world, vms, hub)
        vm = await recorded(vms, state="stopped", stopped_at=START)
        assert await vms.delete(vm, reason="released")
        assert await vms._resume(vm, SESSION) is None
        assert (hub.told, hub.cancelled) == ([], [(PLACEMENT, "released")])

    world.run(body)


def test_a_cancelled_call_leaves_its_vm_stopped(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        entered = asyncio.Event()

        async def hang() -> None:
            entered.set()
            await asyncio.Event().wait()

        hub.on_poll = {len(hub.asked) + 1: hang}
        pending = asyncio.create_task(vms.request(session(), {"cpus": 4}))
        await entered.wait()
        assert rows(world)[0][0] == "starting"
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert rows(world) == [KEPT]
        assert hub.told == ["stop", "resume", "stop"]

    world.run(body)


@pytest.mark.parametrize("silence", [HubRefusal(503, "unavailable"), SILENT], ids=["refused", "silent"])
def test_a_stop_the_hub_did_not_hear_is_told_again(world: World, silence: Exception) -> None:
    """By the pass or by the next call; until then nothing runs there and no VM is made anew."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping(stop=[silence] * 3)
        placed = wire(world, vms, hub)
        assert not await vms.stop(await recorded(vms), reason="credit_exhausted")
        assert rows(world) == [("stopping", None, PLACEMENT, True)]
        assert await placed.settle(vms) == []
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert caught.value.message == NOT_THERE
        assert (caught.value.retryable, caught.value.retry_after) == (True, ASK_AGAIN_S)
        assert rows(world) == [("stopping", None, PLACEMENT, True)]
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID
        assert hub.told == ["stop"] * 4 + ["resume"]
        assert hub.cancelled == []

    world.run(body)


@pytest.mark.parametrize(
    ("left", "told"),
    [({"state": "stopping"}, ["stop"]), ({"state": "starting", "stopped_at": START}, ["resume", "stop"])],
    ids=["stop", "resume"],
)
def test_what_a_crash_cut_off_is_stopped_after_the_restart(world: World, left: dict[str, Any], told: list[str]) -> None:
    """The row was written before the hub was asked, so whatever the hub did, the disk is kept and nothing runs."""

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        world.now += timedelta(hours=1)
        await recorded(vms, **left)
        assert await placed.settle(vms) == []
        assert rows(world) == [KEPT]
        assert await stopped_at(vms) == left.get("stopped_at", world.now)
        assert (hub.told, hub.cancelled) == (told, [])

    world.run(body)


@pytest.mark.parametrize(
    "standing",
    [answer("stopped"), "closed", answer("running"), answer("ended", reason="keep_expired")],
    ids=["stopped", "no-word", "runs", "expired"],
)
def test_the_pass_ends_the_placement_of_a_stopped_vm(world: World, standing: Any) -> None:
    """ADR-5782: no VM stays stopped with its disk. The pass needs no word of the hub for that, and waits for none."""
    live_session(world)

    async def body(vms: WorkVms) -> None:
        hub = Keeping(standing=standing)
        placed = wire(world, vms, hub)
        await recorded(vms, state="stopped", stopped_at=START)
        assert await placed.settle(vms) == [ID]
        assert (hub.told, hub.cancelled) == ([], [(PLACEMENT, "stopped")])
        assert rows(world) == [("deleted", "idle", PLACEMENT, False)]

    world.run(body)


def test_the_end_of_a_stopped_vm_the_hub_did_not_hear_is_told_again(world: World) -> None:
    live_session(world)

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        await recorded(vms, state="stopped", stopped_at=START)
        hub.refusal = SILENT
        assert await placed.settle(vms) == []
        assert rows(world) == [("deleting", "idle", PLACEMENT, True)]
        hub.refusal = None
        assert await placed.settle(vms) == [ID]
        assert hub.cancelled == [(PLACEMENT, "stopped")]

    world.run(body)


@pytest.mark.parametrize("by", ["request", "call"])
def test_the_pass_leaves_a_stopped_vm_a_call_starts_again(world: World, by: str) -> None:
    """It waits for the VM's lock, which the pass holds, or has not run yet: it gets its VM with its files."""
    live_session(world)

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        if by == "request":
            with vms._resuming(ID):
                assert not await placed._kept(vms, ID)
        else:
            resuming = asyncio.get_running_loop().create_future()
            vms.resumes.running[ID] = resuming
            assert not await placed._kept(vms, ID)
            del vms.resumes.running[ID]
        assert (rows(world), hub.cancelled) == ([KEPT], [])
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] == ID

    world.run(body)


def test_a_vm_its_target_reported_stopped_ends_with_its_placement(world: World) -> None:
    """After a restart of the target's runner (`placed_target`): it serves no call of before, and no VM is kept stopped
    (ADR-5782), so the source ends the placement and the next call gets a new VM. A command until then is refused at its
    first step, the volume, and may be tried again. Of a job from before nobody says that it did not finish: the VM had
    stopped as an idle one, so it probably had."""
    live_session(world)

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        placed.ask = hub.start
        vm = await recorded(vms)
        await vms.call(None, session(), "workvm_exec", {**RUN, "command": "sleep 600"})
        (job,) = vms.runs
        hub.standing = answer("stopped", reason="restart")
        kit, vms.deps.shell_for = vms.deps.shell_for, cast(Any, placed.shell)
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, session(), "workvm_exec", RUN)
        # no word of the VM, not a broken volume; the device is the one the hub placed it on, by its ID
        where = f"the work VM {ID} on the device {vm.remote_target}"
        assert vm.remote_target is not None
        assert caught.value.message == manager_module.VOLUME_UNANSWERED.format(where=where)
        vms.volumes.opened.discard(ID)
        with pytest.raises(CallFailed) as unread:  # its status says the same, not that the job list was not read
            await vms.call(None, session(), "workvm_status", {})
        assert (unread.value.error, unread.value.message) == ("unavailable", caught.value.message)
        lines = [entry for entry in world.logs if "volume_failed" in entry]
        assert len(lines) == 2
        assert all(f"workvm_id={ID} placement={PLACEMENT} device={vm.remote_target} code=" in line for line in lines)
        assert (rows(world), list(vms.runs)) == ([("running", None, PLACEMENT, True)], [job])
        assert await placed.settle(vms) == [ID]
        assert (rows(world), placed.over) == ([("deleted", "failed", PLACEMENT, False)], {})
        assert (hub.told, hub.cancelled) == ([], [(PLACEMENT, "stopped")])  # its end, and no stop that keeps the disk
        assert vms.runs == {}
        assert vms.lost_jobs[job] == manager_module.Ended(ID, vm.task_id, "deleted", "failed", lost=True)
        assert "It is not known whether the job finished" in vms.lost_jobs[job].message(job)
        vms.deps.shell_for = kit
        hub.answers = [answer("placed", OTHER), answer("running", OTHER)]
        made = await vms.request(session(), {"cpus": 4})
        assert (made["created"], made["workvm_id"] != ID) == (True, True)

    world.run(body)


@pytest.mark.parametrize(
    ("meanwhile", "row"),
    [
        ({"state": "stopped", "stopped_at": START}, KEPT),
        ({"remote_resumed_at": nth(1)}, ("running", None, PLACEMENT, True)),
    ],
    ids=["stopped", "resumed"],
)
def test_a_word_from_before_a_resume_ends_no_vm_that_runs_again(
    world: World, meanwhile: dict[str, Any], row: tuple[Any, ...]
) -> None:
    """The VM was stopped here, or stopped and resumed, while the hub answered the pass: that word ends nothing."""
    live_session(world)

    async def body(vms: WorkVms) -> None:
        hub = Keeping(standing=answer("stopped"))
        placed = wire(world, vms, hub)
        await recorded(vms)

        async def changed() -> None:
            await records.update(vms.deps.db, ID, **meanwhile)

        hub.on_poll = {1: changed}
        assert not await placed.settle(vms)
        assert (rows(world), hub.told, hub.cancelled) == ([row], [], [])

    world.run(body)


@pytest.mark.parametrize("state", ["suspended", "stopped", "failed"])
def test_a_stopped_vm_ends_with_the_session_it_was_made_for(world: World, state: str) -> None:
    """The hub answers `closed` to the ticket of a session that ended, also while other sessions of the task go on, so
    the device looks at the session itself; a suspended one has not ended, and its VM goes as an idle one."""
    live_session(world, state)
    reason, told = ("idle", "stopped") if state == "suspended" else ("session_ended", "session_ended")

    async def body(vms: WorkVms) -> None:
        hub = Keeping(standing="closed")
        placed = wire(world, vms, hub)
        await recorded(vms, state="stopped", stopped_at=START)
        assert await placed.settle(vms) == [ID]
        assert (hub.told, hub.cancelled) == ([], [(PLACEMENT, told)])
        assert rows(world) == [("deleted", reason, PLACEMENT, False)]

    world.run(body)


def test_the_pass_leaves_a_vm_that_changed_while_it_waited(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        hub = Keeping(standing=answer("ended"))
        placed = wire(world, vms, hub)
        await recorded(vms)
        assert not await placed._kept(vms, ID)
        assert hub.told == []

    world.run(body)


@pytest.mark.parametrize("status", [400, 404])
def test_a_hub_that_keeps_no_disk_gets_the_end_of_the_vm(world: World, status: int) -> None:
    """An older hub refuses the unknown body, one that does not hold the placement does not know it: the stop ends the
    VM with its own reason, as before the disk was kept."""

    async def body(vms: WorkVms) -> Keeping:
        hub = Keeping(stop=[HubRefusal(status, "request_invalid")])
        wire(world, vms, hub)
        assert await vms.stop(await recorded(vms), reason="credit_exhausted")
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "credit_exhausted", PLACEMENT, False)]


def test_a_release_of_a_stopped_vm_ends_its_placement(world: World) -> None:
    async def body(vms: WorkVms) -> Keeping:
        hub = Keeping()
        wire(world, vms, hub)
        await vms.stop(await recorded(vms), reason="credit_exhausted")
        await vms.release(session(), {})
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "released")]
    assert rows(world) == [("deleted", "released", PLACEMENT, False)]


def test_the_vm_of_a_test_run_ends_with_its_stop(world: World) -> None:
    """As on this device; one in use stays for an idle end."""

    async def body(vms: WorkVms) -> Keeping:
        hub = Keeping()
        wire(world, vms, hub)
        vm = await recorded(vms, scope="run", session_id=SESSION)
        vms.calls[ID] = 1
        assert not await vms.retire(vm, reason="idle")
        vms.calls[ID] = 0
        assert await vms.stop(vm, reason="credit_exhausted")
        assert not await vms.stop(vm, reason="credit_exhausted")
        return hub

    hub = world.run(body)
    assert (hub.told, hub.cancelled) == ([], [(PLACEMENT, "stopped")])


def test_a_call_that_begins_during_an_idle_end_keeps_the_vm(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        vm = await recorded(vms)

        async def begins() -> None:
            vms.calls[ID] = 1

        undo = before_the_last_look(vms, begins)
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert not await placed._idle(vms, vm)
        undo()
        assert (hub.told, hub.cancelled) == ([], [])
        assert rows(world) == [("running", None, PLACEMENT, True)]

    world.run(body)


def test_an_end_of_a_placed_vm_the_store_cut_off_leaves_it_running(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5782: nothing tells the hub the end that was never confirmed, in this daemon or in the next one."""
    live_session(world)

    async def body(vms: WorkVms) -> None:
        hub = Keeping()
        placed = wire(world, vms, hub)
        vm = await recorded(vms)
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        update = records.update

        async def cut_off(db: Any, workvm_id: str, **changes: Any) -> Any:
            if changes.get("state") == "deleting":
                raise SILENT
            return await update(db, workvm_id, **changes)

        with monkeypatch.context() as patched:
            patched.setattr(records, "update", cut_off)
            with pytest.raises(ConnectionError):
                await placed._idle(vms, vm)
        await vms.call(None, session(), "workvm_exec", {**RUN, "command": "sleep 600"})
        assert await placed.settle(vms) == []
        fresh = WorkVms(vms.deps)
        placed = wire(world, fresh, hub)
        await fresh.reconcile()
        assert not await fresh.sweep()
        assert await placed.settle(fresh) == []
        assert (rows(world), hub.cancelled) == ([("running", None, PLACEMENT, True)], [])

    world.run(body)


def test_a_call_from_before_a_stop_never_repeats_itself_after_the_resume(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`RemoteShell` opens the stream again for a call whose stream broke. After a stop it must not: the command would
    run a second time in the VM that runs again."""

    async def body(vms: WorkVms) -> None:
        placed = wire(world, vms, Keeping())
        vm = await recorded(vms)

        async def linked(_vm: Any) -> Any:
            return SimpleNamespace(opener=lambda: "stream")

        monkeypatch.setattr(placed, "_connect", linked)
        old: Any = await placed.shell(vm).connect()
        assert old.opener() == "stream"
        assert await placed.stop(vm, "idle") == "stopped"
        new: Any = await placed.shell(vm).connect()
        assert new.opener() == "stream"
        with pytest.raises(remote.LinkBroken):
            old.opener()

    world.run(body)


def test_a_word_that_is_no_state_of_a_kept_disk_changes_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        wire(world, vms, Keeping(stop=[{"state": "running", "target": B}]))
        assert not await vms.stop(await recorded(vms), reason="credit_exhausted")
        assert rows(world) == [("stopping", None, PLACEMENT, True)]

    world.run(body)
