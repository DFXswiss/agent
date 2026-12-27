"""The release of a main session for a move and the cut of a waiting turn (ADR-631 sections 3 and 6, implementation
step 2; `agent_runner.prompts.release`).

Every test runs the real decision over the real prompt delivery (`Deliverer`), the real subagent turns (`Turns`), the
real work VMs (`WorkVms` over the fake Lima of the work VM kit, in the rig's store), the real calls (`Calls`) and the
real session stop against the fake guest; the hub is the rig's contract-checking fake.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import itertools
import json
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.contexts import leaving
from agent_runner.guestlink.client import JournalRecord
from agent_runner.operations import journal as op_journal
from agent_runner.operations import records as op_records
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.prompts import release
from agent_runner.prompts.release import BUSY, CUTTING, RELEASING, Releaser, Request, Seen, parse_requests
from agent_runner.reconcile.wire import ResponseInvalid
from agent_runner.sessions import moving, records
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.stop import stop_session
from agent_runner.subagents import instructions
from agent_runner.subagents.turns import Turns, continued, kept_parents
from agent_runner.terminal import attached
from agent_runner.terminal.requests import PANE_STATES
from agent_runner.workvm import browser_records as browser_rows
from agent_runner.workvm import manager
from agent_runner.workvm import records as vm_records
from agent_runner.workvm.browser import Browsers, BrowserSettings
from agent_runner.workvm.journal import Calls
from agent_runner.workvm.manager import WorkVms
from tests.platform.contracts.harness import CONTRACTS

from ..reconcile.rig import Env, Rig
from ..sessions.kit import ORG, OWNER, TASK, WG, session_id
from ..workvm.kit import PAGE_URL, FakeLima, Job, World, browser_answer
from .kit import PKit, PromptGuest, add_prompt, pull, run, setup

OTHER_TASK = "01930004-0000-7000-8000-000000000002"
MAIN = session_id(1)
CHILD = session_id(2)
OTHER = session_id(3)
ASKED = "2026-12-05T10:00:00.000Z"
"""`requested_at` of the requests of these tests (the identity of a request)."""
SEQS = itertools.count(900)
"""Journal sequence numbers of the records these tests hand to the journal handlers."""


@dataclass
class ReleaseGuest(PromptGuest):
    answered: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def answer_pending(self, pending_id: str, answer: dict[str, Any]) -> None:
        self._call("answer_pending", (pending_id, answer))
        self.answered.append((pending_id, dict(answer)))


@dataclass
class R:
    env: Env
    pk: PKit
    vms: WorkVms
    world: World
    turns: Turns
    calls: Calls
    releaser: Releaser
    polled: asyncio.Event | None = None

    @property
    def moves(self) -> moving.Moves:
        return moving.moves_of(self.env.context)

    @property
    def guest(self) -> ReleaseGuest:
        assert isinstance(self.pk.guest, ReleaseGuest)
        return self.pk.guest

    async def local_session(self, sid: str = MAIN) -> records.LocalSession:
        return await self.pk.session(sid)

    async def child(self, sid: str = CHILD, state: str = "idle", *, task: str = TASK, parent: str = MAIN) -> str:
        row = await self.pk.vm()
        async with self.env.pool.connection() as conn, conn.transaction():
            await records.insert(
                conn,
                session_id=sid,
                task_id=task,
                org_id=ORG,
                wg_id=WG,
                parent_id=parent,
                depth=1,
                owner_id=OWNER,
                created_at=datetime(2026, 11, 21, 12, 0, tzinfo=UTC),
            )
            await records.update(conn, sid, state=state, vm_id=row.id)
        return sid

    async def sql(self, query: str, *params: Any) -> None:
        async with self.env.pool.connection() as conn:
            await conn.execute(query, params)

    async def answers(self) -> list[tuple[str, str]]:
        return [(body["session_id"], body["outcome"]) for body in await self.pk.kit.of_kind(release.ITEM)]

    def why(self) -> list[str]:
        return [line.split(" why=")[1] for line in self.pk.lines if " outcome=busy why=" in line]

    async def ask(
        self, sid: str = MAIN, *, cut: bool = False, prompt: str | None = None, within: int = 60, at: str = ASKED
    ) -> None:
        body: dict[str, Any] = {"reason": "device_short", "within_s": within, "cut": cut, "requested_at": at}
        if prompt is not None:
            body["prompt_event_id"] = prompt
        await self.releaser.apply({"capacity_move": {"api": 1}, "sessions": [{"session_id": sid, "release": body}]})

    async def occupy(self) -> None:
        """The device's only slot is held by a working session of another task."""
        await self.sql(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
            " VALUES (%s, %s, %s, %s, 'working', 0, now())",
            OTHER,
            OTHER_TASK,
            ORG,
            WG,
        )
        other = await self.pk.session(OTHER)
        await self.vms.request(other, {"cpus": 4})

    async def waiting_request(self, sid: str = MAIN, operation: str | None = None) -> asyncio.Future[Any]:
        """A `workvm.request` of the session that waits in the queue (every later poll blocks until a wake); with
        `operation` its executor runs for that operation (`manager.for_operation`: the queue request names it)."""
        polled = asyncio.Event()

        async def hold(_seconds: float) -> None:
            polled.set()
            await asyncio.Event().wait()

        self.vms.deps.sleep = hold
        local = await self.local_session(sid)
        with manager.for_operation(operation) if operation is not None else contextlib.nullcontext():
            waiting = asyncio.ensure_future(self.vms.request(local, {"cpus": 4}))
        await asyncio.wait_for(polled.wait(), 5)
        return waiting

    async def turn(self, sid: str = MAIN, seq: int = 1) -> str:
        """The session works on the turn a routed queue prompt started (the guest accepted it)."""
        event_id = add_prompt(self.env, seq, f"p{seq}")
        await pull(self.env)
        await self.pk.route(sid, seq, event_id)
        await self.pk.journal(sid, state="prompt_accepted", prompt_id=event_id)
        return event_id


async def rig_up(env: Env, tmp: Path, *, state: str = "idle", slots: int = 1) -> R:
    pk = await setup(env, guest=ReleaseGuest())
    pk.kit.session_env.wall = time.time  # the store's clock and the runner's are the same host's
    world = World(dsn="", tmp=tmp)
    world.settings = world.settings.__class__(**{**world.settings.__dict__, "slots": slots, "queue_seconds": 600})
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'ready', now())"
            " ON CONFLICT DO NOTHING",
            (world.image,),
        )
    vms = WorkVms(replace(world.deps(env.pool), moves=moving.moves_of(env.context)))  # the daemon's one registry
    turns = Turns(SimpleNamespace(env=pk.kit.session_env))
    calls = Calls(vms)
    releaser = Releaser(pk.kit.session_env, deliverer=pk.deliverer, turns=turns, workvms=vms, calls=calls)
    await pk.add_session(1, state)
    return R(env=env, pk=pk, vms=vms, world=world, turns=turns, calls=calls, releaser=releaser)


def go(rig: Rig, tmp_path: Path, body: Any, *, state: str = "idle", slots: int = 1) -> None:
    async def main(env: Env) -> None:
        r = await rig_up(env, tmp_path, state=state, slots=slots)
        try:
            await body(r)
        finally:
            await r.releaser.settle()
            for task in list(r.calls.tasks):
                await asyncio.wait_for(task, 5)

    run(rig, main)


# -- the request ---------------------------------------------------------------------------------------------------


def test_requests_are_read_only_from_a_hub_that_sends_capacity_move() -> None:
    """An older hub (no `capacity_move`) gets nothing new, whatever its sessions carry; a well-formed request is read
    with its prompt for a cut; a malformed one fails the step (`prompt_event_id` goes with `cut` only, the reason is
    closed, `within_s` 1-3600, no other key)."""
    sid, prompt = str(uuid.UUID(int=1)), str(uuid.UUID(int=2))
    plain = {"reason": "device_short", "within_s": 60, "cut": False, "requested_at": ASKED}
    cut = {"reason": "device_short", "within_s": 60, "cut": True, "prompt_event_id": prompt, "requested_at": ASKED}
    assert parse_requests({"sessions": [{"session_id": sid, "release": plain}]}) == []
    sessions = [{"session_id": sid, "release": plain}, {"session_id": prompt}, {"session_id": prompt, "release": cut}]
    assert parse_requests({"capacity_move": {"api": 1}, "sessions": sessions}) == [
        Request(sid, "device_short", 60, False, None, ASKED),
        Request(prompt, "device_short", 60, True, prompt, ASKED),
    ]
    # ADR-953: a hub that sends only `queue_move` (the move of a task whose work VM start had waited longer than 600 s
    # in the queue) is read the same way
    assert parse_requests({"queue_move": {"api": 1}, "sessions": sessions}) == parse_requests(
        {"capacity_move": {"api": 1}, "sessions": sessions}
    )
    assert release.answers({"queue_move": {"api": 1}})
    assert not release.answers({"queue_move": None})
    for wrong in (
        {**plain, "prompt_event_id": prompt},
        {**plain, "cut": True},
        {**plain, "reason": "device_failed"},
        {**plain, "within_s": 0},
        {**plain, "within_s": 3601},
        {**plain, "within_s": True},
        {**plain, "cut": 1},
        {**plain, "target": sid},
        {key: value for key, value in plain.items() if key != "requested_at"},
        {**plain, "requested_at": "2026-12-05"},
        {**plain, "requested_at": 7},
    ):
        with pytest.raises(ResponseInvalid):
            parse_requests({"capacity_move": {"api": 1}, "sessions": [{"session_id": sid, "release": wrong}]})


# -- between turns -------------------------------------------------------------------------------------------------


def test_an_idle_main_session_is_released_once_and_ends_stopped_with_device_short(rig: Rig, tmp_path: Path) -> None:
    """`releasing`: the main session goes `stopping` with `device_short` and its sessions get the leaving mark before
    the item is written; then it ends `stopped` with `device_short` through the guest's stop. The request is answered
    once, also when the hub lists it again; the marks go when the sessions ended."""

    async def body(r: R) -> None:
        await r.child(state="idle")
        r.moves.refuse(await insert_operation(r, "github.comment", "received"))  # refused by a gate: not open work
        await r.ask()
        assert await r.answers() == [(MAIN, RELEASING)]
        assert r.moves.leaving == {MAIN: TASK, CHILD: TASK}
        await r.releaser.settle()
        assert await r.pk.kit.transitions(MAIN) == [("stopping", "device_short"), ("stopped", "device_short")]
        assert ("control", (MAIN, "stop")) in r.guest.calls
        # a release names no prompt: neither its answer nor its `stopping` nor its end
        assert "prompt_event_id" not in (await r.pk.kit.of_kind(release.ITEM))[0]
        for moved in [b for b in await r.pk.kit.of_kind("session_transition") if b["session_id"] == MAIN][-2:]:
            assert "cut" not in moved
            assert "prompt_event_id" not in moved
        await r.ask()
        assert await r.answers() == [(MAIN, RELEASING)]
        await r.pk.set_state(CHILD, "stopped")
        await r.releaser.apply({"capacity_move": {"api": 1}, "sessions": []})
        assert r.moves.leaving == {}
        assert r.releaser.answered == set()

    go(rig, tmp_path, body)


