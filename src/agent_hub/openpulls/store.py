"""The guard's decision for one open pull request (ADR-1517 section 2).

**Which pull requests.** Every pull request the hub keeps open in a listed, coordinated core repository
(`hub.core_pull`, ADR-1137; a repository the hub reads only for the overview of ADR-1516 is none) with a
responsible task, by the rule of ADR-1137 section 6 that the read routes answer (`agent_hub.pulls.tasks.responsible`):
the task of the newest `created` link while it is open, else the newest open task in a working role, else the closed
task of the newest `created` link, else the task its title names. A link by a read, a comment or a review names no
responsible task: a reviewer is not the author.

**The rule** (`step`, one pull request in the caller's transaction): the pull request is left alone when

1. it waits for a named person: one of its labels is `waits-for:<login>` (`LABEL_PREFIX`; the reason is the author's
   comment on the pull request), set by a person or by the task's session - the record is on the pull request, where
   every reader sees it;
2. the task is in the working mode `coordinator` (its hub drives the pull request, ADR-1417);
3. an agent of the task works: a session of any depth in a running state (`completion.RUNNING`), or an operation the
   task's session waits for (`accepted`, `executing`);
4. the newest main session is `stopping`, or ended its turn or ended less than `GUARD_AFTER` ago (a turn may end for
   a moment; HOT-51 and the conflict watch start their own attempts first; a person who just closed the task may
   still label the pull request).

Rules 1 to 4 hold for an open and a closed task alike.

5. while the switch `pull_supervision` is on (ADR-1490, the owner's decision of 2026-12-17, option A): the hub's
   supervision has woken a session for this head or escalated it, for any task (`hub.task_supervision`, a `woken` or
   `escalated` row whose `heads` name this pull request's row at exactly this head, whatever row is that task's
   newest). The supervision wakes the task that moved the head after a person's input, which need not be the
   responsible task (a task that pushed to, rebased or resolved the conflicts of another task's pull request). That
   head is the supervision's; neither guard wakes a session for it again. The skip is per head: a new head is decided
   again unless the supervision woke or escalated that one too. With the switch off the rule reads nothing, whatever
   rows exist.

Otherwise the hub orders once per pull request, head and session (`hub.core_pull_order`, unique):

- **notice** - the newest main session of the open task has ended its turn (`idle`, `suspended`): the device hands
  the notice to it (`agent_hub.notices.pull`), which starts its next turn;
- **start** - the task is closed, or its newest main session ended (`stopped`, `failed`; not `stopping`), or it has
  none: the hub starts a new main session (`prompts.OPEN_PULL_REASON`, reopening a closed task as a person's prompt
  does), and the notice goes to that session once its start ended its turn. A person's stop and the close of the task
  do not hold it back: a person who wants the pull request to stand still records that on it (rule 1).
- **gave_up** - a session the hub started for this head ended again without a new head: no second start, the hub
  records it once (audit `pr.unattended` `gave_up`), and the task's attention shows it to its owner as every failed
  session does. A new head starts the rule anew.

Each order is audited `pr.unattended {pull_id, number, step}` on the task, with the hub as actor (`pull_id` the hub's
row of the pull request).

**Locks.** The task's prompt lock is tried first (`tasks.service.PROMPT_LOCK`, the first lock of every writer of a
task's prompts), then the task row without waiting (`watch._task_free`): a pull request whose task another writer holds
is decided by the next pass, nothing waits (ADR-1191 section 3). While the switch `pull_supervision` is on, the lock of
the pull request follows, tried as well (`agent_hub.supervision.facts.pull_lock`, keyed by its row), and rule 5 reads
the supervision's rows only under it. The supervision takes the same lock of every pull request of the task it decides
before it reads the guard's orders (`agent_hub.supervision.store.step`): of two sweeps that decide one pull request at
once, for the same task or for two, one skips it and decides on its next pass, after the other committed its row or its
order, so they never both wake a session for one head (ADR-1490 section 5).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.contexts import watch
from agent_hub.crypto.ids import uuid7
from agent_hub.pulls import tasks
from agent_hub.scheduler import load
from agent_hub.sessions.derive import CLOSED, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.prompts import OPEN_PULL_REASON
from agent_hub.sessions.taskstate import HUB, TaskRow, audit, lock_task
from agent_hub.supervision.facts import HEAD_ROLES, pull_lock
from agent_hub.tasks.completion import RUNNING

Connection = psycopg.Connection[Any]
AUDIT = "pr.unattended"
GUARD_AFTER = timedelta(minutes=10)
"""How long a main session's turn or the session itself may have ended before the hub acts (rule 4)."""
LABEL_PREFIX = "waits-for:"
"""The label that records a person-wait on the pull request: `waits-for:<GitHub login of the person>` (rule 1)."""
TURN_ENDED = ("idle", "suspended")
ENDED = ("stopped", "failed")
PENDING_OPERATIONS = ("accepted", "executing")
COORDINATOR = "coordinator"
FIRST = (UUID(int=0), 0)
"""The position before every pull request (`candidates`)."""
NOTICE, START, GAVE_UP = "notice", "start", "gave_up"

