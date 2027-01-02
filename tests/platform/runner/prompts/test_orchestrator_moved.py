"""U-RUN-prompts (ADR-320 section 4, 05-runner.md section 17.7): a web prompt reaches the hosted orchestrator's session
whatever its VM went through. Real: the store, the inbox (signed prompt events), the `Deliverer` with its resume, the
session journal, the outbox (each item checked against its contract) and the orchestrator area's measure and restore;
doubles: the VM manager (`FakeVms`) and a guest that takes prompts and the orchestrator's state.

- After the golden switch (the pause keeps the state, the VM is replaced) and after a VM made anew (the old one set
  aside after a failed restart, HOT-34), a web prompt resumes the paused session on the new VM - also while the claim is
  missing there (the 08:57 case of 2026-12-12: the prompt woke the session). It waits there (`orchestrator.gate`): the
  session becomes idle without it, the claim is reported missing, the hub's order restores it into the new VM, and only
  then the prompts are handed over, in their order and once each - although the hub and this device still store
  `claimed` from the former VM when the session is back (production 2026-12-26: two prompts were answered without the
  orchestrator's tools before the restore).
- With a guest of before the change `ORCHESTRATOR-RESTORE-GATE`, or a hub that names no rule, the prompt goes over at
  once, as before.
- A restore that does not come ends the hold after the hub's time, a lost claim at once: the prompt is handed over with
  a sentence that names since when the tools are missing. A restart of the runner does not start the time again, and a
  runner without a device state yet holds the prompt of a moved orchestrator.
"""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_runner.guestlink.errors import GuestRefused
from agent_runner.orchestrator import gate, moves
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.orchestrator.env import OrchestratorEnv
from agent_runner.orgs.keys import store_scope_key
from agent_runner.prompts.deliver import Deliverer
from agent_runner.sessions import records
from agent_runner.vm import records as vm_records

from ..reconcile.rig import Rig
from ..sessions.kit import OTHER_VM, OWNER, session_id
from .kit import PKit, PromptGuest, add_prompt, pull, run, setup

PAIRING = "01a22cdd-9c7d-7aaa-b550-0000000000c1"
AT = "2026-11-21T12:00:02.000Z"
HOLD = 180
RULE = {"hold_s": HOLD, "since": None}
"""What the hub names while the agent is active (`agent_hub.agents.hosted.prompt_gate`), also while it still stores the
claim of the former VM."""
SINCE = "2026-11-21T11:58:00.000Z"


@dataclass
class OrchestratorGuest(PromptGuest):
    """`PromptGuest` with the orchestrator's export and import (`claimed`: the guest of the session's current VM serves
    the orchestrator; a new VM's guest does not, until the state is imported)."""

    claimed: bool = True
    imports: list[str] = field(default_factory=list)

    async def orchestrator_export(self, sid: str) -> dict[str, Any]:
        self._call("orchestrator_export", sid)
        if not self.claimed:
            raise GuestRefused("orchestrator", 409, "state_conflict")
        return {"pairing_id": PAIRING, "files": {"agent.key": "a2V5"}}

    async def orchestrator_import(self, sid: str, state: dict[str, Any]) -> None:
        self._call("orchestrator_import", (sid, state))
        self.claimed = True


class Hub:
    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        raise AssertionError(f"no hub request expected: {method} {target}")


def _entry(pk: PKit, sid: str, **changes: Any) -> None:
    """The next device state: the session's entry with `changes`."""
    desired = pk.kit.session_env.desired
    assert desired is not None
    entries = [{**item, **changes} if item["session_id"] == sid else item for item in desired["sessions"]]
    pk.kit.session_env.desired = {**desired, "sessions": entries}


async def _guest_changes(env: Any, *names: str) -> None:
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(names),))


async def _orchestrator(env: Any, pk: PKit, sid: str) -> OrchestratorEnv:
    """The orchestrator area over the kit's session environment, the session handed over with `PAIRING`, the owner's
    credential key on the device and the hub's marks `orchestrator_kept` and `orchestrator_gate` on the session."""
    found = OrchestratorEnv(
        sessions=pk.kit.session_env,
        hub=Hub(),
        signing_key=None,  # type: ignore[arg-type]
        hub_url="https://hub.example.org",
        hub_key="A" * 43,
        platform_root_key=None,
    )
    async with pk.kit.session_env.transaction() as conn:
        await orchestrator_store.register(conn, sid, PAIRING, found.now())
        await orchestrator_store.handed_over(conn, sid, found.now())
        await store_scope_key(conn, pk.kit.session_env.storage_key, ("cred", OWNER, 1), bytes(range(32)), source="wrap")
    _entry(pk, sid, orchestrator_kept=True, orchestrator_gate=RULE)
    return found