@pytest.mark.parametrize("cut", [False, True])
@pytest.mark.parametrize("why", ["workspace_incomplete", "late", None])
def test_a_move_never_costs_files_git_does_not_hold(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: bool, why: str | None
) -> None:
    """A checkpoint holds no workspace (ADR-072 addendum 2026-12-12). A release and a cut wait for what the session's
    checkpoint says, beside the reconcile step: the step ends at once and no gate or lock is held meanwhile. Files git
    does not hold, or no checkpoint in time, answer `busy` and the session stays as it was; a complete checkpoint lets
    the move go on. One request is asked and answered once."""

    async def body(r: R) -> None:
        told, asked = asyncio.Event(), []

        async def saved(session: records.LocalSession, *, fresh: bool) -> str | None:
            asked.append((session.id, fresh))
            await told.wait()
            return why

        r.releaser.saved = saved
        if why == "late":
            monkeypatch.setattr(release, "SAVE_S", 0.05)
        prompt = waiting = None
        if cut:
            await r.occupy()
            prompt = await r.turn()
            waiting = await r.waiting_request()
        state = (await r.local_session()).state
        await r.ask(cut=cut, prompt=prompt)
        await r.ask(cut=cut, prompt=prompt)  # the next step, while the checkpoint is still taken
        await asyncio.sleep(0)
        assert asked == [(MAIN, cut)]
        assert await r.answers() == []
        assert r.moves.gated == set()
        assert not r.pk.deliverer.lock(MAIN).locked()
        if why != "late":
            told.set()
        await r.releaser.settle()
        await r.ask(cut=cut, prompt=prompt)
        assert len(asked) == 1
        if why is None:
            assert await r.answers() == [(MAIN, CUTTING if cut else RELEASING)]
            assert (await r.local_session()).state in ("stopping", "stopped")
        else:
            assert await r.answers() == [(MAIN, BUSY)]
            assert r.why() == ["checkpoint_due" if why == "late" else why]
            assert (await r.local_session()).state == state
            assert r.moves.leaving == {}
            assert r.moves.gated == set()
        if waiting is not None:
            waiting.cancel()
            with contextlib.suppress(asyncio.CancelledError, OperationFailed):
                await waiting

    go(rig, tmp_path, body)


@pytest.mark.parametrize("cut", [False, True])
def test_the_checkpoint_is_looked_at_again_under_the_locks(rig: Rig, tmp_path: Path, cut: bool) -> None:
    """Review 2 of #2948: a turn that ends between the checkpoint and the locks leaves files no checkpoint knows.
    `kept` is asked once every lock of the decision is held, without a new checkpoint; what it names keeps the session
    as it was (`busy`), and the gate of a cut opens again."""

    async def body(r: R) -> None:
        saves, looks = [], []

        async def saved(session: records.LocalSession, *, fresh: bool) -> str | None:
            saves.append((session.id, fresh))
            return None

        async def kept(session: records.LocalSession) -> str | None:
            looks.append((session.id, r.pk.deliverer.lock(MAIN).locked()))
            return "checkpoint_due"

        r.releaser.saved, r.releaser.kept = saved, kept
        prompt = waiting = None
        if cut:
            await r.occupy()
            prompt = await r.turn()
            waiting = await r.waiting_request()
        state = (await r.local_session()).state
        await r.ask(cut=cut, prompt=prompt)
        await r.releaser.settle()
        assert (saves, looks) == ([(MAIN, cut)], [(MAIN, True)])
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["checkpoint_due"])
        assert (await r.local_session()).state == state
        assert (r.moves.leaving, r.moves.gated) == ({}, set())
        if waiting is not None:
            assert not waiting.done()
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


@pytest.mark.parametrize("worked", ["before", "under_the_locks", "never"])
def test_a_subagent_that_worked_here_keeps_its_files_and_the_task(rig: Rig, tmp_path: Path, worked: str) -> None:
    """Review 2 of #2948: the end of the main session ends its subagents, and no checkpoint holds a subagent's files or
    conversation. One that worked on this device and has not ended keeps the task (`subagent_files`): before any
    checkpoint is taken, and also when its turn came and went before the locks. One that never worked, or that ended,
    keeps nothing."""

    async def body(r: R) -> None:
        saves = []

        async def works() -> None:
            await r.sql("UPDATE runner.session SET prompt_turn = 1 WHERE id = %s", CHILD)  # `subagents.session_state`

        async def saved(session: records.LocalSession, *, fresh: bool) -> str | None:
            saves.append(session.id)
            if worked == "under_the_locks":
                await works()
            return None

        r.releaser.saved = saved
        await r.child(state="idle")
        if worked == "before":
            await works()
        await r.ask()
        await r.releaser.settle()
        assert saves == ([] if worked == "before" else [MAIN])
        if worked == "never":
            assert await r.answers() == [(MAIN, RELEASING)]
            return
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["subagent_files"])
        assert (await r.local_session()).state == "idle"
        await r.pk.set_state(CHILD, "stopped")
        await r.ask(at="2026-12-05T10:05:00.000Z")
        await r.releaser.settle()
        assert (await r.answers())[-1] == (MAIN, RELEASING)

    go(rig, tmp_path, body)


def test_a_failed_look_at_the_checkpoint_answers_nothing_and_the_next_step_decides_again(
    rig: Rig, tmp_path: Path
) -> None:
    """A checkpoint that cannot even be asked for is no answer: the request stays unanswered with a log line, nothing
    is held, and the next reconcile step decides it again."""

    async def body(r: R) -> None:
        fails = [OSError("store")]

        async def saved(session: records.LocalSession, *, fresh: bool) -> str | None:
            if fails:
                raise fails.pop()
            return None

        r.releaser.saved = saved
        await r.ask()
        await r.releaser.settle()
        assert (await r.answers(), r.releaser.answered, r.releaser.deciding) == ([], set(), {})
        assert f"runner.prompts release_failed session_id={MAIN} error=OSError" in r.pk.lines
        assert not r.pk.deliverer.lock(MAIN).locked()
        await r.ask()
        await r.releaser.settle()
        assert await r.answers() == [(MAIN, RELEASING)]

    go(rig, tmp_path, body)


