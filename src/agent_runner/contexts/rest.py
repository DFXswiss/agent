"""What this device proves about a main session at rest (ADR-4681 section 8): whether git holds every file of it, and
whether a person's terminal is attached to it.

The hub closes a task by itself only when a close loses nothing: it stops the sessions, and the device then removes
their files. So for each main session whose turn ended (`context_session.turn_ended`) the export loop sends the outbox
audit `session.rest {workspace, terminal, attaches}` once per rest and again when an answer changes:

- `workspace`: the newest answer of this rest (`context_session.workspace_state`). `git` when git holds everything (also
  an empty workspace), `git_unsaved` when there are files or commits git does not hold, `unknown` when no request of
  this rest answered it. A checkpoint answers it, and so does a guest that refuses the export for its conversation
  alone (none, no complete turn, over its limit; `checkpoint.WORKSPACE_CAUSES`). A later request without an answer (the
  VM is gone) takes none away. While the first request of the rest is due nothing is sent, and one that was `dropped`
  without an answer is made again every `AGAIN`;
- `terminal`: whether a terminal is attached. `terminal.requests` stores each one before it is granted
  (`store.terminal_attached`), so neither a restart of the daemon nor a full round forgets one. An attached one is
  reported at once, also while a checkpoint is due (`workspace` is `unknown` then). When it is gone a new checkpoint is
  due, because the person may have changed files, and the report after it says so;
- `attaches`: how many terminals the session had until this report (the row's `terminal_attaches`). The hub got
  the number of each one before it was paired, and holds the task open until a report names it.

**A report is about the rest it was read in.** Each session has its own transaction, which locks its row and then reads
it again. The end of a turn and the prompt that opens the next one write the same row in the transaction that queues
their transitions, and the outbox numbers its items in the order of the commits. So no transition of a later turn gets a
number before the report of the rest before it, and the hub can bind the report to the session's newest transition.

`context_session.rest_reported` keeps the last report. The end of a turn and the prompt that opens the next one clear it
(`store.turn_ended`, `store.working_since`). A session that rested before this runner has none, so it is reported in the
first rounds after the update. Only the newest main session of a task on this device is reported, at most `LIMIT` in one
round, the latest first; one with nothing new takes no place. The report goes only to a hub that names `contexts.api` of
at least `REST_API`: an older one would reject it, and the session would never be reported again. A hub below
`BOUND_API` knows no `attaches` and would close a task while a person types: it gets none, and `unknown` instead of
`git`, until it is updated.

**A terminal waits for the hub's proof.** Such a hub may still keep a `git` from before this runner, so a terminal is
granted only once the hub holds the task (`terminal.requests`). When its answer to the join does not say so, `confirmed`
reports the terminal at once, waits until the hub acknowledged everything queued, and then reads the device state: the
close may have come before the report. A hub below `REST_API` closes nothing on a report, so nothing is waited for.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from agent_runner.contexts import store
from agent_runner.contexts.env import ContextEnv, audit_body
from agent_runner.orgs.db import session
from agent_runner.sync import outbox
from agent_runner.sync.confirm import ENDING
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.terminal import attached

ACTION = "session.rest"
STATE_TARGET = "/v1/device/state"
PAUSE_S = 0.5
"""The pause between two looks of `confirmed` at the device's own store."""
REST_API = 3
"""The `contexts.api` of the desired state from which a hub takes `session.rest`."""
BOUND_API = 4
"""The `contexts.api` from which a hub takes `attaches` and holds a task for a terminal before it is paired."""
LIMIT = 32
GIT, UNSAVED, UNKNOWN = "git", "git_unsaved", "unknown"
TERMINAL = "+terminal"
"""The end of a kept report (`rest_reported`) that named an attached terminal."""
AGAIN = timedelta(hours=1)
"""How long after a request that was dropped without an answer the next one is made (`store.mark_unanswered`)."""
_STATE = (
    f"CASE WHEN c.workspace_state = '{GIT}' AND NOT %(bound)s THEN '{UNKNOWN}'"
    f" ELSE COALESCE(c.workspace_state, '{UNKNOWN}') END"
)
_RESTING = (
    "FROM runner.context_session c JOIN runner.session s ON s.id = c.session_id"
    " WHERE c.turn_ended AND s.depth = 0 AND s.state IN ('idle', 'suspended', 'stopped', 'failed')"
    " AND CASE WHEN NOT c.terminal_open THEN (c.due_at IS NULL OR c.workspace_state IS NOT NULL)"
    f" AND c.rest_reported IS DISTINCT FROM {_STATE}"
    f" WHEN s.id = ANY(%(attached)s::uuid[]) THEN c.rest_reported IS DISTINCT FROM {_STATE} || '{TERMINAL}'"
    " ELSE true END"
    " AND s.id = (SELECT n.id FROM runner.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
)
"""The resting sessions with something to do: without an open terminal one whose answer differs from the last report,
with an attached one the same for its report with `TERMINAL`, and each whose terminal is gone."""
_LIST = f"SELECT c.session_id::text {_RESTING} ORDER BY c.last_at DESC NULLS LAST, c.session_id LIMIT %(limit)s"
_LOCK = "SELECT 1 FROM runner.context_session WHERE session_id = %s FOR UPDATE"
_READ = (
    f"SELECT c.session_id::text, c.task_id::text, c.org_id::text, c.wg_id::text, {_STATE}, c.terminal_open,"
    f" c.terminal_attaches {_RESTING} AND c.session_id = %(session)s"
)