_CANDIDATES = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND (p.repo_id, p.number) > (%s, %s)"
    " ORDER BY p.repo_id, p.number LIMIT %s"
)
_PULL = (
    "SELECT p.org_id, r.full_name, p.head_sha, p.labels, p.id FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.repo_id = %s AND p.number = %s AND p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated"
)
_NEWEST = (
    "SELECT s.id, s.state, s.device_id, (SELECT max(t.at) FROM hub.session_transition t WHERE t.session_id = s.id)"
    " FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
_BUSY = (
    "SELECT EXISTS (SELECT 1 FROM hub.session WHERE task_id = %(task)s AND state = ANY(%(running)s))"
    " OR EXISTS (SELECT 1 FROM hub.operation WHERE task_id = %(task)s AND state = ANY(%(pending)s))"
    " OR EXISTS (SELECT 1 FROM hub.task_mode WHERE task_id = %(task)s AND mode = %(mode)s AND state = 'on')"
)
_SUPERVISED = (
    "SELECT EXISTS (SELECT 1 FROM hub.task_supervision s WHERE s.task_id IN (SELECT ct.task_id FROM hub.core_pull_task"
    " ct WHERE ct.repo_id = %s AND ct.number = %s AND ct.role = ANY(%s)) AND s.event IN ('woken', 'escalated')"
    " AND s.heads @> %s)"
)
"""Rule 5: a wake or an escalation of the supervision of any task naming the pull request's row at its head. The
supervision names a pull request only for a task with a link that moved its head (`supervision.facts.HEAD_ROLES`), and
the hub deletes no link (E-66), so the tasks of those links (by the index `core_pull_task_pull`) are every task such a
row can belong to, and their rows are read by the index `task_supervision_task`: no index over `heads` is needed."""


@dataclass(frozen=True)
class Pull:
    """An open pull request of a core repository with its responsible task (module docstring)."""

    repo_id: UUID
    number: int
    org_id: UUID
    repo: str
    head_sha: str
    labels: tuple[str, ...]
    task_id: UUID | None
    pull_id: UUID
    """The hub's row of the pull request (`hub.core_pull.id`), which the audit names."""


@dataclass(frozen=True)
class Step:
    """What the rule decided for one pull request: `kind` one of `left` (rules 1 to 4, or nothing to decide),
    `busy` (another writer holds the task), `told` (ordered before), `notice`, `start` or `gave_up`; `device` the
    device to tell of a notice (the hint `notice_now`), `why` the rule that left it alone."""

    kind: str
    device: UUID | None = None
    why: str | None = None


def person_wait(labels: tuple[str, ...] | list[str]) -> str | None:
    """The login a label `waits-for:<login>` names (rule 1), None without such a label or with an empty login."""
    for label in labels:
        if label.lower().startswith(LABEL_PREFIX) and label[len(LABEL_PREFIX) :].strip():
            return label[len(LABEL_PREFIX) :].strip()
    return None


def candidates(connection: Connection, limit: int, after: tuple[UUID, int] = FIRST) -> list[tuple[UUID, int]]:
    """At most `limit` open pull requests of listed core repositories after the position `after`, in the order of
    their repository and number (`jobs.sweep` goes on after the last one of the pass before)."""
    rows = connection.execute(_CANDIDATES, (after[0], after[1], limit)).fetchall()
    return [(cast(UUID, row[0]), int(row[1])) for row in rows]


def read_pull(connection: Connection, repo_id: UUID, number: int) -> Pull | None:
    """The open pull request with its responsible task (module docstring), None when it is no longer open or its
    repository is no longer listed."""
    row = connection.execute(_PULL, (repo_id, number)).fetchone()
    if row is None:
        return None
    found = tasks.responsible(connection, row[0], [(repo_id, number)]).get((repo_id, number))
    task_id = None if found is None else UUID(found["task_id"])
    return Pull(repo_id, number, row[0], str(row[1]), str(row[2]), tuple(row[3] or ()), task_id, row[4])


def _prompt_lock(connection: Connection, task_id: UUID) -> bool:
    """The task's prompt lock, tried and never waited for (`agent_hub.autofix.wake._prompt_lock`)."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415 - the tasks area imports the contexts area

    row = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    return bool(cast(tuple[bool], row.fetchone())[0])


def _ordered(connection: Connection, pull: Pull, kind: str, session: UUID | None = None) -> bool:
    """Whether an order of `kind` exists for the pull request's head (and `session`, when given)."""
    found = connection.execute(
        "SELECT 1 FROM hub.core_pull_order WHERE repo_id = %s AND number = %s AND head_sha = %s AND kind = %s"
        " AND (%s::uuid IS NULL OR session_id = %s::uuid) LIMIT 1",
        (pull.repo_id, pull.number, pull.head_sha, kind, session, session),
    ).fetchone()
    return found is not None


def _order(
    connection: Connection, pull: Pull, task: TaskRow, *, kind: str, session: UUID | None, now: datetime
) -> None:
    """Store the order and audit it on the task (module docstring)."""
    connection.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), pull.org_id, pull.repo_id, pull.number, pull.head_sha, task.id, kind, session, now),
    )
    detail = {"pull_id": str(pull.pull_id), "number": pull.number, "step": kind}
    audit(connection, HUB, AUDIT, task, now, detail=detail, session_id=session)