def test_after_releasing_a_prompt_routed_late_and_a_terminal_start_no_turn(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prompt routed while the decision runs waits for the Deliverer's lock, which the decision holds; when it gets
    it the session is `stopping` already, so it is never handed to the guest. `stopping` has no pane, so a terminal
    that attaches late finds none (`terminal.requests.PANE_STATES`)."""

    async def body(r: R) -> None:
        delivering: list[asyncio.Future[None]] = []
        real = kept_parents

        async def late_prompt(conn: Any) -> set[str]:
            found = await real(conn)  # the prompt comes after this check
            event_id = add_prompt(r.env, 1, "late")
            await pull(r.env)
            await r.pk.route(MAIN, 1, event_id)
            delivering.append(asyncio.ensure_future(r.pk.deliverer.advance(MAIN)))
            await asyncio.sleep(0)
            return found

        monkeypatch.setattr("agent_runner.prompts.release.kept_parents", late_prompt)
        await r.ask()
        await asyncio.wait_for(delivering[0], 5)
        assert await r.answers() == [(MAIN, RELEASING)]
        assert r.guest.sent() == []
        assert (await r.local_session()).state in ("stopping", "stopped")
        assert "stopping" not in PANE_STATES

    go(rig, tmp_path, body)


@pytest.mark.parametrize(
    "case",
    [
        "terminal",
        "terminal_since",
        "open_row",
        "orchestrator",
        "accepted_since",
        "child_working",
        "instruction_waiting",
        "kept",
        "operation",
        "call",
        "state",
        "late",
    ],
)
def test_a_session_that_is_not_free_between_turns_is_busy(rig: Rig, tmp_path: Path, case: str) -> None:
    """Each condition of section 3 step 2 answers `busy` (named in the log line) and leaves the session as it was."""
    expected = {
        "terminal": "terminal",
        "terminal_since": "terminal",
        "open_row": "prompt",
        "orchestrator": "orchestrator",
        "accepted_since": "prompt",
        "child_working": "subagent",
        "instruction_waiting": "subagent",
        "kept": "kept",
        "operation": "operation",
        "call": "workvm",
        "state": "state",
        "late": "late",
    }[case]

    async def body(r: R) -> None:  # noqa: PLR0912 - one branch per case
        holding = None
        if case == "terminal":
            holding = attached.held(MAIN)
            holding.__enter__()
        elif case == "terminal_since":
            r.releaser.seen[(MAIN, ASKED)] = Seen(r.env.clock(), time.time(), attached.attaches(MAIN))
            with attached.held(MAIN):
                pass
        elif case == "open_row":
            event_id = add_prompt(r.env, 1, "open")
            await pull(r.env)
            await r.pk.route(MAIN, 1, event_id)
        elif case == "orchestrator":
            await r.sql(
                "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
                " VALUES (%s, %s, 'registered', now())",
                MAIN,
                str(uuid.uuid4()),
            )
        elif case == "accepted_since":
            r.releaser.seen[(MAIN, ASKED)] = Seen(r.env.clock(), time.time() - 60, 0)
            event_id = add_prompt(r.env, 1, "accepted")
            await pull(r.env)
            await r.pk.route(MAIN, 1, event_id)
            await r.sql("UPDATE runner.prompt_delivery SET state = 'accepted' WHERE event_id = %s", event_id)
        elif case == "child_working":
            await r.child(state="working")
        elif case == "instruction_waiting":
            await r.child(state="idle")
            async with r.env.pool.connection() as conn:
                await instructions.add(
                    conn,
                    operation_id=str(uuid.uuid4()),
                    child_id=CHILD,
                    parent_id=MAIN,
                    actor_id=None,
                    created_at=datetime.now(UTC),
                    delivered_at=datetime.now(UTC),
                )
        elif case == "kept":
            await r.sql(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
                " VALUES (%s, 'overloaded', now(), now())",
                MAIN,
            )
        elif case == "operation":
            await insert_operation(r, "github.comment", "executing")
        elif case == "call":
            r.calls.running[MAIN] = 1
        elif case == "state":
            await r.pk.set_state(MAIN, "working")
        else:
            r.releaser.seen[(MAIN, ASKED)] = Seen(r.env.clock() - 61, time.time(), 0)
        await r.ask()
        if holding is not None:
            holding.__exit__(None, None, None)
        r.calls.running.pop(MAIN, None)
        assert await r.answers() == [(MAIN, BUSY)]
        assert r.why() == [expected]
        assert r.moves.leaving == {}
        assert await r.pk.kit.transitions(MAIN) == []

    go(rig, tmp_path, body, state="working" if case == "state" else "idle")


def test_an_instruction_the_agent_did_not_take_holds_no_release(rig: Rig, tmp_path: Path) -> None:
    """The guest took a subagent's instruction and could not hand it over (`instructions.refused`): it waits for nothing
    any more, so the session is released."""

    async def body(r: R) -> None:
        await r.child(state="idle")
        operation_id, now = str(uuid.uuid4()), datetime.now(UTC)
        async with r.env.pool.connection() as conn:
            await instructions.add(
                conn,
                operation_id=operation_id,
                child_id=CHILD,
                parent_id=MAIN,
                actor_id=None,
                created_at=now,
                delivered_at=now,
            )
            await instructions.refused(conn, operation_id, now)
        await r.ask()
        assert (await r.answers(), r.why()) == ([(MAIN, RELEASING)], [])

    go(rig, tmp_path, body)


def test_the_decision_does_not_consume_the_record_of_attaches_the_idle_suspension_reads(
    rig: Rig, tmp_path: Path
) -> None:
    """A terminal attached and left before the decision: the decision says `busy` (it attached since the request was
    read) and the idle suspension still sees the attach afterwards (`attached.touched`)."""

    async def body(r: R) -> None:
        r.releaser.seen[(MAIN, ASKED)] = Seen(r.env.clock(), time.time(), attached.attaches(MAIN))
        with attached.held(MAIN):
            pass
        await r.ask()
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["terminal"])
        assert MAIN in attached.touched(attached.DELIVERY)

    go(rig, tmp_path, body)


def test_a_held_lock_or_a_start_in_flight_is_busy_at_once_and_never_waited_for(rig: Rig, tmp_path: Path) -> None:
    """The Deliverer's lock of the main session, a subagent's `Turns.lock` (an instruction being handed over) and a
    work VM's lock are each looked at, never waited for: the decision answers `busy` at once while the lock stays
    held. A start of the task in the queue is `busy` as well, and so is a running job (also one started with
    `wait_seconds` 0). The device's `slot_lock` is never taken: held by someone else, the session is still released."""

    async def body(r: R) -> None:
        await r.child(state="idle")
        vm = (await r.vms.request(await r.local_session(), {"cpus": 4}))["workvm_id"]
        found = []
        for lock in (r.pk.deliverer.lock(MAIN), r.turns.lock(CHILD), r.vms.vm_lock(vm)):
            async with lock:
                await asyncio.wait_for(r.ask(), 2)
            found.append(r.why()[-1])
            r.releaser.answered.clear()
        r.vms.queue.append(manager.Waiter("t", task_id=TASK))
        await r.ask()
        r.vms.queue.clear()
        r.releaser.answered.clear()
        r.world.helper.jobs["j-000000000001"] = Job(command="sleep 600")
        await r.ask()
        r.world.helper.jobs.clear()
        r.releaser.answered.clear()
        r.vms.calls[vm] += 1  # a tool call in progress in the task VM
        await r.ask()
        r.vms.calls[vm] -= 1
        r.releaser.answered.clear()
        found += r.why()[-3:]
        async with r.vms.slot_lock:
            await asyncio.wait_for(r.ask(), 2)
        assert found == ["locked", "locked", "locked", "workvm", "workvm", "workvm"]
        assert (await r.answers())[-1] == (MAIN, RELEASING)

    go(rig, tmp_path, body)


def test_a_request_for_a_session_this_device_does_not_run_or_that_ends_gets_no_answer(rig: Rig, tmp_path: Path) -> None:
    async def body(r: R) -> None:
        await r.ask(str(uuid.uuid4()))
        await r.child(state="idle")
        await r.ask(CHILD)
        await r.pk.set_state(MAIN, "stopping")
        await r.ask()
        assert await r.answers() == []

    go(rig, tmp_path, body)


# -- the cut -------------------------------------------------------------------------------------------------------


def test_a_turn_that_waits_for_its_work_vm_is_cut(rig: Rig, tmp_path: Path) -> None:
    """The turn the queue prompt started waits for its `workvm.request`; nothing with an effect happened. `cutting`:
    the session goes `stopping` with `device_short`, its request leaves the queue with `device_short` (the slot goes to
    the others), the turn is interrupted, then the session ends `stopped` with `device_short`. From then on every call
    and operation of the task's sessions is refused."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        waiting = await r.waiting_request()
        leave, seen = r.releaser._leave, []  # the moment `stopping` and `cutting` committed, under the locks

        async def snapshot(*args: Any, **named: Any) -> bool:
            left = await leave(*args, **named)
            seen.append(
                (
                    (await r.local_session()).state,
                    set(r.moves.gated),
                    len(r.vms.queue),
                    ("control", (MAIN, "interrupt")) in r.guest.calls,
                    r.pk.deliverer.lock(MAIN).locked(),
                    await r.answers(),
                )
            )
            return left

        r.releaser._leave = snapshot  # type: ignore[method-assign]
        await r.ask(cut=True, prompt=prompt)
        # under the locks only `stopping` and `cutting`: the gate stays closed, the start still waits, no interrupt yet
        assert seen == [("stopping", {TASK}, 1, False, True, [(MAIN, CUTTING)])]
        with pytest.raises(OperationFailed) as withdrawn:
            await asyncio.wait_for(waiting, 5)
        assert withdrawn.value.code == "device_short"
        await r.releaser.settle()
        assert (await r.answers(), r.vms.queue) == ([(MAIN, CUTTING)], [])
        assert ("control", (MAIN, "interrupt")) in r.guest.calls
        assert (await r.pk.kit.transitions(MAIN))[-2:] == [("stopping", "device_short"), ("stopped", "device_short")]
        # the `stopping`, `cutting` and the end name the cut prompt, so the hub repeats it also after a late answer or
        # a device failure right after the cut; all pass the contract-checking hub
        assert (await r.pk.kit.of_kind(release.ITEM))[0]["prompt_event_id"] == prompt
        moved = [b for b in await r.pk.kit.of_kind("session_transition") if b["session_id"] == MAIN][-2:]
        assert [(b["state"], b["reason"], b["cut"], b["prompt_event_id"]) for b in moved] == [
            ("stopping", "device_short", True, prompt),
            ("stopped", "device_short", True, prompt),
        ]
        await r.env.sync.pusher.drain()
        pushed = [
            (item["item_kind"], item["body"].get("state"), item["body"].get("prompt_event_id"))
            for item in r.env.hub.items()
            if item["body"].get("prompt_event_id") == prompt
        ]
        assert sorted(pushed) == sorted(
            [
                (release.ITEM, None, prompt),
                ("session_transition", "stopping", prompt),
                ("session_transition", "stopped", prompt),
            ]
        )
        assert r.moves.closed(TASK, MAIN)
        assert r.moves.refuses(str(uuid.uuid4()), MAIN)
        assert r.moves.gated == set()
        session = await r.local_session()
        task = r.calls.spawn(
            r.pk.kit.session_env, await r.pk.vm(), session, pending_id=str(uuid.uuid4()), tool="workvm_exec",
            arguments={"command": "true"},
        )  # fmt: skip
        assert task is not None
        await asyncio.wait_for(task, 5)
        assert r.guest.answered[-1][1] == {
            "status": "error",
            "error": {"error": "unavailable", "message": moving.MOVING},
        }

    go(rig, tmp_path, body, state="idle")


@pytest.mark.parametrize(
    "case",
    [
        "platform_prompt",
        "typed_prompt",
        "other_prompt",
        "unknown_turn",
        "effect",
        "operation",
        "held_operation",
        "child_working",
        "no_start",
        "booting",
        "call",
        "kept",
        "orchestrator",
        "not_working",
        "terminal",
        "locked",
        "late",
    ],
)
def test_a_turn_that_is_not_free_to_cut_is_busy_and_the_gate_opens_again(  # noqa: PLR0915 - one branch per case
    rig: Rig, tmp_path: Path, case: str
) -> None:
    """Each condition of section 6 step 3.2 answers `busy` (named in the log line); the turn goes on, its request still
    waits, and the gate is open again."""
    expected = {
        "platform_prompt": "platform_prompt",
        "typed_prompt": "typed_prompt",
        "other_prompt": "turn",
        "unknown_turn": "turn",
        "effect": "effect",
        "operation": "operation",
        "held_operation": "operation",
        "child_working": "subagent",
        "no_start": "no_start",
        "booting": "no_start",
        "call": "workvm",
        "kept": "kept",
        "orchestrator": "orchestrator",
        "not_working": "state",
        "terminal": "terminal",
        "locked": "locked",
        "late": "late",
    }[case]

    async def body(r: R) -> None:  # noqa: PLR0912, PLR0915 - one branch per case
        await r.occupy()
        prompt = await r.turn()
        asked = prompt
        holding: Any = None
        if case == "orchestrator":
            await r.sql(
                "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
                " VALUES (%s, %s, 'registered', now())",
                MAIN,
                str(uuid.uuid4()),
            )
        elif case == "not_working":
            await r.pk.journal(MAIN, state="idle")
        elif case == "terminal":
            holding = attached.held(MAIN)
            holding.__enter__()
        elif case == "locked":
            await r.pk.deliverer.lock(MAIN).acquire()
        elif case == "late":
            r.releaser.seen[(MAIN, ASKED)] = Seen(r.env.clock() - 61, time.time(), 0)
        if case == "platform_prompt":
            platform = str(uuid.uuid4())
            await r.sql(
                "INSERT INTO runner.platform_prompt (prompt_id, session_id, cause) VALUES (%s, %s, 'credit')",
                platform,
                MAIN,
            )
            await r.pk.journal(MAIN, state="prompt_accepted", prompt_id=platform)
            asked = platform
        elif case == "typed_prompt":
            asked = str(uuid.uuid4())
            await r.pk.journal(MAIN, state="prompt_accepted", prompt_id=asked)
        elif case == "other_prompt":
            asked = str(uuid.uuid4())
        elif case == "unknown_turn":
            r.moves.turns.clear()  # a daemon that restarted during the turn
        elif case == "effect":
            r.moves.effect(TASK)
        elif case == "operation":
            await insert_operation(r, "github.push", "failed")
        elif case == "held_operation":
            await insert_operation(r, "test.run", "received")
        elif case == "child_working":
            await r.child(state="working")
        elif case == "call":
            r.calls.running[MAIN] = 1
        elif case == "kept":
            await r.sql(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
                " VALUES (%s, 'overloaded', now(), now())",
                MAIN,
            )
        waiting = None if case == "no_start" else await r.waiting_request()
        if case == "booting":
            r.vms.queue[0].granted = True
        await asyncio.wait_for(r.ask(cut=True, prompt=asked), 5)
        r.calls.running.pop(MAIN, None)
        if case == "terminal":
            holding.__exit__(None, None, None)
        elif case == "locked":
            r.pk.deliverer.lock(MAIN).release()
        assert await r.answers() == [(MAIN, BUSY)]
        assert r.why() == [expected]
        assert r.moves.gated == set()
        assert not r.moves.closed(TASK, MAIN)
        assert (await r.local_session()).state == ("idle" if case == "not_working" else "working")
        if waiting is not None:
            assert not waiting.done()
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


@pytest.mark.parametrize(("case", "expected"), [("open_row", "prompt"), ("handed", "prompt"), ("job", "workvm"),
                                                ("reached", "effect")])  # fmt: skip
def test_a_cut_is_busy_with_a_follow_up_a_job_or_a_call_that_reached_a_vm(
    rig: Rig, tmp_path: Path, case: str, expected: str
) -> None:
    """ADR-631 section 6 step 3.2: an open delivery row of the session or a second queue prompt handed over in the turn
    (the guest would type it after the interrupt, and it would never be repeated), a job running in a subagent's work
    VM of the task, and a `workvm_exec` that reached the task VM in the turn each keep the turn from being cut."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        await r.child(state="idle")
        child = await r.local_session(CHILD)
        if case in ("open_row", "handed"):
            second = add_prompt(r.env, 2, "p2")
            await pull(r.env)
            await r.pk.route(MAIN, 2, second)
            if case == "handed":
                await r.sql("UPDATE runner.prompt_delivery SET state = 'accepted' WHERE event_id = %s", second)
        elif case == "job":
            await r.vms.request(child, {"cpus": 4, "scope": "session"})
            r.world.helper.jobs["j-000000000001"] = Job(command="sleep 600")
        else:
            r.world.scripts["true"] = (b"", "exited", 0)
            await r.vms.request(await r.local_session(), {"cpus": 4})
            call = r.calls.spawn(
                r.pk.kit.session_env, await r.pk.vm(), await r.local_session(), pending_id=str(uuid.uuid4()),
                tool="workvm_exec", arguments={"command": "true", "sync": "none"},
            )  # fmt: skip
            assert call is not None
            await asyncio.wait_for(call, 5)
            assert TASK in r.moves.effects
        waiting = await r.waiting_request(CHILD if case == "reached" else MAIN)  # a session of the task without a VM
        await asyncio.wait_for(r.ask(cut=True, prompt=prompt), 5)
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], [expected])
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body, slots=1 if case in ("open_row", "handed") else 2)


class BrowserClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 0.01
        return self.now


class BrowserLive:
    def stop(self, _session_id: str) -> None:
        return None


