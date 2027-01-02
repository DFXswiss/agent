"""The wake of an idle main session for a subagent, an operation or a person's open step it waits for (05-runner.md
section 9).

A ping reaches a session only with the answer of its next hook (`agent_guest.pings`); an idle session never makes one,
so a session that waits for a subagent's turn or a pending operation had to keep asking. Instead a main session
(depth 0) with nothing else to do ends its turn - the answers it waits with say so (`pings.note`) - and the platform
hands it a prompt when the thing it waits for is done:

1. **Candidates** (`_CANDIDATES`): the stored `subagent.finished` and `operation.finished` pings themselves
   (`runner.ping`), and the `whiteboard.entry` ping of an open step the session recorded with `person.request` once the
   person closed it (`STEP`; an entry on its whiteboard alone wakes nobody), that are not delivered (a session that was
   working when one came sees it with its next tool call and needs no wake), younger than `WINDOW_S`, of a main session
   (depth 0; a subagent keeps waiting with `wait_seconds`) that is `idle` or `suspended`. Never a ping stored with
   `wake` false (`runner.ping.wake`, runner migration `20261210102738_wait_wake`: the end of a child whose VM moved,
   `FinishedPing.wake` - the ping of its last turn told the parent of that turn already), one of an operation of the
   class `ask` (`ASK`: the person's answer comes as a prompt anyway), one whose wake the guest accepted, or one of an
   operation a working mode's driver requested and wakes for itself (`modes.drivers.wake`, `_driven`). Nor one the
   hub's turn rules of a mode on for the task leave quiet (`runner.task_mode.turns`: an operation it named quiet, a
   child the session stopped itself; `_CANDIDATES`): in the coordinator mode the hub's next job is the session's next
   turn.
   A task whose hand-back no job of the hub continues gets no turn rules (ADR-1417 addendum "The hand-back"), so
   every such ping wakes it as for every task.
2. **Hand over** (`hand_over`): at once by the notifiers (`expect`, after `subagent_finished.notify` and
   `op_finished.notify` stored the ping) only to an `idle` session; else - and again - by each reconcile run
   (`run_once`), so a `suspended` session is resumed only there and the notifiers' loops (the subagent controller's
   tick, the operation pipeline) never wait for a resume. Under the session's lock, while the ping is a candidate, no
   instruction of a person waits for the session (`prompts.wake.instruction_waits`: that instruction's turn shows the
   ping) and no credit or model pause holds it (`billing.pause.deferred`), a suspended session is resumed
   (`prompts.wake.wake_vm`); right before the guest gets `TEXTS[kind]` with the sender line `speaker.PLATFORM_WAIT`,
   the wake is stored as a prompt of the platform (`runner.platform_prompt`, cause `wait`, a stable ID per ping,
   `wake_id`) with the person of the session's last turn while that person still writes in its workgroup, and its
   typed flag (`acting.continue_turn`, ADR-636). So a row exists only for a wake whose hand-over was attempted, and its
   turn is reported as the platform's. A repeated attempt is the same prompt. One reconcile run wakes a session once:
   the turn shows the other pings with its next tool call. A wake that waits at the guest shares its turn with the
   other notices waiting there (ADR-5761).
3. **Bounds**: a wake that cannot be handed over now is tried again by the reconcile runs only while its ping is younger
   than `WINDOW_S`; after that the ping stays the fallback (the session sees it with its next prompt). So it is for a
   `suspended` session whose device has no room for its VM: it stays `suspended` (`resume.NO_ROOM`). An accepted wake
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
from agent_runner.pings.note import ASK, OPERATION, SUBAGENT
from agent_runner.pings.send import stable_ping_id
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.wake import instruction_waits, wake_vm
from agent_runner.sessions import records

CAUSE = "wait"
"""The cause of the wake as a prompt of the platform (`credentials.acting.continuation`, migration
`20261210102738_wait_wake`)."""
KIND = "session.wake"
STEP = "whiteboard.entry"
"""The hub's ping that also says a person closed an open step of the session (`_CANDIDATES`, ADR-2911)."""
TEXTS = {
    SUBAGENT: "A turn of your subagent {ref} ended. Read its answer with get_subagent_result and continue.",
    OPERATION: "Operation {ref} finished. Read its result with get_operation and continue.",
    STEP: "The open step {ref} you recorded for a person was closed. Read its task with get_task and its whiteboard"
    " with get_whiteboard (level task) and continue with what waited for it.",
}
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