def _start(connection: Connection, task: TaskRow, now: datetime, online_seconds: int, effects: Effects) -> UUID:
    """A new main session of the task, placed by the scheduler and created at least one tick after its newest one (as
    `contexts.watch._start`), reopening a closed task as a person's prompt does."""
    from agent_hub.tasks.service import TICK  # noqa: PLC0415 - the tasks area imports this one

    newest = connection.execute(
        "SELECT max(created_at) FROM hub.session WHERE task_id = %s AND depth = 0", (task.id,)
    ).fetchone()
    at = now if newest is None or newest[0] is None else max(now, cast(datetime, newest[0]) + TICK)
    decision = load.decide(
        connection,
        task.wg_id,
        at,
        online_seconds,
        pin=load.task_pin(connection, task.id),
        owner=task.owner_id,
        task=task.id,
        model=load.task_model(connection, task.id),
    )
    created = UUID(uuid7(int(at.timestamp() * 1000)))
    reopen = task.state == CLOSED
    create_main_session(
        connection, task, created, decision, at, actor=HUB, effects=effects, reason=OPEN_PULL_REASON, reopen=reopen
    )
    return created


def _unlocked(pull: Pull | None) -> Step | UUID:
    """The task to decide on, or why the pull request is left alone before any lock (rule 1, or no responsible task:
    the rule of ADR-1137 section 6 names only a task of `hub.task`, `tasks.responsible`)."""
    if pull is None or pull.task_id is None:
        return Step("left", why="no_task")
    if person_wait(pull.labels) is not None:
        return Step("left", why="person")
    return pull.task_id


