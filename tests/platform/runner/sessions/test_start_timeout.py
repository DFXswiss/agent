"""U-RUN-sessions: a session that stays `agent_starting` fails `agent_start_failed` after the deadline (05-runner.md
section 6.1; AUD-01 A-05, decisions/KOR-02.md). Store, start, outbox and the fake guest of the session kit are real."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.model import access, orders
from agent_runner.orgs.book import book_for
from agent_runner.reconcile.engine import Run
from agent_runner.sessions import records, start
from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.service import ATTRIBUTE, SessionService
from agent_runner.sessions.start import Starter, StartFailed
from agent_runner.startguard import counts, reconcile
from agent_runner.startguard.reconcile import AGENT_START_MAX_S, AGENT_START_TIMEOUT_S, STEPS, Watch
from agent_runner.vm import records as vm_records
from tests.platform.runner import decided

from ..reconcile.rig import Rig, standard_world
from .kit import (
    OTHER_VM,
    OWN_ORDERS,
    PLATFORM,
    VM_MISSING,
    Kit,
    deciding,
    desired,
    guest_unreachable,
    kit,
    session_id,
    wire,
)

MODEL_RULE = start.MODEL_GUEST_CHANGES
"""The hub's decision of the models' guest changes, which an older hub does not send."""


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


async def started(env: Any) -> tuple[Kit, SessionService, list[float]]:
    found = await kit(env)
    now = [1000.0]
    found.session_env.clock = lambda: now[0]
    assert (await Starter(found.session_env).start(desired())).started
    # the hub lists the starting session with its access order, and names another VM for it by now: a start set up
    # again provisions that order there
    entry = wire(desired(state="agent_starting", vm=OTHER_VM))
    found.session_env.desired = deciding({"sessions": [entry]})
    found.guest.calls.clear()
    service = SessionService(found.session_env)
    setattr(env.context, ATTRIBUTE, service)
    return found, service, now


async def step(env: Any, *, wait: bool = True) -> None:
    """One run of the step; `wait`: until what it started in the background (a start set up again) has ended."""
    await STEPS[0].run(Run(context=env.context, sync=env.sync, book=book_for(env.context)))
    service = getattr(env.context, ATTRIBUTE, None)
    if wait and isinstance(service, SessionService):
        await service.idle()
    await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))


def test_the_runner_sets_a_start_without_progress_up_again_on_the_vm_the_hub_names(rig: Rig) -> None:
    """HOT-42: a start whose agent makes no progress (here its guest does not even answer its metrics) is set up again
    by the runner itself on the VM the hub names by then - the session stays `agent_starting`, its old guest session
    is stopped -, and is watched there from the start. When it makes no progress there either, the session ends
    `capacity_exhausted`, so the hub creates the next attempt of the task at once (`agent_hub.sessions.retry`): the
    task never fails."""

    async def body(env: Any) -> None:
        found, _service, now = await started(env)
        sid = session_id()
        old = (await found.stored(sid)).vm_id
        await step(env)
        now[0] += AGENT_START_TIMEOUT_S - 1
        await step(env)
        assert (await found.stored(sid)).state == "agent_starting"
        now[0] += 1
        await step(env)
        moved = await found.stored(sid)
        assert (moved.state, moved.vm_id != old) == ("agent_starting", True)
        assert found.vms.calls[-1] == {"session_id": sid, "vm": OTHER_VM.id}
        assert ("control", (sid, "stop")) in found.guest.calls
        assert [name for name, _ in found.guest.calls].count("create_session") == 1
        assert f"runner.session agent_start_timeout session_id={sid} waited_s=120 next=restart" in found.lines
        assert f"runner.session start_restarted session_id={sid} from_vm={old} vm_id={moved.vm_id}" in found.lines
        assert ("failed", "capacity_exhausted") not in await found.transitions()
        await step(env)  # watched again from now on
        now[0] += AGENT_START_TIMEOUT_S
        await step(env)
        assert (await found.transitions())[-1] == ("failed", "capacity_exhausted")
        assert ("control", (sid, "stop")) in found.guest.calls
        assert f"runner.session agent_start_timeout session_id={sid} waited_s=120 reason=capacity_exhausted" in (
            found.lines
        )
        assert counts.timeouts(env.context) == 2
        assert reconcile._seen(env.context) == {}
        await step(env)  # an ended session is forgotten
        for _ in range(2):  # stops in the background share one task set
            reconcile._stop_later(env.context, found.session_env, sid)
        await step(env)
        assert getattr(env.context, reconcile.STOPS) == set()

    run(rig, body)


def test_progress_a_running_task_or_no_service_reset_the_count(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await step(env)  # no session service yet
        found, service, now = await started(env)
        sid = session_id()
        await step(env)
        assert sid in reconcile._seen(env.context)
        busy: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        service.tasks[sid] = asyncio.ensure_future(busy)  # its start or stop runs
        await step(env, wait=False)
        assert reconcile._seen(env.context) == {}
        del service.tasks[sid]
        busy.cancel()
        now[0] += 10 * AGENT_START_TIMEOUT_S
        await step(env)  # seen again: the count starts now
        assert (await found.stored(sid)).state == "agent_starting"
        async with env.pool.connection() as conn:  # ended meanwhile by the journal: nothing more to do
            await conn.execute("UPDATE runner.session SET state = 'failed' WHERE id = %s", (sid,))
        reconcile._seen(env.context)[sid] = Watch(0.0, 0.0)
        await step(env)
        assert reconcile._seen(env.context) == {}
        setattr(env.context, reconcile.SEEN, {})
        assert reconcile._seen(env.context) == {}

    run(rig, body)


def test_an_agent_that_makes_progress_keeps_its_start(rig: Rig) -> None:
    """HOT-42, one workgroup VM on 1 December: agents there needed 130-1229 s to `tools_ready`; the first session got
    there only after it had been failed. A start whose sandbox keeps using CPU goes on; one that stops making
    progress, or that takes longer than `AGENT_START_MAX_S`, gets the next attempt."""

    async def body(env: Any) -> None:
        found, _service, now = await started(env)
        sid = session_id()
        reconcile._restarted(env.context).add(sid)  # set up again once already: the next timeout ends it
        found.guest.cpu_usec = {sid: 4_000_000}
        await step(env)
        for used in (4_000_000, 9_000_000):  # the first look sees CPU time, the second sees it grow
            now[0] += AGENT_START_TIMEOUT_S
            found.guest.cpu_usec = {session_id(9): 1, sid: used}  # another session of the VM is reported first
            await step(env)
            assert (await found.stored(sid)).state == "agent_starting"
        assert [line for line in found.lines if "agent_start_slow" in line] == [
            f"runner.session agent_start_slow session_id={sid} waited_s=120 cpu_ms=4000",
            f"runner.session agent_start_slow session_id={sid} waited_s=240 cpu_ms=9000",
        ]
        now[0] += AGENT_START_TIMEOUT_S  # no more CPU time: stuck
        await step(env)
        assert (await found.transitions())[-1] == ("failed", "capacity_exhausted")
        assert any("waited_s=360 reason=capacity_exhausted" in line for line in found.lines)

    run(rig, body)


def test_even_a_progressing_start_ends_after_the_longest_start(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, _service, now = await started(env)
        sid = session_id()
        await step(env)
        reconcile._restarted(env.context).add(sid)
        reconcile._seen(env.context)[sid] = Watch(now[0] - AGENT_START_MAX_S, now[0] - AGENT_START_TIMEOUT_S, 1)
        found.guest.cpu_usec = {sid: 10**9}
        await step(env)
        assert (await found.transitions())[-1] == ("failed", "capacity_exhausted")

    run(rig, body)


def test_a_stalled_subagent_is_set_up_again_on_another_vm_then_fails(rig: Rig) -> None:
    """ADR-364 addendum 1, point 7: a new subagent may run on another VM than its parent, so its stalled start is set up
    again on the VM the hub names, like a main session's; when that start makes no progress either it ends
    `capacity_exhausted` like one too, and the hub decides on the next attempt (`agent_hub.sessions.child_retry`)."""

    async def body(env: Any) -> None:
        found, _service, now = await started(env)
        child = session_id(2)
        report = await Starter(found.session_env).start(desired(2, depth=1, parent_session_id=session_id()))
        assert report.started
        setattr(env.context, reconcile.CONTROLLER, SimpleNamespace(specs={child: object()}))  # its request is kept
        # and so is the order its registration answer named: the hub does not list the child yet (ADR-818 section 5)
        orders.remember(found.session_env.context, child, PLATFORM)
        orders.remember_vm(found.session_env.context, child, OTHER_VM)  # as its VM (`child_vm`)
        old = (await found.stored(child)).vm_id
        reconcile._restarted(env.context).add(session_id())  # the main session is not the subject here
        await step(env)
        now[0] += AGENT_START_TIMEOUT_S
        found.guest.cpu_usec = {}  # the guest answers, but does not report the session: no progress
        await step(env)
        moved = await found.stored(child)
        assert (moved.state, moved.vm_id != old) == ("agent_starting", True)
        assert f"runner.session start_restarted session_id={child} from_vm={old} vm_id={moved.vm_id}" in found.lines
        await step(env)  # watched again from now on
        now[0] += AGENT_START_TIMEOUT_S
        await step(env)
        assert (await found.transitions(child))[-1] == ("failed", "capacity_exhausted")

    run(rig, body)


def test_a_child_whose_restart_cannot_be_set_up_ends_with_the_reason(rig: Rig) -> None:
    """The named VM cannot be had: the child ends with that fact, which the hub decides on. A child whose request the
    subagent area no longer keeps (after a daemon restart) is not set up again at all - no VM is booked or cloned for
    a start that cannot be completed."""

    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        first, second = session_id(2), session_id(3)
        for number in (2, 3):
            assert (
                await Starter(found.session_env).start(desired(number, depth=1, parent_session_id=session_id()))
            ).started
        calls = len(found.vms.calls)
        await reconcile._start_again(env.context, service, await found.stored(first))  # no subagent area: no request
        assert len(found.vms.calls) == calls
        assert f"runner.session start_restart_failed session_id={first} code=subagent_not_requested" in found.lines
        assert (await found.transitions(first))[-1] == ("failed", "agent_start_failed")
        setattr(env.context, reconcile.CONTROLLER, SimpleNamespace(specs={second: object()}))
        found.vms.error = RunnerError("capacity_exhausted", "golden")
        await reconcile._start_again(env.context, service, await found.stored(second))
        assert (await found.transitions(second))[-1] == ("failed", "capacity_exhausted")

    run(rig, body)


def test_a_start_set_up_again_without_a_named_vm_is_refused(rig: Rig) -> None:
    """Rule E-110: no VM of the device stands in for the decision the hub left out; one attempt, one failure."""

    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        sid = session_id()
        entry = {**wire(desired(state="agent_starting")), "vm": None}
        found.session_env.desired = deciding({"sessions": [entry]})
        found.vms.calls.clear()
        await reconcile._start_again(env.context, service, await found.stored(sid))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        assert found.vms.calls == [{"session_id": sid, "vm": None}]
        assert "create_session" not in found.guest.names()
        assert (await found.transitions())[-1] == ("failed", "vm_start_failed")
        statuses = [item for header, item in await found.pushed_events() if header["kind"] == "session.status"]
        assert statuses[-1]["details"] == VM_MISSING

    run(rig, body)


def test_a_start_whose_hub_names_the_same_vm_again_is_not_moved_elsewhere(rig: Rig) -> None:
    """The start hung on exactly this VM: the device takes no other one, and the hub makes the next attempt."""

    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        sid = session_id()
        found.session_env.desired = deciding({"sessions": [wire(desired(state="agent_starting"))]})
        found.vms.calls.clear()
        await reconcile._start_again(env.context, service, await found.stored(sid))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        assert found.vms.calls == []
        assert f"runner.session start_restart_failed session_id={sid} code=vm_unchanged" in found.lines
        assert (await found.transitions())[-1] == ("failed", "capacity_exhausted")

    run(rig, body)


def test_a_start_that_cannot_be_set_up_elsewhere_gets_the_hubs_next_attempt(rig: Rig) -> None:
    """The named VM cannot be had: the start ends `capacity_exhausted`, so the hub makes the next attempt."""

    async def body(env: Any) -> None:
        found, _service, now = await started(env)
        sid = session_id()
        await step(env)
        found.vms.error = RunnerError("capacity_exhausted", "memory")
        calls = len(found.vms.calls)
        now[0] += AGENT_START_TIMEOUT_S
        await step(env)
        assert (await found.transitions())[-1] == ("failed", "capacity_exhausted")
        assert len(found.vms.calls) == calls + 1
        assert f"runner.session agent_start_timeout session_id={sid} reason=capacity_exhausted" in found.lines

    run(rig, body)


def test_a_start_set_up_again_is_left_alone_when_the_journal_moved_it_on(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        sid = session_id()
        session = await found.stored(sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (sid,))
        await reconcile._start_again(env.context, service, session)
        assert not [name for name, _ in found.guest.calls if name in ("create_session", "control")]
        assert (await found.stored(sid)).vm_id == session.vm_id
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.session WHERE id = %s", (sid,))
        await reconcile._start_again(env.context, service, session)  # gone: nothing either
        assert not [name for name, _ in found.guest.calls if name in ("create_session", "control")]

    run(rig, body)


def test_the_amenders_of_a_start_set_up_again_see_the_new_vm(rig: Rig) -> None:
    """The record names the old VM until the journal moves the session on; the request amenders of the start set up
    again must see the VM the request goes to - the skills' guest gate asks that VM's guest (ADR-433 section 4)."""

    async def body(env: Any) -> None:
        found, _service, _now = await started(env)
        sid = session_id()
        session = await found.stored(sid)
        seen: list[str | None] = []

        async def amend(_context: Any, amended: records.LocalSession, _request: dict[str, Any]) -> None:
            seen.append(amended.vm_id)

        found.session_env.amenders.append(RequestAmender("test.vm", amend))
        assert await Starter(found.session_env).restart(session, desired(vm=OTHER_VM))
        assert len(seen) == 1
        assert seen[0] != session.vm_id
        assert f"runner.session start_restarted session_id={sid} from_vm={session.vm_id} vm_id={seen[0]}" in found.lines

    run(rig, body)


def test_a_start_set_up_again_that_fails_its_skills_ends_with_that_reason(rig: Rig) -> None:
    """ADR-433 section 5: a skill source that cannot be used is no case for the hub's next attempt - the start set up
    again ends `skills_unavailable`, not `capacity_exhausted`; another failed step still ends `capacity_exhausted`."""

    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        sid = session_id()

        async def amend(_context: Any, _session: records.LocalSession, _request: dict[str, Any]) -> None:
            raise StartFailed("skills_unavailable")

        found.session_env.amenders.append(RequestAmender("test.skills", amend))
        await reconcile._start_again(env.context, service, await found.stored(sid))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        assert (await found.transitions())[-1] == ("failed", "skills_unavailable")
        assert f"runner.session start_restart_failed session_id={sid} code=skills_unavailable" in found.lines

    run(rig, body)


def test_a_start_set_up_again_on_a_golden_that_does_not_know_its_model_ends_visibly(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """decisions/CLI-355.md decision 9, amendment: a required model the new VM's golden does not know
    (`start.known_model`) ends the start set up again with `agent_start_failed` and the detail `model_guest_change`
    in its `session.status` event - never `capacity_exhausted`, which would have the hub place another attempt."""

    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        sid = session_id()

        async def unknown(_env: Any, _desired: Any, _choice: Any, _vm_id: str | None) -> Any:
            raise start._unknown_model("claude-opus-5-6", "CLI-355-default-models")

        monkeypatch.setattr(start, "known_model", unknown)
        await reconcile._start_again(env.context, service, await found.stored(sid))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        assert (await found.transitions())[-1] == ("failed", "agent_start_failed")
        assert f"runner.session start_restart_failed session_id={sid} code=agent_start_failed" in found.lines
        statuses = [item for header, item in await found.pushed_events() if header["kind"] == "session.status"]
        assert statuses[-1]["reason"] == "agent_start_failed"
        assert statuses[-1]["details"]["model_guest_change"] == "CLI-355-default-models"
        assert statuses[-1]["details"]["step"] == "model"

    run(rig, body)


def test_a_child_set_up_again_without_the_hubs_rule_of_the_models_ends_with_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review of #2229, L2: a new subagent of the first program on its owner's API key is set up again while
    the device holds the hub's decisions without `model_guest_changes` - a real missing decision, read by the real
    `known_model`. `Starter.restart` raises that failure of the step `model` like `FINAL_REASONS`, so the child ends
    `agent_start_failed`, its `session.status` event carries the details that name the missing decision, and its
    parent learns the failed outcome."""

    async def opened(_env: Any, _owner: str, _kind: str) -> access.Opened:
        return access.Opened("test-own-key-not-real", 1)

    monkeypatch.setattr(access, "owner_opened", opened)

    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        child = session_id(2)
        wanted = desired(2, depth=1, parent_session_id=session_id(), model_access_pref="api_key")
        assert (await Starter(found.session_env).start(wanted)).started, found.lines
        setattr(env.context, reconcile.CONTROLLER, SimpleNamespace(specs={child: object()}))  # its request is kept
        orders.remember(found.session_env.context, child, OWN_ORDERS["api_key"])  # the order its registration named
        orders.remember_vm(found.session_env.context, child, OTHER_VM)
        decided.install(base={name: value for name, value in decided.PLATFORM.items() if name != MODEL_RULE})
        await reconcile._start_again(env.context, service, await found.stored(child))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        assert (await found.transitions(child))[-1] == ("failed", "agent_start_failed")
        assert f"runner.session start_restart_failed session_id={child} code=agent_start_failed" in found.lines
        statuses = [
            item
            for header, item in await found.pushed_events()
            if header["kind"] == "session.status" and header["session"] == child
        ]
        assert (statuses[-1]["details"]["step"], statuses[-1]["details"]["decision_missing"]) == ("model", MODEL_RULE)

    run(rig, body)


