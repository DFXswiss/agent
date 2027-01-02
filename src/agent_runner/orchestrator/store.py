"""Rows of `runner.orchestrator` (`store/migrations/0031_orchestrator.sql`; 05-runner.md section 17).

Every function runs in the caller's transaction. States: `registered`, `handed_over` (both may relay) and `ended`
(revoked at the hub while the session goes on); `forget` deletes the row once the session ended. `claim` and
`claim_outcome` (migration `20261212103501_orchestrator_claim`) are what this device last reported to the hub of the
claim in the session's VM (`moves`, ADR-320 section 4); a new registration clears them. `confirmed_vm_id`, `held_vm_id`
and `held_since` (migration `orchestrator_gate`) are the VM in which this device last found or put the claim, and since
when the session's prompts are held in another one (`gate`); a new registration clears them as well.
`runner.orchestrator_session` (migration `20270102034527_orchestrator_session`) names every session that is or was the
main orchestrator, for good (`mark`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from psycopg import AsyncConnection

RELAYING = ("registered", "handed_over")
COLUMNS = "session_id::text, pairing_id::text, state, claim, claim_outcome"
"""The columns of a `Pairing`, in its order."""


@dataclass(frozen=True)
class Pairing:
    session_id: str
    pairing_id: str
    state: str
    claim: str | None = None
    """What this device last reported of the claim in the session's VM (`claimed`, `missing`; None: nothing yet)."""
    claim_outcome: str | None = None
    """The outcome of the last hub-ordered restore that went with that report (None: none)."""


def pairing(row: Any) -> Pairing:
    """A `Pairing` of a row read with `COLUMNS`."""
    return Pairing(session_id=row[0], pairing_id=row[1], state=row[2], claim=row[3], claim_outcome=row[4])


async def get(conn: AsyncConnection[Any], session_id: str) -> Pairing | None:
    cur = await conn.execute(f"SELECT {COLUMNS} FROM runner.orchestrator WHERE session_id = %s", (session_id,))
    row = await cur.fetchone()
    return None if row is None else pairing(row)


async def mark(conn: AsyncConnection[Any], session_id: str, at: datetime) -> None:
    """The session becomes the main orchestrator: it keeps this mark for good, also once its row is gone (`forget`), so
    nothing that arrives late asks for a checkpoint of it (05-runner.md section 17.6). A checkpoint under way is not
    stored (`contexts.store.storable`, which waits for the row written first here), and its answer about the workspace
    does not count (the next `due_seq`): a turn of the orchestrator may change files after it was read, and the end of
    that turn makes no request. A request still due ends here, since a session whose takeover failed has no row that
    `forget` would end it with; one marked at the same moment, which cannot see this mark yet, is passed over by all who
    wait for a request (`contexts.store.NEVER_TAKEN`). Its VM and its task stay on this device while it has not ended
    (`contexts.store.checkpoint_holds`).

    A main session that was never due for a checkpoint gets its row here, since nothing makes one later: the ends of its
    turns are noted in it, and `contexts.rest` reports them. A session this device does not know gets none."""
    await conn.execute(
        "INSERT INTO runner.context_session AS c (session_id, task_id, org_id, wg_id, turn_ended)"
        " SELECT s.id, s.task_id, s.org_id, s.wg_id, s.state IN ('idle', 'suspended', 'stopped', 'failed')"
        " FROM runner.session s WHERE s.id = %s AND s.depth = 0"
        " ON CONFLICT (session_id) DO UPDATE SET due_at = NULL, due_seq = c.due_seq + 1",
        (session_id,),
    )
    await conn.execute(
        "INSERT INTO runner.orchestrator_session (session_id, marked_at) VALUES (%s, %s)"
        " ON CONFLICT (session_id) DO NOTHING",
        (session_id, at),
    )


async def register(conn: AsyncConnection[Any], session_id: str, pairing_id: str, at: datetime) -> None:
    """The session's keys are registered at the hub as `pairing_id` (a new registration replaces the pairing)."""
    await mark(conn, session_id, at)
    await conn.execute(
        "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
        " VALUES (%s, %s, 'registered', %s)"
        " ON CONFLICT (session_id) DO UPDATE SET pairing_id = EXCLUDED.pairing_id, state = 'registered',"
        " registered_at = EXCLUDED.registered_at, handed_over_at = NULL, claim = NULL, claim_outcome = NULL,"
        " confirmed_vm_id = NULL, held_vm_id = NULL, held_since = NULL",
        (session_id, pairing_id, at),
    )


