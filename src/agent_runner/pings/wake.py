"""The wake of an idle main session for a subagent or an operation it waits for (05-runner.md section 9).

A ping reaches a session only with the answer of its next hook (`agent_guest.pings`); an idle session never makes one,
so a session that waits for a subagent's turn or a pending operation had to keep asking. Instead a main session
(depth 0) with nothing else to do ends its turn, and the platform hands it a prompt when the thing it waits for is done:

1. **Expect** (`expect`, called by the notifiers `subagent_finished.notify` and `op_finished.notify` after their ping
   was stored): for a main session that has not ended, the wake is stored as a prompt of the platform
   (`runner.platform_prompt`, cause `wait`, runner migration `0079_wait_wake`) with a stable ID per ping (`wake_id`).
   Never for a subagent session (it keeps waiting with `wait_seconds`), an operation of the class `ask` (`ASK`: the
   person's answer comes as a prompt anyway), an operation a working mode's driver requested and wakes for itself
   (`modes.drivers.wake`, `_driven`), or the end of a child whose VM moved (`FinishedPing.wake` false: the ping of its
   last turn told the parent of that turn already).
2. **Hand over** (`hand_over`: at once to an `idle` session, else - and again - at each reconcile run, `run_once`; a
   `suspended` session is resumed only there, so the notifiers' loops - the subagent controller's tick, the operation
   pipeline - never wait for a resume): under the session's lock, while
   the ping is not delivered (a session that was working when it came sees it with its next tool call and needs no
   wake), the wake was not accepted, the session is `idle` or `suspended`, no instruction of a person waits for it
   (`prompts.wake.instruction_waits`: that instruction's turn shows the ping) and no credit or model pause holds it
   (`billing.pause.deferred`), the wake is stored with the person of the session's last turn while that person still
   writes in its workgroup (`acting.turn_actor`, `acting.still_acting`), a suspended session is resumed for it
   (`prompts.wake.wake_vm`) and the guest gets `TEXTS[kind]` with the sender line `speaker.PLATFORM_WAIT`. Its turn is
   reported as the platform's, as for every prompt of the platform. One reconcile run wakes a session once.
3. **Bounds**: a wake that cannot be handed over now is tried again by the reconcile runs only while its ping is younger
   than `WINDOW_S`; after that the ping stays the fallback (the session sees it with its next prompt). An accepted wake
   is never handed over again (the guest also refuses an accepted prompt ID, `state_conflict`).
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.modes import drivers
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import speaker
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.wake import instruction_waits, wake_vm
from agent_runner.sessions import records

CAUSE = "wait"
"""The cause of the wake as a prompt of the platform (`credentials.acting.continuation`, migration `0079_wait_wake`)."""
KIND = "session.wake"
SUBAGENT = "subagent.finished"
OPERATION = "operation.finished"
TEXTS = {
    SUBAGENT: "A turn of your subagent {ref} ended. Read its answer with get_subagent_result and continue.",
    OPERATION: "Operation {ref} finished. Read its result with get_operation and continue.",
}
ASK = frozenset({"human.question", "human.approval", "person.request", "task.complete"})
"""The operation types of the class `ask` (`agent_hub.profiles.model`): no wake for them."""
FREE = frozenset({"idle", "suspended"})
WINDOW_S = 3600
LINE = speaker.check(speaker.PLATFORM_WAIT)


def wake_id(ping_id: str) -> str:
    """The stable prompt ID of the wake for one ping."""
    return stable_ping_id(KIND, ping_id)


def _line(env: Any, text: str) -> None:
    env.log(f"runner.pings {text}")


async def _driven(conn: AsyncConnection[Any], operation_id: str) -> bool:
    """Whether a working mode's driver wakes the session for this operation itself (its wake is still to be handed over
    or was stored, `modes.drivers.wake`)."""
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM runner.mode_driver WHERE wake_ref = %s::uuid)"
        " OR EXISTS (SELECT 1 FROM runner.platform_prompt WHERE prompt_id = %s::uuid)",
        (operation_id, drivers.wake_id(operation_id)),
    )
    found = await cursor.fetchone()
    return bool(found and found[0])


async def _store(context: Any, conn: AsyncConnection[Any], session_id: str, ping_id: str, person: str | None) -> None:
    """The wake of the ping as a prompt of the platform, with `person` while that person still writes in the session's
    workgroup (None: nobody yet - the hand-over stores the person of the last turn)."""
    actor = await acting.still_acting(context, conn, session_id, person)
    await acting.continuation(conn, session_id=session_id, prompt_id=wake_id(ping_id), actor_id=actor, cause=CAUSE)


async def expect(context: Any, session_id: str, ping_id: str, kind: str, ref: str) -> bool:
    """Store the wake for the ping and hand it over at once to an `idle` session (module docstring, steps 1 and 2);
    True when it was handed over. A `suspended` session is left to the reconcile run (`run_once`)."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return False
    async with deliverer.env.transaction() as conn:
        session = await records.get(conn, session_id)
        if session is None or session.depth != 0 or session.state in records.FINAL:
            return False
        if kind == OPERATION and await _driven(conn, ref):
            return False
        await _store(context, conn, session_id, ping_id, None)
    if session.state != "idle":
        return False
    return await hand_over(deliverer, session_id, ping_id, kind, ref)