async def _claims(env: Any) -> list[tuple[str, bool, str | None]]:
    """The `orchestrator_claim` items of the real outbox, in order."""
    from agent_runner.sync.outbox import open_item  # noqa: PLC0415

    async with env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT origin_seq, body_ct FROM runner.outbox WHERE item_kind = %s ORDER BY origin_seq", (moves.ITEM,)
        )
        rows = await cur.fetchall()
    found = []
    for seq, ct in rows:
        body = open_item(env.sync.storage_key, int(seq), moves.ITEM, bytes(ct))
        found.append((body["claim"], body["kept"], body["outcome"]))
    return found


async def _web_prompt(env: Any, pk: PKit, sid: str, seq: int, text: str) -> str:
    """A web prompt of the owner, pulled, routed to the session and delivered; it is accepted by the session's agent."""
    event_id = add_prompt(env, seq, f"web{seq}", text=text)
    await pull(env)
    await pk.route(sid, seq, event_id)
    await pk.deliverer.advance(sid)
    return event_id


async def _accepted(pk: PKit, sid: str, event_id: str, *, resumed: bool) -> None:
    if resumed:
        for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
            await pk.journal(sid, state=state, at=AT)
    await pk.journal(sid, state="prompt_accepted", prompt_id=event_id, at=AT)
    assert (await pk.session(sid)).state == "working"
    assert (await pk.row(event_id)).state == "accepted"


async def _moved_and_held(env: Any, pk: PKit, orch: OrchestratorEnv, sid: str, old: str) -> None:
    """The paused session's VM `old` is gone: a web prompt resumes it on a new VM and waits there until the claim is
    restored; a second one waits behind it; both are handed over in order, once each."""
    guest = pk.guest
    assert isinstance(guest, OrchestratorGuest)
    guest.claimed = False  # the guest of the new VM serves no orchestrator yet
    senv, ticks = pk.kit.session_env, itertools.count()
    start = senv.wall()
    senv.wall = lambda: start + next(ticks) / 1000  # a real clock moves on: only the first question starts the hold
    first = await _web_prompt(env, pk, sid, 1, "Was läuft gerade?")
    session = await pk.session(sid)
    assert session.vm_id not in (None, old)
    # resumed for the prompt but without it: the reason lets the session become idle, so that its claim is measured
    assert (session.state, session.resume_reason) == ("resuming", records.PLATFORM_WAKE)
    await pk.advance(sid)  # on its way back: not resumed again
    creates = [value for name, value in guest.calls if name == "create_session"]
    assert [(create["session_id"], "initial_prompt" in create) for create in creates] == [(sid, False)]
    for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
        await pk.journal(sid, state=state, at=AT)
    assert (await pk.session(sid)).state == "idle"
    # the device's own row and the hub's rule still speak of the claim in the former VM: it confirms nothing here
    async with env.pool.connection() as conn:
        row = await orchestrator_store.get(conn, sid)
    assert row is not None
    assert row.claim == "claimed"
    second = await _web_prompt(env, pk, sid, 2, "Und jetzt?")
    assert guest.texts() == []
    assert await pk.rows(sid) == {first: "pending", second: "pending"}
    # the runner measures the claim in the new VM: missing, the state kept here
    assert await moves.step(orch) == ["not_claimed"]
    assert (await _claims(env))[-1] == ("missing", True, None)
    _entry(pk, sid, orchestrator_gate={**RULE, "since": SINCE})
    await pk.advance(sid)
    assert guest.texts() == []
    assert sum("orchestrator_held" in line for line in pk.lines) == 1  # said once per prompt
    assert sum("orchestrator_gate held" in line for line in pk.lines) == 1
    # the hub orders the restore: the new guest takes the same orchestrator, and the prompts follow
    assert await moves.restore_ordered(orch, sid, PAIRING) == "restored"
    assert (await _claims(env))[-1] == ("claimed", True, "restored")
    assert (await moves.saved_state(orch, sid))["vm_id"] == session.vm_id  # type: ignore[index]
    await pk.advance(sid)
    assert guest.sent() == [first]
    await _accepted(pk, sid, first, resumed=False)
    await pk.journal(sid, state="idle", at=AT)
    await pk.advance(sid)
    await _accepted(pk, sid, second, resumed=False)
    assert guest.sent() == [first, second]
    assert guest.texts() == ["Was läuft gerade?", "Und jetzt?"]
    assert not any("not available in this session" in str(line) for line in guest.speakers())
    assert (await pk.session(sid)).vm_id == session.vm_id
    assert await moves.step(orch) == ["unchanged"]


