"""U-RUN-prompts (ADR-320 section 4, 05-runner.md section 17.7): a web prompt reaches the hosted orchestrator's session
whatever its VM went through. Real: the store, the inbox (signed prompt events), the `Deliverer` with its resume, the
session journal, the outbox (each item checked against its contract) and the orchestrator area's measure and restore;
doubles: the VM manager (`FakeVms`) and a guest that takes prompts and the orchestrator's state.

- After the golden switch (the pause keeps the state, the VM is replaced) and after a VM made anew (the old one set
  aside after a failed restart, HOT-34), a web prompt resumes the paused session on the new VM - also while the claim is
  missing there (the 08:57 case of 2026-12-12: the prompt woke the session) - the claim is reported missing, the hub's
  order restores it into the new VM, and the next web prompt runs there with the orchestrator claimed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_runner.guestlink.errors import GuestRefused
from agent_runner.orchestrator import moves
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.orchestrator.env import OrchestratorEnv
from agent_runner.orgs.keys import store_scope_key
from agent_runner.vm import records as vm_records

from ..reconcile.rig import Rig
from ..sessions.kit import OWNER, session_id
from .kit import PKit, PromptGuest, add_prompt, pull, run, setup

PAIRING = "01a22cdd-9c7d-7aaa-b550-0000000000c1"
AT = "2026-11-21T12:00:02.000Z"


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


async def _orchestrator(env: Any, pk: PKit, sid: str) -> OrchestratorEnv:
    """The orchestrator area over the kit's session environment, the session handed over with `PAIRING`, the owner's
    credential key on the device and the hub's mark `orchestrator_kept` on the session."""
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
    desired = pk.kit.session_env.desired
    assert desired is not None
    entries = [
        {**item, "orchestrator_kept": True} if item["session_id"] == sid else item for item in desired["sessions"]
    ]
    pk.kit.session_env.desired = {**desired, "sessions": entries}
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


async def _moved_and_reached(env: Any, pk: PKit, orch: OrchestratorEnv, sid: str, old: str) -> None:
    """The paused session's VM `old` is gone: a web prompt resumes it on a new VM while the claim is missing there,
    the claim is reported missing and restored on the hub's order, and the next web prompt runs on the new VM."""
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


def test_a_web_prompt_reaches_the_orchestrator_after_the_golden_switch(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
        sid = await pk.add_session(state="idle")
        orch = await _orchestrator(env, pk, sid)
        old = (await pk.vm()).id
        assert await moves.step(orch) == ["saved"]
        assert await _claims(env) == [("claimed", True, None)]
        # the golden switch pauses the idle hosted orchestrator (its state is kept) and replaces its VM
        assert await pk.deliverer.pause([sid]) == {sid: True}
        assert (await pk.session(sid)).state == "suspended"
        await vm_records.update(env.pool, old, state="deleted")
        await _moved_and_reached(env, pk, orch, sid, old)

    run(rig, body)


def test_a_web_prompt_reaches_the_orchestrator_after_its_vm_was_made_anew(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
        sid = await pk.add_session(state="idle")
        orch = await _orchestrator(env, pk, sid)
        old = (await pk.vm()).id
        assert await moves.step(orch) == ["saved"]
        await pk.set_state(sid, "suspended")
        # the VM was stopped while the session was paused; its restart failed and it was set aside (HOT-34)
        await vm_records.update(env.pool, old, state="stopped")
        assert await vm_records.mark_broken(env.pool, old, "lima_timeout", orch.now())
        await _moved_and_reached(env, pk, orch, sid, old)
        assert session_id(1) == sid

    run(rig, body)