_CANDIDATES = (
    "SELECT g.id::text, g.session_id::text, g.kind, g.ref::text FROM runner.ping g"
    " JOIN runner.session s ON s.id = g.session_id WHERE g.kind = ANY(%(kinds)s) AND g.wake AND g.delivered_at IS NULL"
    " AND s.depth = 0 AND s.state = ANY(%(free)s) AND g.created_at > now() - make_interval(secs => %(window)s)"
    " AND NOT EXISTS (SELECT 1 FROM runner.operation o WHERE g.kind = %(operation)s AND o.id = g.ref"
    " AND o.type = ANY(%(ask)s))"
    " AND NOT EXISTS (SELECT 1 FROM runner.task_mode m WHERE m.task_id = s.task_id AND m.turns IS NOT NULL"
    " AND (EXISTS (SELECT 1 FROM runner.operation q WHERE g.kind = %(operation)s AND q.id = g.ref"
    " AND m.turns->'quiet_operations' ? q.type)"
    " OR (g.kind = %(subagent)s AND m.turns->>'wake_on_stopped_child' = 'false' AND EXISTS (SELECT 1"
    " FROM runner.operation q WHERE q.session_id = g.session_id AND q.type = 'subagent.stop'"
    " AND q.params->>'session_id' = g.ref::text AND NOT q.state = ANY(%(refused)s)))))"
    " AND (g.kind <> %(step)s OR EXISTS (SELECT 1 FROM runner.operation p WHERE p.task_id = s.task_id"
    " AND p.session_id = g.session_id AND p.type = 'person.request'"
    " AND p.registration->'person_request'->>'task_id' = g.ref::text))"
)
"""The pings that may wake their session (module docstring, step 1): a ping of a wanted kind that may wake, not
delivered, younger than `WINDOW_S`, of an idle or suspended main session, and not of an operation of the class `ask`.
Nor, as the hub's turn rules of a mode on for the task say (`runner.task_mode.turns`, `agent_hub.coordinator.turns`,
ADR-1417 addendum of 2026-12-21), the end of an operation the hub named quiet (`quiet_operations`) or, with
`wake_on_stopped_child` false, the end of a child the session stopped itself: in the coordinator mode such a turn
would only hold back the hub's next job (task 01a2977e, 2026-12-21 07:43Z). The ping stays and the session sees it
with its next prompt.
A `whiteboard.entry` ping wakes only when its reference is the task of an open step the session itself recorded
(`person.request`): the hub names that task when the person closed it, and the entry otherwise
(`agent_hub.notifications.rules`).
A task whose hand-back no job of the hub continues gets no turn rules (ADR-1417 addendum "The hand-back")."""
REFUSED = ("rejected", "denied", "duplicate", "failed", "expired")
"""Operation states that did nothing: a refused `subagent.stop` stopped no child."""


def _params(**extra: object) -> dict[str, object]:
    return {
        "kinds": sorted(TEXTS),
        "free": sorted(FREE),
        "window": WINDOW_S,
        "operation": OPERATION,
        "subagent": SUBAGENT,
        "step": STEP,
        "ask": sorted(ASK),
        "refused": list(REFUSED),
        **extra,
    }


async def _held(conn: AsyncConnection[Any], ping_id: str, kind: str, ref: str) -> bool:
    """The guest accepted the wake already, or a working mode's driver wakes the session for the operation itself."""
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM runner.platform_prompt WHERE prompt_id = %s AND accepted_at IS NOT NULL)",
        (wake_id(ping_id),),
    )
    found = await cursor.fetchone()
    return bool(found and found[0]) or (kind == OPERATION and await _driven(conn, ref))


async def _store(context: Any, conn: AsyncConnection[Any], session_id: str, ping_id: str) -> None:
    """The wake of the ping as a prompt of the platform, with the person of the session's last turn while that person
    still writes in the session's workgroup, and its typed flag: the wake of a typed turn is a typed turn again, whose
    writer is never named as a co-author or passed on (module docstring, step 2; `acting.continue_turn`, ADR-636)."""
    await acting.continue_turn(context, conn, session_id=session_id, prompt_id=wake_id(ping_id), cause=CAUSE)


async def expect(context: Any, session_id: str, ping_id: str, kind: str, ref: str) -> bool:
    """Hand the wake of the ping over at once to an `idle` session (module docstring, step 2); True when it was handed
    over. Any other session is left to the reconcile run (`run_once`): a resume never runs in the notifier's loop."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return False
    async with deliverer.env.transaction() as conn:
        session = await records.get(conn, session_id)
    if session is None or session.state != "idle":
        return False
    return await hand_over(deliverer, session_id, ping_id, kind, ref)


async def _due(deliverer: Any, session_id: str, ping_id: str, kind: str, ref: str) -> bool:
    """Whether the wake of the ping may be handed over now (module docstring, steps 1 and 2)."""
    env = deliverer.env
    async with env.transaction() as conn:
        cursor = await conn.execute(
            _CANDIDATES + " AND g.id = %(ping)s AND g.session_id = %(session)s",
            _params(ping=ping_id, session=session_id),
        )
        if await cursor.fetchone() is None or await _held(conn, ping_id, kind, ref):
            return False
        if await queue.continuation_due(conn, session_id):
            return False  # the provider refused the last turn: its continuation goes first (`model.retry`)
        session = await records.get(conn, session_id)
    assert session is not None  # joined by the candidates in the same transaction
    if credit.deferred(env, session):
        return False
    if await instruction_waits(deliverer, session_id):
        _line(env, f"wake_deferred session_id={session_id} ping_id={ping_id}")
        return False
    return True


async def hand_over(deliverer: Any, session_id: str, ping_id: str, kind: str, ref: str) -> bool:
    """Store the wake of the ping and hand it to the session (module docstring, step 2); True when the guest registered
    it."""
    env = deliverer.env
    prompt_id = wake_id(ping_id)
    async with deliverer.lock(session_id):
        if not await _due(deliverer, session_id, ping_id, kind, ref):
            return False
        row = await wake_vm(deliverer, session_id, waits_for_room=True)
        if row is None:
            return False
        async with env.transaction() as conn:
            await _store(env.context, conn, session_id, ping_id)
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
                    shared=True,
                )
        except (GuestError, RunnerError) as exc:
            _line(env, f"wake_failed session_id={session_id} ping_id={ping_id} code={exc.code}")
            return False
    _line(env, f"woken session_id={session_id} ping_id={ping_id} kind={kind}")
    return True


async def run_once(context: Any) -> int:
    """Hand over the wakes of the pings that may still wake their session (module docstring, steps 2 and 3); the
    number of sessions woken."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return 0
    async with deliverer.env.transaction() as conn:
        cursor = await conn.execute(_CANDIDATES + " ORDER BY g.created_at, g.id", _params())
        rows = await cursor.fetchall()
    woken: set[str] = set()
    for ping_id, session_id, kind, ref in rows:
        if session_id not in woken and await hand_over(deliverer, session_id, ping_id, kind, ref):
            woken.add(session_id)
    return len(woken)