async def _due(deliverer: Any, session_id: str, ping_id: str) -> bool:
    """Whether the wake of the ping may be handed over now (module docstring, step 2)."""
    env = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        cursor = await conn.execute(
            "SELECT EXISTS (SELECT 1 FROM runner.ping WHERE id = %s AND session_id = %s AND delivered_at IS NULL)"
            " AND EXISTS (SELECT 1 FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s"
            " AND cause = %s AND accepted_at IS NULL)",
            (ping_id, session_id, wake_id(ping_id), session_id, CAUSE),
        )
        found = await cursor.fetchone()
    if session is None or session.depth != 0 or session.state not in FREE or not (found and found[0]):
        return False
    if credit.deferred(env, session):
        return False
    if await instruction_waits(deliverer, session_id):
        _line(env, f"wake_deferred session_id={session_id} ping_id={ping_id}")
        return False
    return True


async def hand_over(deliverer: Any, session_id: str, ping_id: str, kind: str, ref: str) -> bool:
    """Hand the stored wake of the ping to the session (module docstring, step 2); True when the guest registered it."""
    env = deliverer.env
    prompt_id = wake_id(ping_id)
    async with deliverer.lock(session_id):
        if not await _due(deliverer, session_id, ping_id):
            return False
        row = await wake_vm(deliverer, session_id)
        if row is None:
            return False
        async with env.transaction() as conn:
            await _store(env.context, conn, session_id, ping_id, await acting.turn_actor(conn, session_id))
        try:
            async with await env.client(row) as guest:
                await speaker.register(
                    env,
                    guest,
                    vm_id=row.id,
                    session_id=session_id,
                    prompt_id=prompt_id,
                    text=TEXTS[kind].format(ref=ref),
                    line=LINE,
                )
        except (GuestError, RunnerError) as exc:
            _line(env, f"wake_failed session_id={session_id} ping_id={ping_id} code={exc.code}")
            return False
    _line(env, f"woken session_id={session_id} ping_id={ping_id} kind={kind}")
    return True


async def run_once(context: Any) -> int:
    """Hand over the wakes an earlier attempt could not (module docstring, steps 2 and 3); the number handed over."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return 0
    async with deliverer.env.transaction() as conn:
        cursor = await conn.execute(
            "SELECT g.id::text, g.session_id::text, g.kind, g.ref::text FROM runner.ping g"
            " JOIN runner.session s ON s.id = g.session_id WHERE g.kind = ANY(%s) AND g.delivered_at IS NULL"
            " AND s.depth = 0 AND s.state = ANY(%s) AND g.created_at > now() - make_interval(secs => %s)"
            " ORDER BY g.created_at, g.id",
            (sorted(TEXTS), sorted(FREE), WINDOW_S),
        )
        rows = await cursor.fetchall()
    woken: set[str] = set()
    for ping_id, session_id, kind, ref in rows:
        if session_id not in woken and await hand_over(deliverer, session_id, ping_id, kind, ref):
            woken.add(session_id)
    return len(woken)