async def handed_over(conn: AsyncConnection[Any], session_id: str, at: datetime) -> None:
    await conn.execute(
        "UPDATE runner.orchestrator SET state = 'handed_over', handed_over_at = %s WHERE session_id = %s",
        (at, session_id),
    )


async def reported(
    conn: AsyncConnection[Any], session_id: str, pairing_id: str, claim: str, outcome: str | None
) -> None:
    """The claim and outcome this device reported to the hub for the session's pairing (`moves`)."""
    await conn.execute(
        "UPDATE runner.orchestrator SET claim = %s, claim_outcome = %s WHERE session_id = %s AND pairing_id = %s",
        (claim, outcome, session_id, pairing_id),
    )


@dataclass(frozen=True)
class Serving:
    """What this device knows of the VM that serves a session's orchestrator (`gate`)."""

    state: str
    claim: str | None
    confirmed_vm_id: str | None

    def serves(self, vm_id: str) -> bool:
        """The VM `vm_id` serves the session's orchestrator, or nothing says that it should yet: a pairing not handed
        over, or handed over with no claim reported or confirmed in any VM (a first connection)."""
        if self.state == "registered":
            return True
        if self.state != "handed_over":
            return False
        if self.claim is None and self.confirmed_vm_id is None:
            return True
        return self.claim in (None, "claimed") and self.confirmed_vm_id == vm_id


async def serving(conn: AsyncConnection[Any], session_id: str) -> Serving | None:
    cur = await conn.execute(
        "SELECT state, claim, confirmed_vm_id FROM runner.orchestrator WHERE session_id = %s", (session_id,)
    )
    row = await cur.fetchone()
    return None if row is None else Serving(row[0], row[1], row[2])


async def confirm(conn: AsyncConnection[Any], session_id: str, pairing_id: str, vm_id: str) -> None:
    """The guest of `vm_id` serves the claimed orchestrator of the pairing (`moves`): the hold of the session's prompts
    ends (`gate`). Nothing is written when that is known already."""
    await conn.execute(
        "UPDATE runner.orchestrator SET confirmed_vm_id = %(vm)s, held_vm_id = NULL, held_since = NULL"
        " WHERE session_id = %(session)s AND pairing_id = %(pairing)s"
        " AND (confirmed_vm_id IS DISTINCT FROM %(vm)s OR held_since IS NOT NULL)",
        {"vm": vm_id, "session": session_id, "pairing": pairing_id},
    )


async def held_since(
    conn: AsyncConnection[Any], session_id: str, vm_id: str, now: datetime, *, anew: bool = False
) -> datetime:
    """Since when the session's prompts are held on `vm_id` (`gate`): the stored time, else `now` from here on, also
    with `anew`. The session has a row."""
    cur = await conn.execute(
        "UPDATE runner.orchestrator SET held_vm_id = %(vm)s, held_since = CASE WHEN held_vm_id = %(vm)s"
        " AND held_since IS NOT NULL AND NOT %(anew)s THEN held_since ELSE %(now)s END"
        " WHERE session_id = %(session)s RETURNING held_since",
        {"vm": vm_id, "anew": anew, "now": now, "session": session_id},
    )
    row = await cur.fetchone()
    assert row is not None  # read in the same transaction (`serving`)
    return cast(datetime, row[0])


async def ended(conn: AsyncConnection[Any], session_id: str, pairing_id: str) -> bool:
    """The hub listed `pairing_id` as revoked: the row ends (no relay; still no checkpoint and no idle suspend), and the
    sealed state kept for the pairing is deleted."""
    cur = await conn.execute(
        "UPDATE runner.orchestrator SET state = 'ended' WHERE session_id = %s AND pairing_id = %s AND state <> 'ended'",
        (session_id, pairing_id),
    )
    if cur.rowcount != 1:
        return False
    await conn.execute(
        "DELETE FROM runner.orchestrator_state WHERE session_id = %s AND pairing_id = %s", (session_id, pairing_id)
    )
    return True


