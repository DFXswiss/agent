"""What this device proves about a main session at rest (ADR-4681 section 8): whether git holds every file of it, and
whether a person's terminal is attached to it.

The hub closes a task by itself only when a close loses nothing: it stops the sessions, and the device then removes
their files. So for each main session whose turn ended (`context_session.turn_ended`) the export loop sends the outbox
audit `session.rest {workspace, terminal, attaches, checks}` once per rest and again when an answer changes:

- `workspace`: the newest answer of this rest (`context_session.workspace_state`). `git` when git holds everything (also
  an empty workspace), `git_unsaved` when there are files git does not hold or a directory stands on a commit no branch
  at GitHub names (`store.Proof`), `unknown` when no request of this rest answered it. A checkpoint answers it, and so
  does a guest that refuses the export for its conversation alone (none, no complete turn, over its limit;
  `checkpoint.WORKSPACE_CAUSES`). A later request without an answer (the VM is gone) takes none away. While the first
  request of the rest is due nothing is sent, and one that was `dropped` without an answer is made again every `AGAIN`
  until the session ends. An answer an update took back is asked for again as soon as the report `unknown` that
  corrects it is queued (`recheck`, `store.mark_unanswered`).
  A rest whose checkpoint was `git` but left the file modes open is `unknown` only while the VM exists: with its
  deletion the files are gone, and git holds what the checkpoint named. A session the runner itself ended in the middle
  of its turn is `unknown` at once (`store.turn_cut`);
- `terminal`: whether a terminal is attached. `terminal.requests` stores each one before it is granted
  (`store.terminal_attached`), so neither a restart of the daemon nor a full round forgets one. An attached one is
  reported at once, also while a checkpoint is due (`workspace` is `unknown` then). When it is gone a new checkpoint is
  due, because the person may have changed files, and the report after it says so. A session that ended and whose VM
  does not run is `unknown` instead and is not asked (`store.unasked`): a due checkpoint would keep that VM from being
  replaced;
- `attaches`: how many terminals the session had until this report (the row's `terminal_attaches`). The hub got
  the number of each one before it was paired, and holds the task open until a report names it;
- `checks`: what this runner compares before it says `git` (`CHECKS`). The hub believes no `git` without it, since an
  older runner sees neither a changed file mode nor an unpushed commit.

A session that is or was the main orchestrator has no checkpoint, so its `workspace` is always `unknown`. An answer from
before the pairing does not count, since the turns after it make no request, and a `git` reported before is corrected by
the next round. After a terminal its report has `terminal` false, whether the terminal is still attached or not
(`store.terminal_attached`): the hub keeps the task open either way. A request still due from before the pairing is
never taken, so the report does not wait for it (`store.NEVER_TAKEN`).

**A report is about the rest it was read in.** Each session has its own transaction, which locks its row and then reads
it again. The end of a turn and the prompt that opens the next one write the same row in the transaction that queues
their transitions, and the outbox numbers its items in the order of the commits. So no transition of a later turn gets a
number before the report of the rest before it, and the hub can bind the report to the session's newest transition.

`context_session.rest_reported` keeps the last report. The end of a turn and the prompt that opens the next one clear it
(`store.turn_ended`, `store.working_since`). A session that rested before this runner has none, so it is reported in the
first rounds after the update. Every main session of a task on this device is reported, also an earlier one that ended:
the close of the task removes the files of all. At most `LIMIT` are in one round, the latest first; one with nothing new
takes no place. The report goes only to a hub that names `contexts.api` of at least `REST_API`: an older one would
reject it, and the session would never be reported again. A hub below `BOUND_API` knows no `attaches` and would close a
task while a person types: it gets none, and `unknown` instead of `git`, until it is updated. A hub below `CHECKS_API`
gets no `checks`; the kept report says with what it was sent, so the rest is reported again once the hub is updated.

No report proves that a terminal may be granted: the outbox counts a rejected item as delivered too, and an older hub
may forget the hold. Only the hub's answer to the join says it (`terminal.requests`, `HELD_HEADER`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from agent_runner.contexts import store
from agent_runner.contexts.env import ContextEnv, audit_body
from agent_runner.orgs.db import session
from agent_runner.terminal import attached

ACTION = "session.rest"
REST_API = 3
"""The `contexts.api` of the desired state from which a hub takes `session.rest`."""
BOUND_API = 4
"""The `contexts.api` from which a hub takes `attaches` and holds a task for a terminal before it is paired."""
CHECKS_API = 5
"""The `contexts.api` from which a hub takes `checks`."""
CHECKS = 1
"""What `git` proves in a report of this runner; raised with every further fact it compares. 1: the contents and modes
of the files, and that a branch at GitHub names each commit (`store.Proof`)."""
LIMIT = 32
GIT, UNKNOWN = store.SAVED, "unknown"
TERMINAL = "+terminal"
"""The end of a kept report (`rest_reported`) that named an attached terminal."""
AGAIN = timedelta(hours=1)
"""How long after a request that was dropped without an answer the next one is made, never for a session that ended
(`store.mark_unanswered`)."""
_ANSWER = (
    f"COALESCE(c.workspace_state, CASE WHEN c.checkpoint_state = '{GIT}'"
    f" AND (SELECT v.state FROM runner.vm v WHERE v.id = s.vm_id) = 'deleted' THEN '{GIT}' END, '{UNKNOWN}')"
)
"""The answer of this rest; without one that of a checkpoint whose VM is gone (module docstring)."""
_STATE = (
    f"CASE WHEN {store.NEVER_TAKEN} OR (NOT %(bound)s AND {_ANSWER} = '{GIT}') THEN '{UNKNOWN}' ELSE {_ANSWER} END"
)
"""The answer a report gives. Decided when it is read, so it also holds for a session whose pairing kept an earlier
answer in its row."""
_RESTING = (
    "FROM runner.context_session c JOIN runner.session s ON s.id = c.session_id"
    " WHERE c.turn_ended AND s.depth = 0 AND s.state IN ('idle', 'suspended', 'stopped', 'failed')"
    " AND CASE WHEN NOT c.terminal_open THEN (c.due_at IS NULL OR c.workspace_state IS NOT NULL"
    f" OR {store.NEVER_TAKEN})"
    f" AND c.rest_reported IS DISTINCT FROM {_STATE} || %(proof)s"
    f" WHEN s.id = ANY(%(attached)s::uuid[]) THEN c.rest_reported IS DISTINCT FROM {_STATE} || %(proof)s ||"
    f" '{TERMINAL}' ELSE true END"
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


@dataclass(frozen=True)
class Takes:
    """What the hub takes with a report, by its `contexts.api`."""

    bound: bool
    """`attaches`, and it holds a task for a terminal (`BOUND_API`)."""
    checks: bool
    """`checks` (`CHECKS_API`)."""

    @property
    def parameters(self) -> dict[str, object]:
        """The parameters of `_RESTING`; `proof` is the part of a kept report (`rest_reported`) after its answer."""
        return {"bound": self.bound, "proof": f"+checks{CHECKS}" if self.checks else ""}


async def resting(env: ContextEnv, hub: Takes) -> list[str]:
    """The sessions this round looks at (`_LIST`), read without a lock: `_report` reads each one again."""
    parameters = {"attached": sorted(attached.sessions()), "limit": LIMIT, **hub.parameters}
    async with session(env.db) as conn:
        cur = await conn.execute(_LIST, parameters)
        return [str(row[0]) for row in await cur.fetchall()]


async def _report(env: ContextEnv, session_id: str, hub: Takes) -> int:
    """Report one session in a transaction of its own (module docstring); returns how many reports were enqueued."""
    async with env.sessions.transaction() as conn:
        await conn.execute(_LOCK, (session_id,))
        # only now: a terminal counts as attached before its row is written, which needs the lock this one holds
        live = attached.sessions()
        cur = await conn.execute(_READ, {"attached": sorted(live), "session": session_id, **hub.parameters})
        found = await cur.fetchone()
        if found is None:
            return 0  # it works again, or somebody else reported it
        row = Resting(*found)
        if row.terminal and row.session_id not in live:
            # the terminal is gone: what the person did there is in no checkpoint yet
            await store.forget_rest(conn, row.session_id)
            if not await store.unasked(conn, row.session_id, at=env.now()):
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
        if hub.bound:
            detail["attaches"] = row.attaches
        if hub.checks:
            detail["checks"] = CHECKS
        body = audit_body(action=ACTION, result="ok", task_id=row.task_id, session_id=row.session_id, detail=detail)
        await env.sessions.outbox.enqueue(conn, "audit", body)
        kept = f"{row.workspace}{hub.parameters['proof']}{TERMINAL if row.terminal else ''}"
        await conn.execute(
            "UPDATE runner.context_session SET rest_reported = %s WHERE session_id = %s", (kept, row.session_id)
        )
    return 1


async def round(env: ContextEnv) -> int:
    """Report the resting sessions whose answer changed (module docstring); returns how many reports were enqueued."""
    if not takes(env.sessions.desired):
        return 0
    api = _api(env.sessions.desired)
    hub = Takes(bound=api >= BOUND_API, checks=api >= CHECKS_API)
    sent = 0
    for session_id in await resting(env, hub):
        sent += await _report(env, session_id, hub)
    async with env.sessions.transaction() as conn:
        if await store.mark_unanswered(conn, at=env.now(), after=AGAIN):
            env.wake.set()
    return sent