@dataclass(frozen=True)
class Resting:
    """One row of `_READ`."""

    session_id: str
    task_id: str
    org_id: str
    wg_id: str
    workspace: str
    terminal: bool
    """A terminal was granted and not seen gone yet (`store.terminal_attached`)."""
    attaches: int


def _api(desired: Mapping[str, Any] | None) -> int:
    found = None if desired is None else desired.get("contexts")
    api = found.get("api") if isinstance(found, Mapping) else None
    return api if isinstance(api, int) and not isinstance(api, bool) else 0


def takes(desired: Mapping[str, Any] | None) -> bool:
    """Whether the hub names `contexts.api` of at least `REST_API` in its desired state."""
    return _api(desired) >= REST_API


async def resting(env: ContextEnv, *, bound: bool) -> list[str]:
    """The sessions this round looks at (`_LIST`), read without a lock: `_report` reads each one again."""
    parameters = {"attached": sorted(attached.sessions()), "bound": bound, "limit": LIMIT}
    async with session(env.db) as conn:
        cur = await conn.execute(_LIST, parameters)
        return [str(row[0]) for row in await cur.fetchall()]


async def _report(env: ContextEnv, session_id: str, *, bound: bool) -> int:
    """Report one session in a transaction of its own (module docstring); returns how many reports were enqueued."""
    async with env.sessions.transaction() as conn:
        await conn.execute(_LOCK, (session_id,))
        # only now: a terminal counts as attached before its row is written, which needs the lock this one holds
        live = attached.sessions()
        cur = await conn.execute(_READ, {"attached": sorted(live), "bound": bound, "session": session_id})
        found = await cur.fetchone()
        if found is None:
            return 0  # it works again, or somebody else reported it
        row = Resting(*found)
        if row.terminal and row.session_id not in live:
            # the terminal is gone: what the person did there is in no checkpoint yet
            await store.forget_rest(conn, row.session_id)
            await store.mark_due(
                conn,
                session_id=row.session_id,
                task_id=row.task_id,
                org_id=row.org_id,
                wg_id=row.wg_id,
                at=env.now(),
            )
            env.wake.set()
            return 0
        detail: dict[str, object] = {"workspace": row.workspace, "terminal": row.terminal}
        if bound:
            detail["attaches"] = row.attaches
        body = audit_body(action=ACTION, result="ok", task_id=row.task_id, session_id=row.session_id, detail=detail)
        await env.sessions.outbox.enqueue(conn, "audit", body)
        await conn.execute(
            "UPDATE runner.context_session SET rest_reported = %s WHERE session_id = %s",
            (row.workspace + (TERMINAL if row.terminal else ""), row.session_id),
        )
    return 1


async def confirmed(env: ContextEnv, session_id: str, *, seconds: float) -> bool:
    """Whether the hub keeps the session's task open for the terminal `store.terminal_attached` counted, asked when its
    answer to the join did not say so (module docstring). False when it did not prove it within `seconds`."""
    try:
        async with asyncio.timeout(seconds):
            return await _confirmed(env, session_id)
    except (HubRefusal, HubTransportError, TimeoutError):
        return False


async def _confirmed(env: ContextEnv, session_id: str) -> bool:
    while env.sessions.desired is None:  # the daemon just started: which reports the hub takes is not known yet
        await asyncio.sleep(PAUSE_S)
    if not takes(env.sessions.desired):
        return True
    await _report(env, session_id, bound=_api(env.sessions.desired) >= BOUND_API)
    last, numbering = 0, -1
    while True:
        async with session(env.db) as conn:  # none is kept over the pause
            pushed = await outbox.pushed_origin_seq(conn)
            found, now = await outbox.position(conn)
        if now != numbering:
            last, numbering = found, now  # the first look, or the items got other numbers: wait for all of them
        if pushed is not None and pushed >= last:
            break
        await asyncio.sleep(PAUSE_S)
    state = await env.hub.request("GET", STATE_TARGET)
    sessions = state.get("sessions")
    if state.get("state") != "active" or not isinstance(sessions, list):
        return False
    return any(
        isinstance(item, Mapping)
        and item.get("session_id") == session_id
        and item.get("task_closed") is not True
        and item.get("state") not in ENDING
        for item in sessions
    )


async def round(env: ContextEnv) -> int:
    """Report the resting sessions whose answer changed (module docstring); returns how many reports were enqueued."""
    if not takes(env.sessions.desired):
        return 0
    bound = _api(env.sessions.desired) >= BOUND_API
    sent = 0
    for session_id in await resting(env, bound=bound):
        sent += await _report(env, session_id, bound=bound)
    async with env.sessions.transaction() as conn:
        if await store.mark_unanswered(conn, at=env.now(), after=AGAIN):
            env.wake.set()
    return sent
