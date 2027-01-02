"""Whether the parent of a resting child rests: `parent_rests` of a child in `sessions` of the device state
(05-runner.md section 3.6 step 0, ADR-093 addendum PR-4761, contracts/changes/PR-4761.md).

A workgroup VM on an outdated golden moves once nothing on it needs it. A `suspended` child keeps it until its parent
rests as well, because only its parent can give it work again. The child's device knows the parent only when both run
there; for a parent on another device, or one whose row is gone, the hub decides (KONZEPT E-76: a device decides
nothing) and names the answer with the child.

`of(connection, children, routed)` answers those of the `suspended` children whose parent and every ancestor above it
rest and that nothing keeps:

- an ancestor rests when it is `suspended`, `stopping`, `stopped` or `failed`, or when the hub has no such session any
  more (`hub.session.parent_session_id` references nothing); above one that ends or ended nothing is asked, since
  everything below it ends with it;
- a `suspended` ancestor is **kept**, and with it the child, while it is about to work again (`_KEPT`). Each reason of
  the device (`agent_runner.subagents.turns.kept_parents`) has its counterpart here:

  | The device keeps the parent while | The hub reads |
  |---|---|
  | a prompt waits to resume it | its pending prompts (`prompts.routing_of`), an open `hub.child_prompt` |
  | a turn a model error ended is continued later | `retry_wait_until` |
  | a credit or model pause cut a turn | `state_reason` and the transition before the pause (`_CUT`) |

  and two only the hub knows: its device failed within a turn (`INTERRUPTED_SQL`), and an instruction it gave runs
  (`subagent.instruct`, `accepted` or `executing`), which may be one for this very child on its way here;
- the child itself is kept for the same reasons: an instruction routed to it is open, or its own turn is continued
  later (`_KEPT`);
- the child is kept as well while a job runs in one of its work VMs (`_JOBS`, `hub.child_jobs`: the report of its
  device, ADR-631 section 5): its end tears the work VM down and would end the job with it. A suspended child starts
  no job, so a run that is reported ended stays ended until the child works again.

`jobs_below(connection, children)` answers those of the `suspended` children, and of the `stopping` ones whose end
keeps the jobs (`agent_hub.sessions.job_end`, ADR-088 amendment PR-5819), below which, at any depth and on any
device, a session that neither ended nor is ending has a job reported running (`JOBS_BELOW_SQL`, ADR-093 addendum
PR-5503). The end of such a child ends every session below it, on its own device and on others
(`agent_hub.operations.remote.stopping_children`), and the job with it, and its device knows only the sessions it runs
itself. The device state names it with `jobs_below` and never with `parent_rests`, so a runner that reads past the new
field keeps it as well when its parent runs elsewhere.

What only the child's device can see - an instruction being handed over, a person's terminal at the child, a job the
hub has no report of (the device reports its jobs only for a child whose parent runs elsewhere, and only to a hub that
moves tasks) - that device still checks itself before it ends the child
(`agent_runner.subagents.turns.Turns.release`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import kept
from agent_hub.operations.remote import INSTRUCT, LIVE_SQL, MOVED_REQUEST_SQL, OPEN_SQL
from agent_hub.sessions import job_end, prompts
from agent_hub.sessions.derive import MODEL_STOP_REASONS, STOPPING

Connection = psycopg.Connection[Any]
PAUSES = ("credit_exhausted", "model_quota_exhausted", "model_switched")
"""The reasons with which a device suspends a session for a pause it ends by itself (`agent_runner.billing.pause`,
`agent_runner.model.fallback`)."""
CUT_SECONDS = 60
"""A pause cuts a running turn with an interrupt and suspends the session once that turn ended, which the device tries
for 5 seconds (`agent_runner.billing.pause.SUSPEND_TRIES`): a session `idle` for less than this before its pause was cut
by it, one `idle` for longer only rested. Generous, because taking a rest for a cut only keeps the child."""


def _quoted(values: Any) -> str:
    return ", ".join(f"'{value}'" for value in sorted(values))


def _open_prompt(session: str) -> str:
    """SQL: an instruction routed to the session is neither accepted nor refused while its operation is live."""
    return (
        "EXISTS (SELECT 1 FROM hub.child_prompt r JOIN hub.operation o ON o.id = r.operation_id"
        f" WHERE r.session_id = {session} AND {OPEN_SQL} AND (o.state IN {LIVE_SQL} OR {MOVED_REQUEST_SQL}))"
    )


_CUT = (
    f"(COALESCE(s.state_reason, '') IN ({_quoted(PAUSES)})"
    " AND COALESCE((SELECT p.state = 'working' OR (p.state = 'idle'"
    f" AND (COALESCE(p.reason, '') IN ({_quoted(MODEL_STOP_REASONS)})"
    f" OR n.at < p.at + interval '{CUT_SECONDS} seconds'))"
    " FROM hub.session_transition p JOIN hub.session_transition n ON n.session_id = p.session_id AND n.seq = p.seq + 1"
    " WHERE p.session_id = s.id AND p.state <> 'suspended' ORDER BY p.seq DESC LIMIT 1), false))"
)
"""SQL over a `suspended` `hub.session s`: a credit or model pause cut its turn, which the device continues after the
pause. The device interrupts a `working` session (reported `idle` in between, or not) and a session whose turn a model
error ended (`idle` with a reason of `MODEL_STOP_REASONS`); one that rested before the pause waits for its next
prompt."""
_KEPT = (
    "(s.retry_wait_until IS NOT NULL OR (s.interrupted_at IS NOT NULL"
    " AND (s.interruption_ended_at IS NULL OR s.interruption_ended_at < s.interrupted_at))"
    f" OR {_CUT} OR {_open_prompt('s.id')}"
    " OR EXISTS (SELECT 1 FROM hub.operation i WHERE i.task_id = s.task_id AND i.session_id = s.id"
    f" AND i.type = '{INSTRUCT}' AND i.state IN {LIVE_SQL}))"
)
"""SQL over a `suspended` `hub.session s`: it is about to work again (module docstring)."""
_JOBS = "EXISTS (SELECT 1 FROM hub.child_jobs j WHERE j.session_id = s.id AND j.ended_at IS NULL)"
"""SQL over the child `hub.session s`: its device reported a job running in one of its work VMs and no end of it
(`agent_hub.operations.remote.jobs`). The end of the child tears its work VM down and the job with it."""
RESTING_SQL = (
    "WITH RECURSIVE chain (child, id) AS ("
    " SELECT c.id, c.parent_session_id FROM unnest(%s::uuid[]) w(id)"
    " CROSS JOIN LATERAL (SELECT s.id, s.parent_session_id, s.state = 'suspended' AND s.parent_session_id IS NOT NULL"
    f" AND NOT {_KEPT} AND NOT {_JOBS} AS rests FROM hub.session s WHERE s.id = w.id LIMIT 1) c WHERE c.rests"
    " UNION SELECT chain.child, a.parent_session_id FROM chain"
    " CROSS JOIN LATERAL (SELECT s.parent_session_id, s.state FROM hub.session s WHERE s.id = chain.id LIMIT 1) a"
    " WHERE a.state = 'suspended' AND a.parent_session_id IS NOT NULL)"
    " SELECT chain.child::text, array_agg(a.id::text) FILTER (WHERE a.state = 'suspended' AND a.depth = 0)"
    " FROM chain LEFT JOIN LATERAL (SELECT s.id, s.depth, s.state, CASE WHEN s.state = 'suspended' THEN NOT"
    f" {_KEPT} ELSE s.state IN ('stopping', 'stopped', 'failed') END AS rests"
    " FROM hub.session s WHERE s.id = chain.id LIMIT 1) a ON true"
    " GROUP BY chain.child HAVING bool_and(COALESCE(a.rests, true))"
)
"""The children among some sessions whose ancestors all rest, each with its `suspended` main session, whose pending
prompts are not read here (`of`). The chain goes up from the child and ends above an ancestor that does not merely rest
`suspended`; `UNION` ends it in any case. Every session is a lateral subquery with `LIMIT 1`: one probe of
`session_pkey` each, which the planner can neither pull up nor turn into a scan of `hub.session`, whatever it guesses
for the rows of a recursive query. The other reads are index probes per child and suspended ancestor:
`session_transition_pkey`,
`child_prompt_session` and the partial index `operation_task_running`, whose literal states `LIVE_SQL` names; the
child's running job is one probe of the partial index `child_jobs_running`."""