async def hold(conn: AsyncConnection[Any], session_id: str, pairing_id: str) -> bool:
    """Whether the session's row is `handed_over` with this pairing; it stays so until the transaction ends.
    The lock is the one of an update, since the caller also confirms the VM in the row (`confirm`): two that share it
    would wait for each other."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.orchestrator WHERE session_id = %s AND pairing_id = %s AND state = 'handed_over'"
        " FOR NO KEY UPDATE",
        (session_id, pairing_id),
    )
    return await cur.fetchone() is not None


async def held(conn: AsyncConnection[Any]) -> set[str]:
    """The pairings of the rows that have not ended (`ended`): only their revocation is still to be carried out."""
    cur = await conn.execute("SELECT pairing_id::text FROM runner.orchestrator WHERE state <> 'ended'")
    return {row[0] for row in await cur.fetchall()}


async def of_ended_sessions(conn: AsyncConnection[Any], parked_after: datetime | None = None) -> list[Pairing]:
    """Rows whose session ended (`stopped`, `failed`) or is unknown on this device. With `parked_after`, a parked row
    stays: a `handed_over` row of a main session that ended after that time and whose state is kept here for its
    pairing - the next main session of its task may take it over (`moves.adopt`, ADR-940 section 7)."""
    cur = await conn.execute(
        "SELECT o.session_id::text, o.pairing_id::text, o.state, o.claim, o.claim_outcome FROM runner.orchestrator o"
        " LEFT JOIN runner.session s ON s.id = o.session_id"
        " WHERE (s.id IS NULL OR s.state IN ('stopped', 'failed')) AND NOT (%(after)s::timestamptz IS NOT NULL"
        " AND s.id IS NOT NULL AND o.state = 'handed_over' AND s.depth = 0 AND s.ended_at > %(after)s"
        " AND EXISTS (SELECT 1 FROM runner.orchestrator_state k WHERE k.session_id = o.session_id"
        " AND k.pairing_id = o.pairing_id)) ORDER BY o.session_id",
        {"after": parked_after},
    )
    return [pairing(row) for row in await cur.fetchall()]


async def parked_of(conn: AsyncConnection[Any], pairing_id: str) -> Pairing | None:
    """The `handed_over` row of `pairing_id` whose session ended on this device (a parked orchestrator), None else."""
    cur = await conn.execute(
        "SELECT o.session_id::text, o.pairing_id::text, o.state, o.claim, o.claim_outcome FROM runner.orchestrator o"
        " JOIN runner.session s ON s.id = o.session_id"
        " WHERE o.pairing_id = %s AND o.state = 'handed_over' AND s.state IN ('stopped', 'failed')",
        (pairing_id,),
    )
    row = await cur.fetchone()
    return None if row is None else pairing(row)


async def move(conn: AsyncConnection[Any], parked: Pairing, session_id: str, at: datetime) -> None:
    """The parked row goes over to the new session `session_id` (`moves.adopt`): the old row and its kept state are
    deleted (the caller keeps the state again for the new session), the new one is `handed_over` with no claim. The old
    session is never checkpointed afterwards either (`mark`)."""
    await forget(conn, parked.session_id)
    await mark(conn, session_id, at)
    await conn.execute(
        "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at, handed_over_at)"
        " VALUES (%s, %s, 'handed_over', %s, %s)",
        (session_id, parked.pairing_id, at, at),
    )


async def handed_over_rows(conn: AsyncConnection[Any], session_ids: list[str] | None = None) -> list[Pairing]:
    """The `handed_over` rows, of `session_ids` only when given, by session."""
    if session_ids is None:
        cur = await conn.execute(
            f"SELECT {COLUMNS} FROM runner.orchestrator WHERE state = 'handed_over' ORDER BY session_id"
        )
    else:
        cur = await conn.execute(
            f"SELECT {COLUMNS} FROM runner.orchestrator WHERE state = 'handed_over' AND session_id = ANY(%s::uuid[])"
            " ORDER BY session_id",
            (session_ids,),
        )
    return [pairing(row) for row in await cur.fetchall()]


async def forget(conn: AsyncConnection[Any], session_id: str) -> None:
    """Delete the row of an ended session together with a checkpoint still due for it (it must never be taken) and with
    a terminal noted as open from before the pairing: its end would ask for a checkpoint (`contexts.rest`). What was
    known of the workspace before that terminal holds no more. A checkpoint still under way answers nothing either (the
    next `due_seq`): it may have read the files before the person or the orchestrator changed them."""
    await conn.execute(
        "UPDATE runner.context_session SET due_at = NULL, due_seq = due_seq + 1, terminal_open = false,"
        " workspace_state = CASE WHEN NOT terminal_open THEN workspace_state END,"
        " rest_reported = CASE WHEN NOT terminal_open THEN rest_reported END"
        " WHERE session_id = %s AND (due_at IS NOT NULL OR terminal_open)",
        (session_id,),
    )
    await conn.execute("DELETE FROM runner.orchestrator WHERE session_id = %s", (session_id,))


async def session_ids(conn: AsyncConnection[Any]) -> set[str]:
    """Sessions with a row of any state (never suspended when idle: the orchestrator would end, 05 section 17.6)."""
    cur = await conn.execute("SELECT session_id::text FROM runner.orchestrator")
    return {row[0] for row in await cur.fetchall()}