@pytest.mark.parametrize("tool", ["workvm_browse", "workvm_kill", "browser_snapshot"])
def test_a_cut_is_busy_after_a_browse_a_kill_or_a_browser_action_that_reached_its_vm(
    rig: Rig, tmp_path: Path, tool: str
) -> None:
    """ADR-631 section 6 step 2, through the real calls (`Calls.spawn`): a `workvm_browse` and a `workvm_kill` that
    `WorkVms._tool` ran in the task VM, and an action of the platform browser that `Browsers._act` sent to the session's
    browser VM, each count as an effect of the turn, so the turn is not cut."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        browsers = Browsers(
            workvms=r.vms, settings=BrowserSettings(), clock=BrowserClock(), live=cast(Any, BrowserLive())
        )
        calls = Calls(r.vms, browsers)
        arguments: dict[str, Any] = {"snapshot": True}
        if tool == "workvm_browse":
            arguments = {"url": "https://example.test/"}
        elif tool == "workvm_kill":
            r.world.helper.jobs["j-000000000001"] = Job(command="sleep 600")
            arguments = {"job_id": "j-000000000001"}
        if tool != "browser_snapshot":
            await r.vms.request(await r.local_session(), {"cpus": 4})  # the task VM takes the second slot
        call = calls.spawn(
            r.pk.kit.session_env, await r.pk.vm(), await r.local_session(), pending_id=str(uuid.uuid4()), tool=tool,
            arguments=arguments,
        )  # fmt: skip
        assert call is not None
        await asyncio.wait_for(call, 10)
        assert r.guest.answered[-1][1]["status"] == "ok", r.guest.answered[-1]
        assert TASK in r.moves.effects
        r.world.helper.jobs.clear()
        await r.child(state="idle")
        waiting = await r.waiting_request(CHILD if tool != "browser_snapshot" else MAIN)
        await asyncio.wait_for(r.ask(cut=True, prompt=prompt), 5)
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["effect"])
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body, slots=2)


def test_a_request_asked_again_after_busy_is_a_new_one_and_answered_again(rig: Rig, tmp_path: Path) -> None:
    """The device answers each request once, by its identity (`requested_at`): the same request listed again gets no
    second answer; the hub's new request after `busy` (a new `requested_at`) is answered again - here `releasing`, since
    the terminal that kept the session has left."""

    async def body(r: R) -> None:
        with attached.held(MAIN):
            await r.ask()
            await r.ask()
        await r.ask(at="2026-12-05T10:01:00.000Z")
        assert await r.answers() == [(MAIN, BUSY), (MAIN, RELEASING)]
        # each answer echoes its own request's `requested_at`, so the hub matches a late one to its request
        echoed = [body["requested_at"] for body in await r.pk.kit.of_kind(release.ITEM)]
        assert echoed == [ASKED, "2026-12-05T10:01:00.000Z"]
        assert r.releaser.answered == {(MAIN, "2026-12-05T10:01:00.000Z")}
        assert list(r.releaser.seen) == [(MAIN, "2026-12-05T10:01:00.000Z")]

    go(rig, tmp_path, body)


def test_free_reads_the_waiters_of_an_asyncio_lock_and_takes_an_unknown_lock_for_busy() -> None:
    """`_free` relies on `asyncio.Lock._waiters` (`release.WAITERS`): this fails loudly when a Python version drops or
    renames it. A released lock already promised to a waiter is not free; a lock without the attribute counts as
    busy, so the decision never waits on a guess."""

    async def main() -> list[bool]:
        lock = asyncio.Lock()
        found = [hasattr(lock, release.WAITERS), release._free(lock)]
        await lock.acquire()
        waiter = asyncio.ensure_future(lock.acquire())
        await asyncio.sleep(0)
        found.append(isinstance(getattr(lock, release.WAITERS), collections.deque))
        lock.release()  # promised to the waiter, not taken by it yet
        found.append(release._free(lock))
        await waiter
        lock.release()
        found.append(release._free(lock))
        return found

    assert asyncio.run(main()) == [True, True, True, False, True]
    assert release._free(cast(asyncio.Lock, SimpleNamespace(locked=lambda: False))) is False


def test_the_attach_counts_of_ended_sessions_go_with_the_idle_round(rig: Rig, tmp_path: Path) -> None:
    """`terminal.attached.ATTACHES` keeps a count per main session for the release decision; the idle suspension's
    round drops the count of a session that ended and keeps it while a terminal is still attached to it (it goes in a
    later round), and the count of a live session stays."""

    async def body(r: R) -> None:
        await r.pk.add_session(4, "idle")
        live, ended = MAIN, session_id(4)
        for sid in (live, ended):
            with attached.held(sid):
                pass
        await r.pk.set_state(ended, "stopped")
        with attached.held(ended):
            await r.pk.deliverer.suspend_idle()
            assert attached.counted() == {live, ended}
        await r.pk.deliverer.suspend_idle()
        assert attached.counted() == {live}

    go(rig, tmp_path, body)


def test_a_turn_whose_only_call_was_answered_starting_is_cut_and_its_implicit_start_cancelled(
    rig: Rig, tmp_path: Path
) -> None:
    """The turn's only call is a `workvm_exec` that began the implicit start of the task VM and was answered without
    running anything while that start waits: it is no effect, the turn is cut, the start is cancelled (its marker and
    its place in the queue go, the slot is free for the others) and the session ends `stopped` with `device_short`."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        polled = asyncio.Event()

        async def hold(_seconds: float) -> None:
            polled.set()
            await asyncio.Event().wait()

        r.vms.deps.sleep = hold
        call = r.calls.spawn(
            r.pk.kit.session_env, await r.pk.vm(), await r.local_session(), pending_id=str(uuid.uuid4()),
            tool="workvm_exec", arguments={"command": "true", "wait_seconds": 0, "cpus": 4},
        )  # fmt: skip
        assert call is not None
        await asyncio.wait_for(polled.wait(), 5)
        await asyncio.wait_for(call, 5)
        assert (r.moves.effects, list(r.vms.starting), r.calls.running.get(MAIN)) == ({}, [("task", TASK)], 0)
        await r.ask(cut=True, prompt=prompt)
        assert await r.answers() == [(MAIN, CUTTING)]
        await r.releaser.settle()
        assert (r.vms.starting, r.vms.queue) == ({}, [])
        assert (await r.pk.kit.transitions(MAIN))[-1] == ("stopped", "device_short")

    go(rig, tmp_path, body)