async def _switched(env: Any) -> tuple[PKit, OrchestratorEnv, str]:
    """The idle orchestrator session was paused for the golden switch and its VM replaced; no prompt came yet."""
    pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
    await _guest_changes(env, gate.GUEST.name)
    sid = await pk.add_session(state="idle")
    orch = await _orchestrator(env, pk, sid)
    old = (await pk.vm()).id
    assert await moves.step(orch) == ["saved"]
    assert await pk.deliverer.pause([sid]) == {sid: True}
    await vm_records.update(env.pool, old, state="deleted")
    pk.name_vm(sid, OTHER_VM)
    assert isinstance(pk.guest, OrchestratorGuest)
    pk.guest.claimed = False
    return pk, orch, sid


async def _back(pk: PKit, sid: str) -> None:
    for state in ("sandbox_ready", "agent_starting", "prompt_delivering"):
        await pk.journal(sid, state=state, at=AT)
    assert (await pk.session(sid)).state == "idle"


async def _moved_and_reached(env: Any, pk: PKit, orch: OrchestratorEnv, sid: str, old: str) -> None:
    """As `_moved_and_held` with a guest of before the change (or an older hub): the first web prompt is handed over at
    once, the claim is reported missing and restored on the hub's order, and the next web prompt runs there."""
    guest = pk.guest
    assert isinstance(guest, OrchestratorGuest)
    guest.claimed = False  # the guest of the new VM serves no orchestrator yet
    first = await _web_prompt(env, pk, sid, 1, "Was läuft gerade?")
    session = await pk.session(sid)
    assert session.vm_id is not None
    assert session.vm_id != old
    create = next(value for name, value in guest.calls if name == "create_session")
    assert create["session_id"] == sid
    assert guest.texts() == ["Was läuft gerade?"]
    await _accepted(pk, sid, first, resumed=True)
    # the runner measures the claim in the new VM: missing, the state kept here
    assert await moves.step(orch) == ["not_claimed"]
    assert (await _claims(env))[-1] == ("missing", True, None)
    # the hub orders the restore: the new guest takes the same orchestrator
    assert await moves.restore_ordered(orch, sid, PAIRING) == "restored"
    assert guest.claimed
    assert (await _claims(env))[-1] == ("claimed", True, "restored")
    assert (await moves.saved_state(orch, sid))["vm_id"] == session.vm_id  # type: ignore[index]
    # the session ends its turn; the next web prompt runs on the new VM with the orchestrator claimed
    await pk.journal(sid, state="idle", at=AT)
    second = await _web_prompt(env, pk, sid, 2, "Und jetzt?")
    assert guest.texts() == ["Was läuft gerade?", "Und jetzt?"]
    await _accepted(pk, sid, second, resumed=False)
    assert (await pk.session(sid)).vm_id == session.vm_id
    assert await moves.step(orch) == ["unchanged"]


@pytest.mark.parametrize("case", ["held", "older_guest", "older_hub"])
def test_a_web_prompt_reaches_the_orchestrator_after_the_golden_switch(rig: Rig, case: str) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
        await _guest_changes(env, *([] if case == "older_guest" else [gate.GUEST.name]))
        sid = await pk.add_session(state="idle")
        orch = await _orchestrator(env, pk, sid)
        old = (await pk.vm()).id
        assert await moves.step(orch) == ["saved"]
        assert await _claims(env) == [("claimed", True, None)]
        # the golden switch pauses the idle hosted orchestrator (its state is kept) and replaces its VM
        assert await pk.deliverer.pause([sid]) == {sid: True}
        assert (await pk.session(sid)).state == "suspended"
        await vm_records.update(env.pool, old, state="deleted")
        pk.name_vm(sid, OTHER_VM)
        if case == "older_hub":
            _entry(pk, sid, orchestrator_gate=None)
        await (_moved_and_held if case == "held" else _moved_and_reached)(env, pk, orch, sid, old)

    run(rig, body)