def _held(connection: Connection, task: TaskRow, now: datetime) -> tuple[Step | None, tuple[Any, ...] | None]:
    """Why the task is left alone (rules 2 to 4, for an open and a closed task alike), else None; and its newest main
    session `(id, state, device, time of its newest transition)` (None without one)."""
    busy = connection.execute(
        _BUSY, {"task": task.id, "running": list(RUNNING), "pending": list(PENDING_OPERATIONS), "mode": COORDINATOR}
    ).fetchone()
    if busy is not None and busy[0]:
        return Step("left", why="working"), None
    newest = connection.execute(_NEWEST, (task.id,)).fetchone()
    if newest is not None and (newest[1] == STOPPING or (newest[3] is not None and newest[3] > now - GUARD_AFTER)):
        return Step("left", why="recent"), newest
    return None, newest


def supervised(connection: Connection, pull: Pull) -> bool:
    """Rule 5 (module docstring): the supervision woke a session for the pull request's head or escalated it, for any
    task; read under the pull request's lock (`step`)."""
    head = Jsonb([{"id": str(pull.pull_id), "head": pull.head_sha}])
    row = connection.execute(_SUPERVISED, (pull.repo_id, pull.number, list(HEAD_ROLES), head)).fetchone()
    return bool(cast(tuple[bool], row)[0])


def _notice(connection: Connection, pull: Pull, task: TaskRow, newest: tuple[Any, ...], now: datetime) -> Step:
    """The notice to a newest main session whose turn has ended; the session the hub started for this head carries
    its notice already (its `start` order)."""
    if _ordered(connection, pull, NOTICE, newest[0]) or _ordered(connection, pull, START, newest[0]):
        return Step("told")
    _order(connection, pull, task, kind=NOTICE, session=newest[0], now=now)
    return Step(NOTICE, device=newest[2])


def _rule_5(connection: Connection, pull: Pull) -> Step | None:
    """Rule 5 while the switch `pull_supervision` is on (module docstring): `busy` while the supervision holds the
    pull request's lock (it decides a task of this pull request now), `left` for a head it woke or escalated, else
    None; the lock, once taken, is held until the caller's transaction ends."""
    if not pull_lock(connection, pull.pull_id):
        return Step("busy")
    if supervised(connection, pull):
        return Step("left", why="supervision")
    return None


def step(
    connection: Connection,
    repo_id: UUID,
    number: int,
    now: datetime,
    *,
    online_seconds: int,
    effects: Effects,
    supervision: bool = False,
) -> Step:
    """The rule for one pull request in the caller's transaction (module docstring); `supervision` is whether the
    switch `pull_supervision` is on (rule 5)."""
    pull = read_pull(connection, repo_id, number)
    found = _unlocked(pull)
    if isinstance(found, Step):
        return found
    if not _prompt_lock(connection, found) or not watch._task_free(connection, found, "UPDATE"):
        return Step("busy")
    # `tasks.responsible` names only a task of `hub.task`, and the hub never deletes a task (E-66); `_unlocked` returned
    # a task, so the pull request was read and is not None - the casts only narrow the types
    task, pull = cast(TaskRow, lock_task(connection, found)), cast(Pull, pull)
    if supervision:
        ruled = _rule_5(connection, pull)
        if ruled is not None:
            return ruled
    held, newest = _held(connection, task, now)
    if held is not None:
        return held
    if task.state != CLOSED and newest is not None and newest[1] in TURN_ENDED:
        return _notice(connection, pull, task, newest, now)
    return _takeover(connection, pull, task, now, online_seconds=online_seconds, effects=effects)


def _takeover(
    connection: Connection, pull: Pull, task: TaskRow, now: datetime, *, online_seconds: int, effects: Effects
) -> Step:
    """A new main session of a closed task or of one whose session ended, once per head; after that, once, the record
    that the hub gives up on this head (module docstring)."""
    if _ordered(connection, pull, START):
        if _ordered(connection, pull, GAVE_UP):
            return Step("told")
        _order(connection, pull, task, kind=GAVE_UP, session=None, now=now)
        return Step(GAVE_UP)
    session = _start(connection, task, now, online_seconds, effects)
    _order(connection, pull, task, kind=START, session=session, now=now)
    return Step(START)