def test_a_start_whose_slot_comes_free_during_the_cut_stays_held_and_is_cancelled(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-631 section 6 step 3.3: the implicit start waits when the decision begins, and while the decision answers
    `cutting` its slot comes free. The closed gate holds it (`WorkVms._held`, Review 1 of #671 at 3bdc3e4a, B1): it
    takes neither the slot nor a VM row and does not boot. The cancellation runs only after the decision's locks were
    let go (`_cancel_starts`), and the start leaves the queue without a VM of the task."""
    booting, boot_done = threading.Event(), threading.Event()
    real_start = FakeLima.start

    def slow_start(self: FakeLima, name: str, **kwargs: Any) -> None:
        booting.set()
        boot_done.wait(10)
        real_start(self, name, **kwargs)

    async def body(r: R) -> None:
        await r.occupy()
        monkeypatch.setattr(FakeLima, "start", slow_start)  # only the start of the task boots slowly
        prompt = await r.turn()
        polled = asyncio.Event()

        async def hold(_seconds: float) -> None:
            polled.set()
            await asyncio.Event().wait()

        r.vms.deps.sleep = hold
        call = r.calls.spawn(
            r.pk.kit.session_env, await r.pk.vm(), await r.local_session(), pending_id=str(uuid.uuid4()),
            tool="workvm_exec", arguments={"command": "true", "wait_seconds": 0, "cpus": 4},
        )  # fmt: skip
        assert call is not None
        await asyncio.wait_for(polled.wait(), 5)
        await asyncio.wait_for(call, 5)
        leave = r.releaser._leave  # the moment between `cutting` and the let-go of the locks
        held: list[Any] = []

        async def leave_then_free(*args: Any, **named: Any) -> bool:
            left = await leave(*args, **named)
            other = await vm_records.for_scope(r.vms.deps.db, task_id=OTHER_TASK, session_id=None)
            assert other is not None
            await r.vms.delete(other, reason="released")  # the slot comes free and wakes the queue
            await asyncio.sleep(0.2)  # the start looks again: the gate holds it
            held.extend([booting.is_set(), r.vms.booting(TASK), len(r.vms.waiting(TASK, MAIN))])
            return left

        monkeypatch.setattr(r.releaser, "_leave", leave_then_free)
        try:
            await asyncio.wait_for(r.ask(cut=True, prompt=prompt), 10)
            await asyncio.wait_for(r.releaser.settle(), 10)
        finally:
            boot_done.set()
        assert held == [False, False, 1]
        assert await r.answers() == [(MAIN, CUTTING)]
        assert (r.vms.starting, r.vms.queue) == ({}, [])
        assert [vm.id for vm in await r.vms.task_vms(TASK)] == []
        assert (await r.pk.kit.transitions(MAIN))[-1] == ("stopped", "device_short")

    go(rig, tmp_path, body)


@pytest.mark.parametrize("same_device", [True, False])
def test_the_next_session_of_a_cut_turn_gets_its_prompt_again(rig: Rig, tmp_path: Path, same_device: bool) -> None:
    """ADR-631 section 6 step 4: the hub names the next session in `failovers` with `cut`. On the same device the cut
    session's accepted row of `prompt_event_id` is reopened for it (without the entry it stays with the cut session);
    on another device the row is new. Either way the prompt is handed to the next session once more."""

    async def body(r: R) -> None:
        nxt = session_id(4)
        if same_device:
            prompt = await r.turn()
            await r.pk.journal(MAIN, state="stopping")
            await r.pk.journal(MAIN, state="stopped")
            await r.pk.add_session(4, "idle")
            await r.pk.route(nxt, 1, prompt)
            assert (await r.pk.row(prompt)).session_id == MAIN  # no entry: the accepted row stays where it is
        else:
            prompt = add_prompt(r.env, 1, "p1")
            await pull(r.env)
            await r.pk.add_session(4, "idle")
        r.pk.kit.session_env.desired = {
            "failovers": [{"session_id": nxt, "from_session": MAIN, "cancelled_runs": 0, "cut": True}]
        }
        await r.pk.route(nxt, 1, prompt)
        row = await r.pk.row(prompt)
        assert (row.session_id, row.state) == (nxt, "pending")
        await r.pk.deliverer.advance(nxt)
        assert r.guest.sent()[-1] == prompt

    go(rig, tmp_path, body)


def test_operations_of_class_read_refused_or_rejected_and_the_waiting_request_do_not_keep_a_turn(
    rig: Rig, tmp_path: Path
) -> None:
    """Since the turn began the session read an issue, had a push rejected and a commit denied (refused before any
    effect), the gate refused one, and its `workvm.request` executes while its start waits: the turn is cut."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        await insert_operation(r, "github.get_issue", "succeeded")
        await insert_operation(r, "github.push", "rejected")
        await insert_operation(r, "github.commit", "denied")
        refused = await insert_operation(r, "github.comment", "received")
        r.moves.refuse(refused)
        request = await insert_operation(r, "workvm.request", "executing")
        waiting = await r.waiting_request(operation=request)  # its own start waits
        await r.ask(cut=True, prompt=prompt)
        assert await r.answers() == [(MAIN, CUTTING)]
        with pytest.raises(OperationFailed):
            await asyncio.wait_for(waiting, 5)

    go(rig, tmp_path, body)


@pytest.mark.parametrize(("op_type", "outcome"), [("mail.find", CUTTING), ("github.push", BUSY)])
def test_an_old_open_operation_keeps_the_turn_unless_it_is_of_class_read(
    rig: Rig, tmp_path: Path, op_type: str, outcome: str
) -> None:
    """Review 1 of #671 at 0790bdfa, B1, and its decision: an operation recorded an hour before the turn began that
    still executes keeps the turn (`operation`) - unless it is of class `read` (a `mail.find` that waits), which has no
    effect outside the platform whatever its age (ADR-631 section 6 step 2): then the waiting turn is cut."""

    async def body(r: R) -> None:
        await r.occupy()
        old = await insert_operation(r, op_type, "executing")
        await r.sql("UPDATE runner.operation SET created_at = now() - interval '1 hour' WHERE id = %s", old)
        prompt = await r.turn()
        request = await insert_operation(r, "workvm.request", "executing")
        waiting = await r.waiting_request(operation=request)
        await asyncio.wait_for(r.ask(cut=True, prompt=prompt), 5)
        assert await r.answers() == [(MAIN, outcome)]
        assert r.why() == ([] if outcome == CUTTING else ["operation"])
        if outcome == CUTTING:
            with pytest.raises(OperationFailed):
                await asyncio.wait_for(waiting, 5)
        else:
            assert not waiting.done()
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


@pytest.mark.parametrize(("case", "expected"), [("navigating", "operation"), ("navigated", "effect")])
def test_a_browser_open_whose_own_start_does_not_wait_keeps_the_turn(
    rig: Rig, tmp_path: Path, case: str, expected: str
) -> None:
    """Review 2 of #671, L1: the browser of the main session runs, a second start of the session waits in the queue
    (its executing `workvm.request`, set aside), and a `browser.open {url}` executes - it navigates in the running
    browser VM, so its own start waits for nothing. During the navigation it is no request whose start waits
    (`operation`); after it, the navigation is an effect of the turn (`effect`, even with its row gone). No cut."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        browsers = Browsers(
            workvms=r.vms, settings=BrowserSettings(), clock=BrowserClock(), live=cast(Any, BrowserLive())
        )
        local = await r.local_session()

        def opening(operation: str, params: dict[str, Any]) -> OperationContext:
            return OperationContext(
                context=r.env.context, operation=cast(Any, SimpleNamespace(id=operation)), session=local,
                params=params, data={}, attempt=1, env=r.pk.kit.session_env,
            )  # fmt: skip

        await browsers.open(opening(str(uuid.uuid4()), {}))  # the browser VM takes the second slot
        opening_id = await insert_operation(r, "browser.open", "executing")
        if case == "navigated":
            await browsers.open(opening(opening_id, {"url": "https://example.test/"}))
            await r.sql("DELETE FROM runner.operation WHERE id = %s", opening_id)
        assert r.moves.effects_of(TASK) == (1 if case == "navigated" else 0)
        request = await insert_operation(r, "workvm.request", "executing")
        waiting = await r.waiting_request(operation=request)
        await asyncio.wait_for(r.ask(cut=True, prompt=prompt), 5)
        assert (await r.answers(), r.why(), r.moves.gated) == ([(MAIN, BUSY)], [expected], set())
        assert not waiting.done()
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body, slots=2)


@dataclass
class LateNavigation:
    """The navigation of a `browser.open {url}` of the main session that waits on the store right before its leaving
    check (`Browsers._act`) until the decision reads the sessions under its locks (`Releaser._fresh`); then it passes
    the check and goes to the browser VM, where it stays until the test lets it go - in flight during the rest of the
    decision."""

    r: R
    browsers: Browsers
    local_session: records.LocalSession
    checked: asyncio.Event = field(default_factory=asyncio.Event)
    at_vm: asyncio.Event = field(default_factory=asyncio.Event)
    done: asyncio.Event = field(default_factory=asyncio.Event)

    @classmethod
    async def prepared(cls, r: R, monkeypatch: pytest.MonkeyPatch) -> LateNavigation:
        browsers = Browsers(
            workvms=r.vms, settings=BrowserSettings(), clock=BrowserClock(), live=cast(Any, BrowserLive())
        )
        late = cls(r, browsers, await r.local_session())
        await browsers.open(late.context(str(uuid.uuid4()), {}))  # its browser VM runs
        real_seq, real_perform, real_fresh = browser_rows.next_seq, browsers._perform, r.releaser._fresh

        async def next_seq(*args: Any) -> Any:
            await late.checked.wait()
            return await real_seq(*args)

        async def perform(*args: Any, **named: Any) -> Any:
            late.at_vm.set()
            await late.done.wait()
            return await real_perform(*args, **named)

        async def fresh(*args: Any) -> Any:  # one of the decision's awaits: the navigation passes its check in it
            late.checked.set()
            await asyncio.wait_for(late.at_vm.wait(), 5)
            return await real_fresh(*args)

        monkeypatch.setattr(browser_rows, "next_seq", next_seq)
        monkeypatch.setattr(browsers, "_perform", perform)
        monkeypatch.setattr(r.releaser, "_fresh", fresh)
        return late

    def context(self, operation: str, params: dict[str, Any]) -> OperationContext:
        return OperationContext(
            context=self.r.env.context, operation=cast(Any, SimpleNamespace(id=operation)), session=self.local_session,
            params=params, data={}, attempt=1, env=self.r.pk.kit.session_env,
        )  # fmt: skip

    async def navigate(self, operation: str) -> asyncio.Future[Any]:
        return asyncio.ensure_future(self.browsers.open(self.context(operation, {"url": "https://example.test/"})))

    async def finish(self, navigating: asyncio.Future[Any]) -> None:
        """The navigation completes: it was never refused, it counts as an effect, nothing stays in flight."""
        self.done.set()
        answer = await asyncio.wait_for(navigating, 5)
        assert answer["url"] == PAGE_URL
        assert (self.r.moves.effects_of(TASK), self.r.moves.acting) == (1, {})


@pytest.mark.parametrize(("row", "expected"), [("open", "operation"), ("gone", "browser")])
def test_a_browser_open_of_an_earlier_turn_that_navigates_during_the_cut_keeps_the_turn(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: str, expected: str
) -> None:
    """Review 1 of #671 at 0790bdfa, B1: a `browser.open {url}` of the main session recorded an hour before the turn
    began (an earlier turn ended while it waited) is granted, and its navigation passes its leaving check during one
    of the cut decision's awaits and goes to the browser VM; a start of the running turn waits. With its row open the
    decision answers `busy` for the operation (every open operation counts, whatever its time); with only the action
    left (its row gone) for the action in flight (`Moves.acting_of`). No cut: the navigation completes."""

    async def body(r: R) -> None:
        await r.occupy()
        earlier = await insert_operation(r, "browser.open", "executing")
        await r.sql("UPDATE runner.operation SET created_at = now() - interval '1 hour' WHERE id = %s", earlier)
        prompt = await r.turn()
        late = await LateNavigation.prepared(r, monkeypatch)  # the browser VM takes the second slot
        navigating = await late.navigate(earlier)
        if row == "gone":
            await r.sql("DELETE FROM runner.operation WHERE id = %s", earlier)
        request = await insert_operation(r, "workvm.request", "executing")
        waiting = await r.waiting_request(operation=request)
        await asyncio.wait_for(r.ask(cut=True, prompt=prompt), 5)
        assert (await r.answers(), r.why(), r.moves.gated, r.moves.leaving) == ([(MAIN, BUSY)], [expected], set(), {})
        await late.finish(navigating)
        assert not waiting.done()
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body, slots=2)


def test_a_browser_action_in_flight_keeps_a_session_between_turns(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #671 at 0790bdfa, B1: the navigation of a `browser.open {url}` without a row (no open operation)
    passes its leaving check during the release decision's awaits and is in flight when the decision would release the
    session: `busy` (`browser`), and the navigation completes."""

    async def body(r: R) -> None:
        late = await LateNavigation.prepared(r, monkeypatch)
        navigating = await late.navigate(str(uuid.uuid4()))
        await asyncio.wait_for(r.ask(), 5)
        assert (await r.answers(), r.why(), r.moves.leaving) == ([(MAIN, BUSY)], ["browser"], {})
        await late.finish(navigating)

    go(rig, tmp_path, body)


def test_a_browser_action_under_way_when_the_gate_closes_completes_after_a_busy_decision(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #671 at f2bb6097, B1: a browser tool call taken before the cut decision (`Calls.spawn` counted it)
    is still on its way to the browser VM when the decision closes the gate. The decision answers `busy` for it
    (`workvm`: `Calls.running`), and the action - let go while the gate is still closed - goes to the browser VM and
    answers normally: the closed gate refuses only new calls and operations, never one the decision keeps here."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        browsers = Browsers(
            workvms=r.vms, settings=BrowserSettings(), clock=BrowserClock(), live=cast(Any, BrowserLive())
        )
        calls = r.calls  # the decision's own calls (`Calls.running`)
        calls.browsers = browsers
        local = await r.local_session()
        opening =OperationContext(
            context=r.env.context, operation=cast(Any, SimpleNamespace(id=str(uuid.uuid4()))), session=local,
            params={}, data={}, attempt=1, env=r.pk.kit.session_env,
        )  # fmt: skip
        await browsers.open(opening)  # the browser VM takes the second slot
        entered, go_on = asyncio.Event(), asyncio.Event()
        real = browser_rows.next_seq

        async def next_seq(*args: Any) -> Any:  # the action waits on the store right before its check
            entered.set()
            await go_on.wait()
            return await real(*args)

        monkeypatch.setattr(browser_rows, "next_seq", next_seq)
        gated_at_vm: list[bool] = []

        def answer(_request: dict[str, Any]) -> dict[str, Any]:
            gated_at_vm.append(TASK in r.moves.gated)
            return browser_answer()

        r.world.browser.script.append(answer)
        call = calls.spawn(
            r.pk.kit.session_env, await r.pk.vm(), local, pending_id=str(uuid.uuid4()), tool="browser_snapshot",
            arguments={"snapshot": True},
        )  # fmt: skip
        assert call is not None
        await asyncio.wait_for(entered.wait(), 5)
        waiting = await r.waiting_request(MAIN)  # a start of the turn waits: only the running call keeps it here
        said = r.releaser._answer

        async def busy(*args: Any, **named: Any) -> str:
            assert TASK in r.moves.gated  # decided `busy`, the gate not open yet
            assert MAIN not in r.moves.leaving
            go_on.set()
            await asyncio.wait_for(asyncio.shield(call), 5)  # the action completes while the gate is closed
            return await said(*args, **named)

        r.releaser._answer = busy  # type: ignore[method-assign]
        await asyncio.wait_for(r.ask(cut=True, prompt=prompt), 10)
        assert (await r.answers(), r.why(), r.moves.gated) == ([(MAIN, BUSY)], ["workvm"], set())
        assert gated_at_vm == [True]
        assert r.guest.answered[-1][1]["status"] == "ok", r.guest.answered[-1]
        assert [request["tool"] for _vm, request in r.world.browser.requests] == ["browser_snapshot"]
        assert r.moves.effects_of(TASK) == 1
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body, slots=2)


@dataclass
class SlowLook:
    """A ready pool entry that the request's look in the queue finds only once the test lets it go: the fast path
    (`_obtain` without a queue) finds none, the look in the queue begins before the decision and ends during it."""

    r: R
    looking: asyncio.Event = field(default_factory=asyncio.Event)
    go_on: asyncio.Event = field(default_factory=asyncio.Event)
    looks: int = 0

    async def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.r.vms.deps.settings = replace(self.r.vms.deps.settings, pool_size=1)
        assert await self.r.vms.pool_pass() == 1  # the only slot holds a ready pool entry
        real = self.r.vms._from_pool

        async def from_pool(*args: Any, **named: Any) -> Any:
            self.looks += 1
            if self.looks == 1:
                return None  # the fast path finds none: the request goes into the queue
            if self.looks == 2:
                self.looking.set()
                await self.go_on.wait()
            return await real(*args, **named)

        monkeypatch.setattr(self.r.vms, "_from_pool", from_pool)

    async def start(self, kind: str) -> asyncio.Future[Any]:
        """The main session's `browser.open {url}` or `workvm.request` of the turn, whose look is under way."""
        local = await self.r.local_session()
        operation = await insert_operation(self.r, kind, "executing")
        if kind == "browser.open":
            browsers = Browsers(
                workvms=self.r.vms, settings=BrowserSettings(), clock=BrowserClock(), live=cast(Any, BrowserLive())
            )
            context = OperationContext(
                context=self.r.env.context, operation=cast(Any, SimpleNamespace(id=operation)), session=local,
                params={"url": "https://example.test/"}, data={}, attempt=1, env=self.r.pk.kit.session_env,
            )  # fmt: skip
            started = asyncio.ensure_future(browsers.open(context))
        else:
            with manager.for_operation(operation):
                started = asyncio.ensure_future(self.r.vms.request(local, {"cpus": 4}))
        await asyncio.wait_for(self.looking.wait(), 5)
        return started


@pytest.mark.parametrize("moment", ["before_stopping", "after_stopping"])
@pytest.mark.parametrize("kind", ["browser.open", "workvm.request"])
def test_a_start_whose_look_ends_during_the_cut_gets_nothing_and_ends_device_short(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, moment: str
) -> None:
    """Review 1 of #671 at 3bdc3e4a, B1: the turn waits for its `browser.open {url}` (or `workvm.request`), whose look
    in the queue began before the cut decision; the look finds a ready pool entry - no clone, no boot - while the
    decision writes `stopping` (or right after it committed, before `withdraw`). The closed gate holds what it took
    (`WorkVms._decided`): nothing is granted, the withdrawal gives it back, the operation ends `device_short`, and no
    navigation reaches the browser VM."""

    async def body(r: R) -> None:
        look = SlowLook(r)
        await look.install(monkeypatch)
        prompt = await r.turn()
        started = await look.start(kind)
        leave = r.releaser._leave

        async def look_ends(*args: Any, **named: Any) -> bool:
            if moment == "before_stopping":
                look.go_on.set()
                await asyncio.sleep(0.1)  # the look returns the pool entry while the decision holds its locks
            left = await leave(*args, **named)
            if moment == "after_stopping":
                look.go_on.set()
                await asyncio.sleep(0.1)
            assert not any(waiter.granted for waiter in r.vms.queue)
            return left

        r.releaser._leave = look_ends  # type: ignore[method-assign]
        await r.ask(cut=True, prompt=prompt)
        await r.releaser.settle()
        with pytest.raises(OperationFailed) as ended:
            await asyncio.wait_for(started, 5)
        assert (ended.value.code, ended.value.message) == ("device_short", manager.WITHDRAWN)
        assert await r.answers() == [(MAIN, CUTTING)]
        assert r.world.browser.requests == []  # no navigation, no action
        assert r.vms.queue == []
        assert any("withdrawn_after_look" in line for line in r.world.logs)

    go(rig, tmp_path, body)


def test_a_start_held_by_a_busy_decision_gets_what_its_look_found_once_the_gate_opens(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The look of the turn's `workvm.request` ends while a cut decision runs that answers `busy`: the gate held what
    it took only until the decision answered; the opened gate wakes it (`WorkVms.wake`) and it gets the pool entry."""

    async def body(r: R) -> None:
        look = SlowLook(r)
        await look.install(monkeypatch)
        prompt = await r.turn()
        started = await look.start("workvm.request")
        cuttable = r.releaser._cuttable

        async def look_ends(*args: Any, **named: Any) -> str | None:
            look.go_on.set()
            await asyncio.sleep(0.1)
            assert not started.done()  # held while the decision runs
            await cuttable(*args, **named)
            return "effect"

        r.releaser._cuttable = look_ends  # type: ignore[method-assign]
        await r.ask(cut=True, prompt=prompt)
        assert (await r.answers(), r.why(), r.moves.gated) == ([(MAIN, BUSY)], ["effect"], set())
        result = await asyncio.wait_for(started, 5)
        assert [vm.id for vm in await r.vms.task_vms(TASK)] == [result["workvm_id"]]
        assert r.vms.queue == []

    go(rig, tmp_path, body)


@pytest.mark.parametrize("cut", [False, True])
def test_a_failing_answer_leaves_no_stopping_and_no_mark(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    """Review 1 of #671 at 3bdc3e4a, N1: `releasing` and `cutting` are written in the transaction of the `stopping`
    (`_leave`): when the answer cannot be written, the stop is not committed either - the session stays as it was,
    without its mark or leaving mark, its locks are let go and its gate opens again; no answer is sent."""

    async def body(r: R) -> None:
        waiting = None
        prompt = None
        if cut:
            await r.occupy()
            prompt = await r.turn()
            waiting = await r.waiting_request()
        before = await r.pk.kit.transitions(MAIN)
        outbox = r.pk.kit.session_env.outbox
        real = outbox.enqueue

        async def failing(conn: Any, kind: str, item: Any) -> int:
            if kind == release.ITEM:
                raise RuntimeError("outbox")
            return int(await real(conn, kind, item))

        monkeypatch.setattr(outbox, "enqueue", failing)
        with pytest.raises(RuntimeError):
            await r.ask(cut=cut, prompt=prompt)
        assert (await r.local_session()).state == ("working" if cut else "idle")
        assert await r.pk.kit.transitions(MAIN) == before
        assert (await marks(r), r.moves.leaving, r.moves.gated, await r.answers()) == ([], {}, set(), [])
        assert not r.pk.deliverer.lock(MAIN).locked()
        if waiting is not None:
            assert not waiting.done()
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


def test_the_read_types_are_the_types_of_class_read_of_the_contract() -> None:
    """`release.READ_TYPES` is the set of operation types of class `read` in `contracts/ops/classes.json`."""
    data = json.loads((CONTRACTS / "ops" / "classes.json").read_text(encoding="utf-8"))
    assert {op_type for op_type, kind in data["types"].items() if kind == "read"} == release.READ_TYPES


@pytest.mark.parametrize("cut", [False, True])
def test_a_turn_accepted_after_the_checks_is_never_stopped(rig: Rig, tmp_path: Path, cut: bool) -> None:
    """Review 2 of #671, L4: after the decision's checks and before the `stopping` is written, the guest accepts a
    typed turn (between turns: the session is `working` now; during a cut: another turn runs). `_leave` reads the row
    again, locked, in its own transaction and compares the turn: `busy` (`state`), no mark stays, the session works."""

    async def body(r: R) -> None:
        prompt, waiting = None, None
        if cut:
            await r.occupy()
            prompt = await r.turn()
            waiting = await r.waiting_request()
        workvm_busy = r.releaser._workvm_busy

        async def typed_meanwhile(*args: Any, **kwargs: Any) -> str | None:
            found = await workvm_busy(*args, **kwargs)
            await r.pk.journal(MAIN, state="prompt_accepted", prompt_id=str(uuid.uuid4()))
            return found

        r.releaser._workvm_busy = typed_meanwhile  # type: ignore[method-assign]
        await asyncio.wait_for(r.ask(cut=cut, prompt=prompt), 5)
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["state"])
        assert (r.moves.leaving, r.moves.ends, r.moves.gated, await marks(r)) == ({}, {}, set(), [])
        assert (await r.local_session()).state == "working"
        if waiting is not None:
            assert not waiting.done()
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


def test_a_session_the_runner_ends_leaves_no_turn_behind(rig: Rig, tmp_path: Path) -> None:
    """Review 2 of #671, L3: the runner itself ends a main session during a turn (`stop_session`); the guest may never
    report the end, and no releaser may ever prune: its turn goes from `Moves.turns` with the end."""

    async def body(r: R) -> None:
        await r.turn()
        assert MAIN in r.moves.turns
        assert await stop_session(r.pk.kit.session_env, MAIN) is True
        assert MAIN not in r.moves.turns

    go(rig, tmp_path, body)


def test_a_call_and_an_operation_that_begin_during_the_decision_are_refused_by_the_gate(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the cut decision checks, a `workvm_exec` and a `github.comment` of the task arrive: the call is answered
    `unavailable` with `MOVING`, the operation is remembered as refused and not counted, and the decision still goes
    on - here to `busy` (an earlier call of the turn ran), after which the gate is open again."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        r.moves.effect(TASK)  # an earlier call of the turn ran: the decision ends `busy`
        waiting = await r.waiting_request()
        real = continued
        arrived: list[Any] = []

        async def arrive(conn: Any) -> set[str]:
            session = await r.local_session()
            arrived.append(
                r.calls.spawn(
                    r.pk.kit.session_env,
                    await r.pk.vm(),
                    session,
                    pending_id=str(uuid.uuid4()),
                    tool="workvm_exec",
                    arguments={"command": "true"},
                )
            )
            arrived.append(await journal_operation(r, "github.comment"))
            return await real(conn)

        monkeypatch.setattr("agent_runner.prompts.release.continued", arrive)
        await r.ask(cut=True, prompt=prompt)
        await asyncio.wait_for(arrived[0], 5)
        assert r.guest.answered[0][1]["error"] == {"error": "unavailable", "message": moving.MOVING}
        assert arrived[1] in r.moves.refused
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["effect"])
        assert not r.moves.closed(TASK, MAIN)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


@pytest.mark.parametrize("cut", [True, False])
def test_the_guests_report_of_the_end_names_the_move_when_it_comes_first(rig: Rig, tmp_path: Path, cut: bool) -> None:
    """The guest journals `stopped` of a session released or cut here before the device's own stop records it: the
    transition still carries `device_short` and, after a cut, `cut` and `prompt_event_id`; the device's later stop is
    no second transition. Any other session's `stopped` report stays as it was."""

    async def body(r: R) -> None:
        prompt = await r.turn()
        ends: dict[str, object] = {"cut": True, "prompt_event_id": prompt} if cut else {}
        local = await r.local_session()
        answer = r.releaser._body(local, CUTTING, requested_at=ASKED, prompt_event_id=prompt)
        left = await r.releaser._leave(
            local, [], answer, ends, states=frozenset({"working"}), turn=r.moves.turns.get(MAIN)
        )
        assert left is True
        await r.pk.journal(MAIN, state="stopped")
        await r.child(state="idle")
        await r.pk.journal(CHILD, state="stopped")
        assert await r.releaser.end(MAIN) is False  # stopped already: no second end
        mine = [b for b in await r.pk.kit.of_kind("session_transition") if b["session_id"] == MAIN]
        assert [(b["state"], b["reason"]) for b in mine][-2:] == [
            ("stopping", "device_short"),
            ("stopped", "device_short"),
        ]
        assert {key: mine[-1][key] for key in ("cut", "prompt_event_id") if key in mine[-1]} == ends
        assert await r.pk.kit.transitions(CHILD) == [("stopped", None)]
        await r.releaser.prune()
        assert r.moves.stopped(MAIN) is None

    go(rig, tmp_path, body)


def test_a_cut_judges_the_sessions_as_they_are_under_the_locks(rig: Rig, tmp_path: Path) -> None:
    """Review 2, race 1 for a cut: a subagent of the task started between the first read and the locks; the locks do
    not cover it, so the cut answers `busy` (`scope`) and the gate opens again."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        waiting = await r.waiting_request()
        scope = r.releaser._scope

        async def meanwhile(session: Any) -> Any:
            found = await scope(session)
            await r.child(state="requested")
            return found

        r.releaser._scope = meanwhile  # type: ignore[method-assign]
        await r.ask(cut=True, prompt=prompt)
        assert (await r.answers(), r.why(), r.moves.gated) == ([(MAIN, BUSY)], ["scope"], set())
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


@pytest.mark.parametrize("race", ["turn_began", "subagent_started", "prompt_accepted", "session_ended"])
def test_the_decision_judges_the_sessions_as_they_are_under_the_locks(rig: Rig, tmp_path: Path, race: str) -> None:
    """Review 2, race 1: between the first read of the request and the locks, the main session began a turn, a
    subagent of the task started, or the session accepted a prompt. Under the locks the main session and its subagents
    are read again (`_fresh`) and 'accepted since' is compared on the store's clock with the store time taken when the
    request was first seen: each answers `busy`, nothing is released."""

    async def body(r: R) -> None:
        scope = r.releaser._scope

        async def meanwhile(session: Any) -> Any:
            found = await scope(session)
            if race == "turn_began":
                await r.pk.journal(MAIN, state="prompt_accepted", prompt_id=str(uuid.uuid4()))
            elif race == "subagent_started":
                await r.child(state="requested")
            elif race == "session_ended":
                await r.pk.set_state(MAIN, "stopped")
            else:
                event_id = add_prompt(r.env, 1, "meanwhile")
                await pull(r.env)
                await r.pk.route(MAIN, 1, event_id)
                await r.sql("UPDATE runner.prompt_delivery SET state = 'accepted' WHERE event_id = %s", event_id)
            return found

        r.releaser._scope = meanwhile  # type: ignore[method-assign]
        await r.ask()
        expected = {
            "turn_began": "state",
            "subagent_started": "scope",
            "prompt_accepted": "prompt",
            "session_ended": "state",
        }[race]
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], [expected])
        assert r.moves.leaving == {}

    go(rig, tmp_path, body)


def test_a_turn_that_ended_is_never_cut(rig: Rig, tmp_path: Path) -> None:
    """Review 2, race 2: the turn of `prompt_event_id` ended (`idle`) and the hub, which has not seen it yet, asks for
    the cut while the store still says `working` (a report on its way): the journal forgot the turn when it ended, so
    the decision finds no running turn of that prompt and answers `busy`."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        await r.pk.journal(MAIN, state="idle")
        assert MAIN not in r.moves.turns
        await r.pk.set_state(MAIN, "working")
        waiting = await r.waiting_request()
        await r.ask(cut=True, prompt=prompt)
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["turn"])
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


def test_after_a_restart_between_the_cut_and_the_interrupt_no_call_or_operation_goes_through(
    rig: Rig, tmp_path: Path
) -> None:
    """Review 2, finding 4: the device moved the cut session to `stopping` and the runner restarted before the interrupt
    - the gate and the leaving mark of memory are gone. A work VM call and an operation of the task's sessions are
    still refused, because the store keeps the main session `stopping` with its mark (`moving.session_moving`): the
    call is answered `unavailable` with `MOVING`, the operation is refused and ends unregistered. The next reconcile
    run keeps the mark of the session that still stops. Review of d7cb9950, finding 2: the end the restarted daemon
    writes - here the sessions reconcile's plain stop - still names the move and the cut (read from the mark)."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        waiting = await r.waiting_request()
        leave = r.releaser._leave

        async def restart_after_cutting(*args: Any, **named: Any) -> bool:
            left = await leave(*args, **named)  # `stopping` and `cutting` committed
            delattr(r.env.context, moving.ATTRIBUTE)  # the daemon restarts: memory is gone, the store stays
            return left

        r.releaser._leave = restart_after_cutting  # type: ignore[method-assign]
        r.releaser.end = never_ends  # the end and the interrupt do not come before the restart
        await r.ask(cut=True, prompt=prompt)
        assert (await r.local_session()).state == "stopping"
        fresh = moving.moves_of(r.env.context)
        assert (fresh.gated, fresh.leaving) == (set(), {})
        assert await journal_call(r, "workvm_exec", {"cpus": 4, "command": "true"}) == {
            "status": "error",
            "error": {"error": "unavailable", "message": moving.MOVING},
        }
        operation = await journal_operation(r, "github.comment")
        assert operation in moving.moves_of(r.env.context).refused
        await r.releaser.apply({"capacity_move": {"api": 1}, "sessions": []})
        assert await marks(r) == [moving.mark_key(MAIN)]
        assert await stop_session(r.pk.kit.session_env, MAIN) is True  # no fields named: the mark gives them
        end = (await r.pk.kit.of_kind("session_transition"))[-1]
        assert (end["state"], end["reason"], end.get("cut"), end.get("prompt_event_id")) == (
            "stopped",
            "device_short",
            True,
            prompt,
        )
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


@pytest.mark.parametrize("cut", [False, True])
def test_a_plain_stop_before_the_releasers_end_still_names_the_move(rig: Rig, tmp_path: Path, cut: bool) -> None:
    """Review of d7cb9950, finding 1: the sessions reconcile stops a released or cut session (the hub no longer wants
    it, or asks for `stopping`) before the releaser's own end: `stop_session` without fields, as
    `SessionService.schedule_stop` calls it. Its `stopped` still carries `device_short` and, after a cut, `cut` and
    `prompt_event_id` (`moving.move_end`); the releaser's later end is no second transition."""

    async def body(r: R) -> None:
        r.releaser.end = never_ends  # the releaser's end comes after the plain stop
        prompt, waiting = None, None
        if cut:
            await r.occupy()
            prompt = await r.turn()
            waiting = await r.waiting_request()
        await r.ask(cut=cut, prompt=prompt)
        await r.releaser.settle()
        assert (await r.answers())[-1] == (MAIN, CUTTING if cut else RELEASING)
        assert await stop_session(r.pk.kit.session_env, MAIN) is True
        mine = [b for b in await r.pk.kit.of_kind("session_transition") if b["session_id"] == MAIN]
        expected = {"cut": True, "prompt_event_id": prompt} if cut else {}
        assert (mine[-1]["state"], mine[-1]["reason"]) == ("stopped", "device_short")
        assert {key: mine[-1][key] for key in ("cut", "prompt_event_id") if key in mine[-1]} == expected
        assert await r.releaser._stop(MAIN) is False  # stopped already
        if waiting is not None:
            await asyncio.gather(waiting, return_exceptions=True)  # the cut withdrew it: it ended `device_short`

    go(rig, tmp_path, body)


def test_a_persons_stop_refuses_nothing(rig: Rig, tmp_path: Path) -> None:
    """Review of c657906c, finding 1: a main session stopping for any other reason (a person's stop, an unassigned
    task) has no mark - its calls and operations are handled as before ADR-631, also while the hub sends
    `capacity_move`: the call reaches the work VMs, the operation is not refused."""

    async def body(r: R) -> None:
        await r.child(state="idle")
        await r.pk.set_state(MAIN, "stopping")
        answer = await journal_call(r, "workvm_status", {})
        assert answer["status"] == "ok"
        assert await journal_call(r, "workvm_status", {}, sid=CHILD) == answer
        assert await journal_operation(r, "github.comment") not in r.moves.refused
        assert await journal_operation(r, "github.comment", CHILD) not in r.moves.refused
        assert r.moves.calls_ended(TASK) == 2  # every call that ended is counted for its task
        # its end is an ordinary `stopped`: no reason, no cut (no mark, nothing in memory)
        assert await stop_session(r.pk.kit.session_env, MAIN) is True
        end = [b for b in await r.pk.kit.of_kind("session_transition") if b["session_id"] == MAIN][-1]
        assert (end["state"], end["reason"], "cut" in end, "prompt_event_id" in end) == ("stopped", None, False, False)

    go(rig, tmp_path, body)


def test_a_call_that_began_and_ended_while_the_release_read_its_scope_is_busy(rig: Rig, tmp_path: Path) -> None:
    """Review of c657906c, finding 4: a call of the task that begins and ends while `_scope` awaits is no longer
    running when the decision holds its locks; the count of ended calls, read before `_scope` and under the locks,
    moved: `busy` (`workvm`). A call of another task that ended meanwhile is no reason."""

    async def body(r: R) -> None:
        task_vms = r.vms.task_vms
        ended = [TASK]

        async def reading(task_id: str) -> list[Any]:
            r.moves.call_ended(ended.pop())  # a call ended while the scope was read
            return await task_vms(task_id)

        r.vms.task_vms = reading  # type: ignore[method-assign]
        await r.ask()
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["workvm"])
        ended.append(OTHER_TASK)
        await r.ask(at="2026-12-05T10:00:01.000Z")
        assert (await r.answers())[-1] == (MAIN, RELEASING)

    go(rig, tmp_path, body)