_CHILDREN = (
    "(SELECT s.id FROM hub.session s WHERE s.parent_session_id = {above} AND (s.state NOT IN ('stopping', 'stopped',"
    f" 'failed') OR (s.state = '{STOPPING}' AND s.state_reason = '{job_end.REASON}')) OFFSET 0)"
)
JOBS_BELOW_SQL = (
    "WITH RECURSIVE below (child, id) AS ("
    f" SELECT w.id, c.id FROM unnest(%s::uuid[]) w(id) CROSS JOIN LATERAL {_CHILDREN.format(above='w.id')} c"
    f" UNION SELECT b.child, c.id FROM below b CROSS JOIN LATERAL {_CHILDREN.format(above='b.id')} c)"
    " SELECT DISTINCT b.child::text FROM below b CROSS JOIN LATERAL"
    " (SELECT 1 FROM hub.child_jobs j WHERE j.session_id = b.id AND j.ended_at IS NULL LIMIT 1) j"
)
"""The sessions among some with a job reported running at any depth below them. The chain goes down and ends at a
session that ends or ended: whatever is below it ends with it, not with the session asked for. One whose own end waits
for its job (`agent_hub.sessions.job_end`) is no such end: the end of a session above it would end the job. Each step is
one probe of the partial index `session_parent` and each session found one of `child_jobs_running`; the lateral
subqueries keep the planner from turning them into scans, as in `RESTING_SQL`."""


def jobs_below_read(children: list[str]) -> kept.Read:
    """The read of `jobs_below`."""
    return kept.Read(JOBS_BELOW_SQL, ([UUID(child) for child in children],))


def jobs_below(connection: Connection, children: list[str]) -> set[str]:
    """Those of `children` with a job running for a session below them (module docstring), in one statement."""
    return {str(row[0]) for row in kept.rows(connection, jobs_below_read(children))} if children else set()


def resting_read(children: list[str]) -> kept.Read:
    """The read of `of`."""
    return kept.Read(RESTING_SQL, ([UUID(child) for child in children],))


def of(connection: Connection, children: list[str], routed: Mapping[str, prompts.Routed]) -> set[str]:
    """Those of `children` whose parent rests (module docstring). `routed` are the main sessions whose prompts the
    caller routed already; one statement for all children, and the routing of the other main sessions among their
    ancestors only when there are any."""
    if not children:
        return set()
    found = {str(child): list(mains or []) for child, mains in kept.rows(connection, resting_read(children))}
    unread = sorted({main for mains in found.values() for main in mains} - set(routed))
    known = {**routed, **(prompts.routing_of(connection, unread) if unread else {})}
    return {child for child, mains in found.items() if not any(known[main].pending for main in mains)}


__all__ = [
    "CUT_SECONDS",
    "JOBS_BELOW_SQL",
    "PAUSES",
    "RESTING_SQL",
    "jobs_below",
    "jobs_below_read",
    "of",
    "resting_read",
]