def test_a_web_prompt_reaches_the_orchestrator_after_its_vm_was_made_anew(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
        await _guest_changes(env, gate.GUEST.name)
        sid = await pk.add_session(state="idle")
        orch = await _orchestrator(env, pk, sid)
        old = (await pk.vm()).id
        assert await moves.step(orch) == ["saved"]
        await pk.set_state(sid, "suspended")
        # the VM was stopped while the session was paused; its restart failed and it was set aside (HOT-34)
        await vm_records.update(env.pool, old, state="stopped")
        assert await vm_records.mark_broken(env.pool, old, "lima_timeout", orch.now())
        pk.name_vm(sid, OTHER_VM)
        await _moved_and_held(env, pk, orch, sid, old)
        assert session_id(1) == sid

    run(rig, body)


def test_a_restore_that_does_not_come_ends_the_hold_with_a_sentence(rig: Rig) -> None:
    """The bound: until `hold_s` after the first held prompt nothing is handed over, also by a runner that started
    again; then both prompts go, in order and once, and each names since when the tools are missing."""

    async def body(env: Any) -> None:
        pk, orch, sid = await _switched(env)
        senv = pk.kit.session_env
        start = senv.wall()
        first = await _web_prompt(env, pk, sid, 1, "Was läuft gerade?")
        await _back(pk, sid)
        assert await moves.step(orch) == ["not_claimed"]
        _entry(pk, sid, orchestrator_gate={**RULE, "since": SINCE})
        senv.wall = lambda: start + HOLD - 1
        pk.deliverer = Deliverer(senv, idle_seconds=3600)  # the runner started again: the time goes on
        await pk.advance(sid)
        assert pk.guest.sent() == []
        senv.wall = lambda: start + HOLD
        await pk.advance(sid)
        assert pk.guest.sent() == [first]
        [line] = pk.guest.speakers()
        assert line is not None
        assert line.endswith(gate.NOTICE.format(since=SINCE))
        told = f"orchestrator_gate without_tools session_id={sid} prompt_id={first} since={SINCE}"
        assert any(told in text for text in pk.lines)
        await _accepted(pk, sid, first, resumed=False)
        await pk.journal(sid, state="idle", at=AT)
        second = await _web_prompt(env, pk, sid, 2, "Und jetzt?")
        assert pk.guest.sent() == [first, second]
        # the restore came after all: the next prompt goes as ever
        await _accepted(pk, sid, second, resumed=False)
        await pk.journal(sid, state="idle", at=AT)
        assert await moves.restore_ordered(orch, sid, PAIRING) == "restored"
        third = await _web_prompt(env, pk, sid, 3, "Und nun?")
        assert pk.guest.sent() == [first, second, third]
        assert "not available in this session" not in str(pk.guest.speakers()[-1])

    run(rig, body)


def test_a_pause_starts_the_time_of_the_hold_anew(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk, _orch, sid = await _switched(env)
        senv = pk.kit.session_env
        start = senv.wall()
        first = await _web_prompt(env, pk, sid, 1, "Was läuft gerade?")
        await pk.set_state(sid, "suspended")
        senv.wall = lambda: start + 10 * HOLD
        await pk.advance(sid)
        assert (await pk.session(sid)).resume_reason == records.PLATFORM_WAKE
        await _back(pk, sid)
        senv.wall = lambda: start + 11 * HOLD - 1
        await pk.advance(sid)
        assert pk.guest.sent() == []
        senv.wall = lambda: start + 11 * HOLD
        await pk.advance(sid)
        assert pk.guest.sent() == [first]

    run(rig, body)


def test_a_resume_for_a_prompt_that_waited_for_another_one_keeps_the_hold(rig: Rig) -> None:
    """Two callers read the moved session `suspended` and resume it for a prompt at the same moment: the guest gets one
    request, and the caller that waited is told to try again instead of handing its prompt over without the tools."""

    async def body(env: Any) -> None:
        pk, _orch, sid = await _switched(env)
        stale = await pk.session(sid)
        resumer = pk.deliverer.resumer
        assert list(await asyncio.gather(resumer.resume(stale), resumer.resume(stale))) == ["resumed", "retry"]
        assert pk.guest.names().count("create_session") == 1
        session = await pk.session(sid)
        assert (session.state, session.resume_reason) == ("resuming", records.PLATFORM_WAKE)
        await _back(pk, sid)

    run(rig, body)


def test_a_lost_claim_holds_nothing_and_every_prompt_names_it(rig: Rig) -> None:
    """The hub revoked the agent (`hold_s` 0): no restore comes any more, so the prompt that resumes the session goes
    over at once with the sentence."""

    async def body(env: Any) -> None:
        pk, _orch, sid = await _switched(env)
        _entry(pk, sid, orchestrator_gate={"hold_s": 0, "since": SINCE})
        first = await _web_prompt(env, pk, sid, 1, "Was läuft gerade?")
        assert (await pk.session(sid)).resume_reason is None  # resumed with its prompt
        assert pk.guest.sent() == [first]
        [line] = pk.guest.speakers()
        assert line is not None
        assert line.endswith(gate.NOTICE.format(since=SINCE))
        await _accepted(pk, sid, first, resumed=True)

    run(rig, body)


def test_a_runner_without_a_device_state_yet_holds_the_prompt_of_a_moved_orchestrator(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk, orch, sid = await _switched(env)
        await _web_prompt(env, pk, sid, 1, "Was läuft gerade?")
        await _back(pk, sid)
        senv = pk.kit.session_env
        known, senv.desired = senv.desired, None
        senv.wall = lambda: 1e10  # no rule known: no time to run out either
        await pk.advance(sid)
        assert pk.guest.sent() == []
        senv.desired = known
        assert await moves.restore_ordered(orch, sid, PAIRING) == "restored"
        await pk.advance(sid)
        assert pk.guest.texts() == ["Was läuft gerade?"]

    run(rig, body)