async def never_ends(_session_id: str) -> bool:
    return False


def test_only_a_session_released_here_on_its_own_line_counts_as_moving(rig: Rig, tmp_path: Path) -> None:
    """`moving.session_moving`: a `stopping` main session with its mark, and its subagent, are moving; without the
    mark (a person's stop) neither is; a new main session of the same task is not, while an earlier main session of
    the task still stops on this device (the next session of a moved task may land here as well). A mark goes once its
    session is no longer `stopping` (`drop_marks`, which says whether one is left)."""

    async def body(r: R) -> None:
        await r.child(state="idle")
        await r.pk.add_session(4, "idle")  # the next main session of the same task
        await r.pk.set_state(MAIN, "stopping")
        line = (MAIN, CHILD, session_id(4), str(uuid.uuid4()))
        found: list[Any] = []
        async with r.env.pool.connection() as conn:
            found.append([await moving.session_moving(conn, sid) for sid in line])
            await moving.mark(conn, MAIN, TASK)
            await moving.mark(conn, MAIN, TASK)  # written once
            found.append([await moving.session_moving(conn, sid) for sid in line])
            found.append(await moving.drop_marks(conn))  # it still stops: kept
            found.append([await moving.session_moving(conn, sid) for sid in line])
        await r.pk.set_state(MAIN, "stopped")
        async with r.env.pool.connection() as conn:
            found.append([await moving.session_moving(conn, sid) for sid in line])
            found.append(await moving.drop_marks(conn))  # it ended: dropped, none left
        found.append(await marks(r))
        no, yes = [False, False, False, False], [True, True, False, False]
        assert found == [no, yes, True, yes, no, False, []]

    go(rig, tmp_path, body)