def test_a_start_set_up_again_stores_the_access_it_resolved_before_its_guest_session(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3: a start set up again resolves - and claims - its access anew; the record names that access
    before the guest session on the new VM exists, so the next transition from the journal (which may close a claim at
    the hub) names the access the session runs on. A claim the hub did not answer ends the session
    `model_access_unavailable`, as at a first start - not the hub's next attempt on a guess."""

    async def body(env: Any) -> None:
        found, service, _now = await started(env)
        sid = session_id()
        real = Starter._model

        async def other_model(self: Starter, wanted: Any) -> Any:
            choice, credential = await real(self, wanted)
            return replace(choice, model_id="other/model-2"), credential

        monkeypatch.setattr(Starter, "_model", other_model)
        seen: list[str | None] = []
        original = found.guest.create_session

        async def create(request: Any) -> Any:
            seen.append((await found.stored(sid)).model_id)
            return await original(request)

        found.guest.create_session = create  # type: ignore[method-assign]
        assert await Starter(found.session_env).restart(await found.stored(sid), desired(vm=OTHER_VM))
        assert seen == ["other/model-2"]

        async def unanswered(self: Starter, wanted: Any) -> Any:
            raise StartFailed(access.CLAIM_UNANSWERED)

        monkeypatch.setattr(Starter, "_model", unanswered)
        # the hub names another VM again, else nothing is set up again
        found.session_env.desired = deciding({"sessions": [wire(desired(state="agent_starting"))]})
        await reconcile._start_again(env.context, service, await found.stored(sid))
        await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
        assert (await found.transitions())[-1] == ("failed", "model_access_unavailable")
        assert f"runner.session start_restart_failed session_id={sid} code=claim_unanswered" in found.lines

    run(rig, body)


def test_what_the_runner_cannot_set_up_again(rig: Rig) -> None:
    """The VM its start hung on, a guest that is not ready and a request amender that refuses (a child the subagent area
    no longer knows): `Starter.restart` answers False and says why."""

    async def body(env: Any) -> None:
        found, _service, _now = await started(env)
        sid = session_id()
        session = await found.stored(sid)
        starter = Starter(found.session_env)
        assert not await starter.restart(session, desired())
        assert f"runner.session start_restart_failed session_id={sid} code=vm_unchanged" in found.lines
        found.guest.fail["health"] = guest_unreachable()
        assert not await starter.restart(session, desired(vm=OTHER_VM))
        assert f"runner.session start_restart_failed session_id={sid} code=guest_unreachable" in found.lines
        del found.guest.fail["health"]

        class Refusing:
            async def amend(self, _context: Any, _session: Any, _request: Any) -> None:
                raise RunnerError("subagent_not_requested")

        found.session_env.amenders.append(Refusing())  # type: ignore[arg-type]
        assert not await starter.restart(await found.stored(sid), desired())
        assert f"runner.session start_restart_failed session_id={sid} code=subagent_not_requested" in found.lines

    run(rig, body)


def test_the_cpu_time_of_a_session_that_cannot_be_read() -> None:
    async def no_row(_db: Any, _vm_id: str) -> None:
        return None

    session = SimpleNamespace(id="s", vm_id=None)
    env = SimpleNamespace(db=None, client=None)
    assert asyncio.run(reconcile.cpu_usec(env, session)) is None  # type: ignore[arg-type]
    session.vm_id = "vm-gone"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(vm_records, "get", no_row)
        assert asyncio.run(reconcile.cpu_usec(env, session)) is None  # type: ignore[arg-type]


def test_the_counter_ignores_a_foreign_value() -> None:
    context = SimpleNamespace(**{counts.ATTRIBUTE: "x"})
    assert counts.timeouts(context) == 0
    counts.count(context)
    assert counts.timeouts(context) == 1


def test_a_session_the_journal_moved_on_between_the_reads_is_not_failed(rig: Rig, monkeypatch: Any) -> None:
    async def body(env: Any) -> None:
        found, _service, now = await started(env)
        sid = session_id()
        reconcile._restarted(env.context).add(sid)  # its end, decided under the row lock, is the subject
        await step(env)
        now[0] += AGENT_START_TIMEOUT_S
        listed = records.listed

        snapshot: list[Any] = []

        async def stale(conn: Any) -> Any:
            if not snapshot:
                snapshot.extend(await listed(conn))  # read as `agent_starting` ...
                async with env.pool.connection() as other:  # ... then the journal makes it `working`
                    await other.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (sid,))
            return snapshot

        monkeypatch.setattr(records, "listed", stale)
        await step(env)
        assert (await found.stored(sid)).state == "working"
        assert "agent_start_timeout" not in "\n".join(found.lines)
        assert ("control", (sid, "stop")) not in found.guest.calls
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.session WHERE id = %s", (sid,))
        reconcile._seen(env.context)[sid] = Watch(0.0, 0.0)
        await step(env)  # a session that vanished is not failed either
        assert "agent_start_timeout" not in "\n".join(found.lines)

    run(rig, body)