def test_the_end_of_a_move_is_read_from_memory_else_from_the_mark(rig: Rig, tmp_path: Path) -> None:
    """`moving.move_end`, the one lookup of every end: this daemon's `Moves.ends` first; else the mark's
    `{task_id, cut?, prompt_event_id?}` (a release names nothing, a cut its prompt); a mark it cannot read still names
    the move; a session without a mark is no move (None)."""

    async def body(r: R) -> None:
        prompt = str(uuid.uuid4())
        async with r.env.pool.connection() as conn:
            found: list[Any] = [await moving.move_end(conn, r.env.context, MAIN)]
            await moving.mark(conn, MAIN, TASK, {"cut": True, "prompt_event_id": prompt, "other": 1})
            found.append(await moving.move_end(conn, r.env.context, MAIN))
            r.moves.ends[MAIN] = {}
            found.append(await moving.move_end(conn, r.env.context, MAIN))  # memory first
            r.moves.ends.clear()
            await moving.mark(conn, MAIN, TASK)
            found.append(await moving.move_end(conn, r.env.context, MAIN))
            for unreadable in ("not json", "[1]"):
                await conn.execute(
                    "UPDATE runner.sync_state SET value = %s WHERE key = %s", (unreadable, moving.mark_key(MAIN))
                )
                found.append(await moving.move_end(conn, r.env.context, MAIN))
        assert found == [None, {"cut": True, "prompt_event_id": prompt}, {}, {}, {}, {}]

    go(rig, tmp_path, body)


def test_without_capacity_move_the_step_keeps_the_mark_of_a_session_that_still_stops(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of d7cb9950, finding 6: a hub that no longer sends `capacity_move` while a released session still stops
    here: step 62 keeps its mark - its calls stay refused and its end names the move - and drops it once the session
    ended; then the step reads the store no more. Nothing is built or sent."""
    from agent_runner.prompts import reconcile as step  # noqa: PLC0415

    async def body(r: R) -> None:
        await r.pk.set_state(MAIN, "stopping")
        async with r.env.pool.connection() as conn:
            await moving.mark(conn, MAIN, TASK)
        assert release.existing(r.env.context) is None  # this daemon built no releaser: no hub asked it
        plain = SimpleNamespace(desired={"sessions": []}, context=r.env.context)
        await step.release_step(plain)  # type: ignore[arg-type]
        found: list[Any] = [await marks(r), getattr(r.env.context, step.MARKS_CHECKED, False)]
        await r.pk.set_state(MAIN, "stopped")
        await step.release_step(plain)  # type: ignore[arg-type]
        found += [await marks(r), getattr(r.env.context, step.MARKS_CHECKED, False)]
        async with r.env.pool.connection() as conn:
            await moving.mark(conn, MAIN, TASK)  # not looked at any more
        await step.release_step(plain)  # type: ignore[arg-type]
        found.append(await marks(r))
        assert found == [[moving.mark_key(MAIN)], False, [], True, [moving.mark_key(MAIN)]]
        assert release.existing(r.env.context) is None
        assert await r.answers() == []
        bare = SimpleNamespace(desired={"sessions": []}, context=SimpleNamespace(identity=None))
        await step.release_step(bare)  # type: ignore[arg-type]  # not enrolled: no store to look at

    go(rig, tmp_path, body)


def test_a_cut_takes_only_a_start_of_the_main_sessions_turn(rig: Rig, tmp_path: Path) -> None:
    """Non-blocking finding of review 2: only a start of the main session waits for the cut - its task scope, its own
    scope or its own request. A subagent's start waiting in the queue is no start of the turn: `no_start`."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        await r.child(state="idle")
        waiting = await r.waiting_request(CHILD)
        assert [waiter.session_id for waiter in r.vms.waiting(TASK)] == [CHILD]
        await r.ask(cut=True, prompt=prompt)
        assert (await r.answers(), r.why()) == ([(MAIN, BUSY)], ["no_start"])
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    go(rig, tmp_path, body)


def test_the_jobs_are_read_before_the_locks_and_a_slow_answer_is_busy(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-blocking finding of review 2: the decision asks the VMs for their jobs before it takes any lock, with a
    bound (`JOBS_S`); a VM that does not answer in time counts as a running job (`busy`), and no lock was held while
    it was asked."""

    async def body(r: R) -> None:
        await r.vms.request(await r.local_session(), {"cpus": 4})
        held: list[bool] = []

        async def slow(_vms: Any) -> bool:
            held.append(r.pk.deliverer.lock(MAIN).locked())
            await asyncio.sleep(1)
            return False

        monkeypatch.setattr(release, "JOBS_S", 0.01)
        monkeypatch.setattr(r.vms, "jobs_running", slow)
        await r.ask()
        assert (await r.answers(), r.why(), held) == ([(MAIN, BUSY)], ["workvm"], [False])

    go(rig, tmp_path, body)


def test_the_journal_remembers_the_turn_of_a_main_session_only(rig: Rig, tmp_path: Path) -> None:
    """The guest's `prompt_accepted` of a main session is its running turn (prompt, reason, store time); a subagent's
    turns come from its main agent and are never cut, so none is kept for it."""

    async def body(r: R) -> None:
        before = time.time() - 1
        prompt = await r.turn()
        await r.child(state="idle")
        await r.pk.journal(CHILD, state="prompt_accepted", prompt_id=str(uuid.uuid4()))
        turn = r.moves.turns[MAIN]
        assert (turn.prompt_id, turn.reason, turn.at > before) == (prompt, None, True)
        assert CHILD not in r.moves.turns
        await r.pk.journal(MAIN, state="prompt_accepted", prompt_id=7)
        assert (r.moves.turns[MAIN].prompt_id, r.moves.turns[MAIN].reason) == (None, "typed_prompt")

    go(rig, tmp_path, body)


def test_the_cut_of_a_turn_ends_even_without_a_withdrawn_request_leaving_in_time(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait for the withdrawn requests is bounded (`WITHDRAW_S`): a request that does not leave in time does not
    hold the cut."""

    async def body(r: R) -> None:
        await r.occupy()
        prompt = await r.turn()
        r.vms.queue.append(manager.Waiter("stuck", task_id=TASK, session_id=MAIN))
        monkeypatch.setattr(release, "WITHDRAW_S", 0.01)
        await r.ask(cut=True, prompt=prompt)
        await r.releaser.settle()
        assert await r.answers() == [(MAIN, CUTTING)]
        assert r.vms.queue[0].withdrawn
        assert (await r.local_session()).state == "stopped"

    go(rig, tmp_path, body)


def test_an_end_that_fails_leaves_the_session_stopping_and_is_logged(rig: Rig, tmp_path: Path) -> None:
    async def body(r: R) -> None:
        async def broken(_sid: str) -> bool:
            raise RuntimeError("store gone")

        r.releaser.end = broken
        await r.ask()
        await r.releaser.settle()
        assert (await r.local_session()).state == "stopping"
        assert any(line.endswith(f"release_end_failed session_id={MAIN} error=RuntimeError") for line in r.pk.lines)

    go(rig, tmp_path, body)


def test_a_failing_transition_takes_the_leaving_mark_back(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(r: R) -> None:
        async def refused(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("no")

        monkeypatch.setattr("agent_runner.sessions.records.advance", refused)
        with pytest.raises(RuntimeError):
            await r.ask()
        assert r.moves.leaving == {}
        assert not r.pk.deliverer.lock(MAIN).locked()

    go(rig, tmp_path, body)


def test_a_device_without_work_vms_or_subagents_decides_as_well(rig: Rig, tmp_path: Path) -> None:
    """Without `WorkVms` and without the subagent controller only the other conditions count: a session between
    turns is released, and a turn is never cut (there is no start to wait for)."""

    async def body(r: R) -> None:
        bare = Releaser(r.pk.kit.session_env, deliverer=r.pk.deliverer, turns=None, workvms=None, calls=Calls(None))
        prompt = await r.turn()
        await bare.handle(Request(MAIN, "device_short", 60, True, prompt, ASKED))
        assert r.why() == ["no_start"]
        await r.pk.journal(MAIN, state="idle")
        await bare.handle(Request(OTHER, "device_short", 60, False, None, ASKED))
        bare.answered.clear()
        await bare.handle(Request(MAIN, "device_short", 60, False, None, ASKED))
        await bare.settle()
        assert await r.answers() == [(MAIN, BUSY), (MAIN, RELEASING)]

    go(rig, tmp_path, body)


def test_the_releaser_is_built_once_per_daemon_and_the_step_skips_a_state_without_desired(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`releaser_for` builds the releaser over the daemon's delivery, subagent turns, work VMs and calls once; the
    reconcile step 62 runs it with the desired state and skips a run without one."""
    from agent_runner.prompts import reconcile as step  # noqa: PLC0415
    from agent_runner.subagents import controller  # noqa: PLC0415
    from agent_runner.workvm import journal as workvm_journal  # noqa: PLC0415
    from agent_runner.workvm import service  # noqa: PLC0415

    async def body(r: R) -> None:
        monkeypatch.setattr(service, "workvms_for", lambda _context: r.vms)
        monkeypatch.setattr(workvm_journal, "calls_for", lambda _context: r.calls)
        monkeypatch.setattr(controller, "controller_for", lambda _context: None)
        # a hub without `capacity_move`: the step builds nothing (an older hub asks nothing, nothing is sent)
        await step.release_step(SimpleNamespace(desired={"sessions": []}, context=r.env.context))  # type: ignore[arg-type]
        assert release.existing(r.env.context) is None
        # a hub that sends only `queue_move` (ADR-953) asks for releases as well: the step builds the releaser
        queued = {"queue_move": {"api": 1}, "sessions": []}
        await step.release_step(SimpleNamespace(desired=queued, context=r.env.context))  # type: ignore[arg-type]
        assert release.existing(r.env.context) is not None
        built = release.releaser_for(r.env.context)
        assert built is not None
        assert release.releaser_for(r.env.context) is built
        assert (built.deliverer, built.turns, built.workvms, built.calls) == (r.pk.deliverer, None, r.vms, r.calls)
        # what a move would lose is asked of the checkpoints, before and under the locks
        asked: list[tuple[Any, ...]] = []

        async def holds(context: Any, session: Any, *, fresh: bool) -> str:
            asked.append((context, session, fresh))
            return "workspace_incomplete"

        async def kept(context: Any, session: Any) -> str:
            asked.append((context, session))
            return "checkpoint_due"

        monkeypatch.setattr(leaving, "holds", holds)
        monkeypatch.setattr(leaving, "kept", kept)
        local = await r.local_session()
        assert built.saved is not None
        assert built.kept is not None
        assert await built.saved(local, fresh=True) == "workspace_incomplete"
        assert await built.kept(local) == "checkpoint_due"
        assert asked == [(r.env.context, local, True), (r.env.context, local)]
        await step.release_step(SimpleNamespace(desired=None, context=r.env.context))  # type: ignore[arg-type]
        await step.release_step(
            SimpleNamespace(desired={"capacity_move": {"api": 1}, "sessions": []}, context=r.env.context)  # type: ignore[arg-type]
        )
        delattr(r.env.context, release.ATTRIBUTE)
        monkeypatch.setattr(controller, "controller_for", lambda _context: SimpleNamespace(turns=r.turns))
        rebuilt = release.releaser_for(r.env.context)
        assert rebuilt is not None
        assert rebuilt.turns is r.turns
        bare = SimpleNamespace(identity=None)  # not enrolled: no delivery
        assert release.releaser_for(bare) is None
        assert [item.order for item in step.STEPS] == [60, 62]
        await step.release_step(SimpleNamespace(desired={"sessions": []}, context=bare))  # type: ignore[arg-type]
        # a hub with `capacity_move` while the device is not enrolled: no releaser, nothing done
        asking = {"capacity_move": {"api": 1}, "sessions": []}
        await step.release_step(SimpleNamespace(desired=asking, context=bare))  # type: ignore[arg-type]
        assert release.existing(bare) is None

    go(rig, tmp_path, body)


# -- helpers -------------------------------------------------------------------------------------------------------


async def insert_operation(r: R, op_type: str, state: str, sid: str = MAIN) -> str:
    """A row of `runner.operation` of the session recorded now (since the turn began)."""
    operation_id = str(uuid.uuid4())
    row = await r.pk.vm()
    async with r.env.pool.connection() as conn:
        await op_records.insert(
            conn,
            operation_id=operation_id,
            pending_id=str(uuid.uuid4()),
            session_id=sid,
            task_id=TASK,
            wg_id=WG,
            org_id=ORG,
            vm_id=row.id,
            op_type=op_type,
            params={},
            requested_at="2026-11-21T12:00:00.000Z",
            idempotency_key=None,
            local_error=None,
            actor_id=None,
        )
        if state != "received":
            await conn.execute("UPDATE runner.operation SET state = %s WHERE id = %s", (state, operation_id))
    return operation_id


async def journal_call(r: R, tool: str, arguments: dict[str, Any], *, sid: str = MAIN) -> dict[str, Any]:
    """A `workvm.call` of the session through the real journal handler and the daemon's `Calls`; its answer."""
    from agent_runner.workvm import journal as workvm_journal  # noqa: PLC0415

    if not isinstance(getattr(r.env.context, workvm_journal.ATTRIBUTE, None), Calls):
        setattr(r.env.context, workvm_journal.ATTRIBUTE, Calls(r.vms))
    pending = str(uuid.uuid4())
    body = {"pending_id": pending, "tool": tool, "arguments": arguments}
    record = JournalRecord(
        seq=next(SEQS), ts="2026-11-21T12:00:01.000Z", session_id=sid, kind=workvm_journal.KIND, body=body
    )
    reader = VmJournal(r.pk.kit.session_env, await r.pk.vm(), handlers=workvm_journal.HANDLERS)
    await reader.handle([record])
    calls = workvm_journal.calls_for(r.env.context)
    await asyncio.wait_for(asyncio.gather(*calls.tasks), 5)
    return dict(r.guest.answered)[pending]


async def marks(r: R) -> list[str]:
    """The marks of sessions released or cut here (`moving.mark`)."""
    async with r.env.pool.connection() as conn:
        cur = await conn.execute("SELECT key FROM runner.sync_state WHERE key LIKE 'moving\\_%' ORDER BY key")
        return [str(row[0]) for row in await cur.fetchall()]


async def journal_operation(r: R, op_type: str, sid: str = MAIN) -> str:
    """An `operation.request` of the session through the real journal handler."""
    operation_id = str(uuid.uuid4())
    body = {
        "pending_id": str(uuid.uuid4()),
        "operation_id": operation_id,
        "type": op_type,
        "params": {},
        "requested_at": "2026-11-21T12:00:00.000Z",
        "local_check": "passed",
    }
    record = JournalRecord(
        seq=next(SEQS), ts="2026-11-21T12:00:01.000Z", session_id=sid, kind=op_journal.KIND, body=body
    )
    reader = VmJournal(r.pk.kit.session_env, await r.pk.vm(), handlers=op_journal.HANDLERS)
    await reader.handle([record])
    return operation_id
