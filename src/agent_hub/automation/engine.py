"""The job that runs the rules (ADR-906 section 8; work package WM-14): `automation.rules`.

**Where the events come from.** Every change a trigger names writes an audit row in the transaction of the change
(`agent_hub.automation.catalog`, the triggers). The job reads the audit rows after its cursor (`hub.automation_cursor`)
in the order of `seq`. That order is the order of their commits: `append_audit` gives every row the next `seq` under
the global audit lock, which its transaction holds to its end (`agent_hub.audit.chain.AUDIT_LOCK`), so a row of `seq`
n is committed before n + 1 can be taken. The job reads the newest `seq` first and then only rows up to it, all of
which are committed: it misses no row, also of a transaction that committed late. (The record of a due day,
`hub.task_due_day`, is read through its audit row `task.due` for this reason: its `at` is the job's clock taken before
its insert, so the order of `at` is not the order of the commits, and a cursor over it could pass a row a slower pass
committed later.) A rule reads committed rows only ("certain data", `REVIEW.md`).

**A step** (`step`) reads at most `EVENTS_MAX` events among the next `WINDOW` audit rows (one range of the primary key
of `hub.audit`, then a filter by action), only of organizations that have an enabled rule; while no rule is enabled
anywhere it moves the cursor to the newest row at once. For each event and each enabled rule of its organization whose
trigger it is - and, for a rule of a topic, whose task is in that topic now - the job makes one run, each in a
transaction of its own (`run_one`), then moves the cursor past the event. **A pass** (`run`) makes at most
`PASS_STEPS` steps.

**Off and on again** (invariant 10). While the feature `work_management` is off the job runs no rule and moves no
cursor; its one write is the mark `paused` of its own cursor row, once. The first pass after the feature is on again
moves the cursor to the newest audit row: the events of the time off are not run, so a rule never acts late on a
change made while rules were switched off.

**Once, across a crash.** A run's record, every change its actions make and their audit rows commit in one
transaction, and the record is unique per rule, task and event (`automation_run_once`): a run after a crash finds the
record and leaves the run alone, so no action is carried out twice. The cursor moves after the runs of an event; a
crash before it only repeats the look-up of the runs already recorded. The event's identity (`event_key`) is its audit
row (`seq:<seq>`; `children:<seq>` for the parent of a completed task), so no two changes are one event. A close by the
fields route writes `task.close` and `task.fields` in one request: its `task.close` is no event, the `task.fields` row
is (`_closed_by_fields`).

**One run never holds up the others.** A transient error of the database (`psycopg.errors.OperationalError`: a
deadlock, a serialization failure, a lock or a statement that timed out), a busy workflow or a running follow of the
task's parent (`409 conflict`, `follow_running`, `_following`) rolls the run back and tries it again, at most
`RETRIES` times; after the last try the pass ends at the event and the cursor stays before it, so a passing fault
never consumes an event - only the `PASS_TRIES`-th pass that ends at the same event records the run
`failed` and moves on. Every other refusal of the database or the hub in an action, and a stored condition the catalog
no longer takes, records the run `failed` at once, in the run's transaction. Any other error - of an action (a stored
`field` action naming a field no longer registered), of the loop protection, the rights, the condition, the task's read
or the record - is deterministic: it aborts that transaction, and the run is recorded `failed` in a fresh one
(`run_one`, `_fail`). So no event stops the job.

**Short under the locks.** A run reads everything its actions need before its first write (`_plan`): the audit lock
(`agent_hub.audit.chain.AUDIT_LOCK`) and the task's row lock it takes then are held for a fixed number of statements -
the fields, the watches, the offer, one set-based write of every notice to every recipient once - whatever the number
of `notify` actions and recipients; the catalog refuses an action named twice.

**Children done** fires once per transition "the last open child was completed"; only a completion fires, a move or an
archive (a consequence of the hub, `cause`) never does: the completing row of a child after which no child of its
parent is open and no child came, went, or was completed later (`_children`); a move names the parent it left
(`from_parent_id`), so the job finds a child that went without reading its history (`_moved_away`).

**A saved rule starts at its save.** A rule runs on events after the audit row of its last save (`since_seq`): a rule
saved, changed or enabled never acts on a change made before.

**One at a time.** Every run's transaction takes the cursor's row `FOR UPDATE` first (before any lock of
`agent_hub.workitems.store.LOCK_ORDER`; no request takes it) and checks that the cursor has not passed the event: two
hub processes never run rules at the same time, so the loop protection below, which reads earlier runs, decides on
every run before it.

**As whom** (D-906-7). A run acts with the rights of the person who last saved the rule (`saved_by`), as they are at
the run: that person must still be an admin of the organization and read the task's workgroup as a member - else the
run is recorded `no_access` and its condition is not even judged, so a rule reveals nothing about a task its saver
cannot read; an action needs write access to the workgroup (not archived) as well. A support release gives a rule
nothing (invariant 16). Every change goes through the hub function of a person's change (`agent_hub.tasks.fields.
write_checked`, `agent_hub.watchers.store.add`) under the hub as the actor, with the rule and the run in the audit row
(`agent_hub.sessions.taskstate.RULE_RUN`); its notifications leave nobody out, because a rule is no person.

**The actor of the trigger** is the person who made the change: the audit row's actor of kind `user`. A change by the
person's agent with full access (`agent_id`: one the person connected, or the hosted orchestrator) is the person's own
change (`agent_hub.agents.store.person_of`). The hub, a device, a session, the agent of a session and a rule are no
person.

**Loop protection.** A change a run made names the run in its audit row; the run it triggers belongs to the same chain
(`chain_id`, the first run) one step deeper (`depth`). A run deeper than `DEPTH_MAX` is recorded `depth`, a rule that
ran on the task in the chain already `loop`, and a rule that set out to act (`ACTED`) `THROTTLE` times within
`THROTTLE_WINDOW` in the task's workgroup `throttled` - each without acting. The throttle counts per workgroup, so what
a reader sees on a task never depends on runs on tasks the reader cannot read (invariant 2).

**Outcomes** of a run: `done` (an action changed something), `unchanged`, `not_matched` (the condition is false),
`skipped` (a status the topic's workflow does not have, or a value the task does not take), `no_access`, `failed` (an
action was refused: its changes are rolled back, the run is recorded), `depth`, `loop`, `throttled`.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import store as agents
from agent_hub.automation import catalog
from agent_hub.automation.notification_kinds import AUTOMATION_NOTICE, TASK_AGENT_OFFER, reference
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.features import WORK_MANAGEMENT, Switches
from agent_hub.notifications import work
from agent_hub.notifications.rules import new_id
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, RULE_RUN, TaskRow, audit, lock_task
from agent_hub.tasks import fields, query
from agent_hub.watchers import store as watchers
from agent_hub.workitems.task_fields import FOLLOW_RUNNING

LOG = logging.getLogger("agent_hub.automation")
Connection = psycopg.Connection[Any]
INTERVAL_SECONDS = 5.0
WINDOW = 5000
"""The audit rows one step reads at most (one range of the primary key)."""
EVENTS_MAX = 20
"""The events one step takes at most."""
PASS_STEPS = 20
"""The steps of one pass."""
DEPTH_MAX = 5
"""The deepest run of a chain of rules that acts: the first run has depth 0, so the sixth run of a chain (depth 5) is
the last that acts, and a run caused by a change of it (depth 6) is stopped."""
THROTTLE = 100
THROTTLE_WINDOW = timedelta(hours=1)
"""A rule that ran `THROTTLE` times within `THROTTLE_WINDOW` acts no more until the window has moved on."""
ACTIONS = ("task.create", "task.fields", "task.close", "session.pr_linked", "pr.outcome", "task.due")
"""The audit actions of the triggers' events."""
DONE, UNCHANGED, NOT_MATCHED, SKIPPED, NO_ACCESS, FAILED = (
    "done",
    "unchanged",
    "not_matched",
    "skipped",
    "no_access",
    "failed",
)
DEPTH, LOOP, THROTTLED = "depth", "loop", "throttled"
OUTCOMES = (DONE, UNCHANGED, NOT_MATCHED, SKIPPED, NO_ACCESS, FAILED, DEPTH, LOOP, THROTTLED)
_RULE = "id, org_id, topic_id, trigger, trigger_field, condition, actions, version, saved_by, since_seq"
PASS_TRIES = 5
"""The passes a transient error of the database may end at one event (the cursor stays before it, the next pass tries
again); the last one records the run `failed` and moves on, so no event holds the job up for longer (`step`)."""


@dataclass(frozen=True)
class Event:
    """One trigger's event on one task, read from an audit row."""

    seq: int
    trigger: str
    task: UUID
    key: str
    org: UUID
    person: UUID | None
    """The actor of the trigger when a person made the change (module docstring)."""
    cause: UUID | None
    """The run whose change this is, None when no rule made it."""
    field: str | None = None
    """For `field_changed`: the field that changed (one event per field)."""


@dataclass(frozen=True)
class Rule:
    id: UUID
    org: UUID
    topic: UUID | None
    trigger: str
    field: str | None
    condition: Mapping[str, Any]
    actions: Sequence[Mapping[str, Any]]
    version: int
    saved_by: UUID
    since: int
    """The audit row of the rule's last save: it runs on later events only (`_fits`)."""


class _Repeat(Exception):
    """The run's record exists already: its transaction is rolled back (a concurrent writer recorded it)."""


def _person(connection: Connection, row: Mapping[str, Any]) -> UUID | None:
    """The person of the row (module docstring, "The actor of the trigger")."""
    if row["actor_kind"] != "user" or row["actor_id"] is None:
        return None
    if row["agent_id"] is not None:
        return agents.person_of(connection, UUID(str(row["agent_id"])))
    return UUID(str(row["actor_id"]))


def _cause(detail: Mapping[str, Any]) -> UUID | None:
    """The run whose change the row records; None without one, or for a value that is no ID (the detail schema refuses
    it; an event never stops the job, `run_one`)."""
    found = detail.get("run_id")
    try:
        return UUID(found) if isinstance(found, str) else None
    except ValueError:
        return None


def events_of(connection: Connection, row: Mapping[str, Any]) -> list[Event]:  # noqa: PLR0911 - one per audit action
    """The events of one audit row (module docstring; the triggers of `agent_hub.automation.catalog`)."""
    action, detail, task = row["action"], row["detail"] or {}, row["task_id"]
    if task is None or row["org_id"] is None or row["result"] != "ok":
        return []
    person, cause = _person(connection, row), _cause(detail)
    base = {"seq": row["seq"], "task": task, "org": row["org_id"], "person": person, "cause": cause}
    own = f"seq:{row['seq']}"
    if action == "task.create":
        return [Event(trigger=catalog.TASK_CREATED, key=own, **base)]
    if action == "task.fields":
        return _fields_events(connection, row, detail, base)
    if action == "task.close":
        if _closed_by_fields(connection, row):
            # the same request wrote its `task.fields` row with the status: that row is the event
            return []
        return [Event(trigger=catalog.STATUS_CHANGED, key=own, **base), *_children(connection, row, base)]
    if action == "session.pr_linked":
        return [Event(trigger=catalog.PULL_OPENED, key=own, **base)]
    if action == "pr.outcome" and detail.get("outcome") == "merged":
        return [Event(trigger=catalog.PULL_MERGED, key=own, **base)]
    if action == "task.due" and isinstance(detail.get("day"), str):
        recorded = connection.execute(
            "SELECT 1 FROM hub.task_due_day WHERE task_id = %s AND day = %s::date", (task, detail["day"])
        ).fetchone()
        if recorded is not None:
            return [Event(trigger=catalog.DUE_REACHED, key=f"due:{detail['day']}", **base)]
    return []


def _fields_events(
    connection: Connection, row: Mapping[str, Any], detail: Mapping[str, Any], base: Mapping[str, Any]
) -> list[Event]:
    """The events of a `task.fields` row: a field changed per named field, a status change, and the children done
    of the parent of a task it completed. A `status_id` the row names with `STATUS_KEPT` is the own status a move to
    another topic kept, unchanged (WM-12, ADR-906 section 7): no status changed, so it gives neither a status change
    nor a field changed of `status_id`; the move's other fields are events as always."""
    if "cause" in detail:
        # a move under the container rule or a sub-task that followed its parent: the hub's consequence of a change of
        # configuration or of the parent, which tells no watcher either (ADR-906 section 9)
        return []
    own = f"seq:{row['seq']}"
    kept = detail.get(fields.STATUS_KEPT) is True
    found = [
        Event(trigger=catalog.FIELD_CHANGED, key=own, field=name, **base)
        for name in catalog.trigger_fields()
        if name in detail and not (kept and name == fields.STATUS_ID)
    ]
    if "status" in detail or ("status_id" in detail and not kept):
        found.append(Event(trigger=catalog.STATUS_CHANGED, key=own, **base))
    if detail.get("status") == fields.COMPLETED and "parent_id" not in detail:
        # a request that completes the task and gives it another parent is a move (cases (b) and (c) of the state
        # machine): it fires for neither parent
        found += _children(connection, row, base)
    return found


_LATER = (
    "(SELECT a.seq, a.action, a.detail ->> 'status' AS status FROM hub.audit a WHERE a.org_id = %(org)s"
    " AND a.target_id = %(task)s AND {row} AND (- a.seq) < - %(seq)s::bigint ORDER BY (- a.seq) DESC LIMIT 1)"
)
CLOSED_SQL = (
    f"SELECT n.action, n.status FROM ({_LATER.format(row="a.action = 'task.close'")}"
    f" UNION ALL {_LATER.format(row="a.action = 'task.fields' AND a.detail ? 'status'")}) AS n ORDER BY n.seq LIMIT 1"
)
"""`_closed_by_fields`: the task's next row after `seq` that sets its category. Every row of these two actions names its
task as the target (`agent_hub.sessions.taskstate.audit_row`), so each arm reads the task's rows of one action after
`seq` in the order of the index `audit_org_target_action_newest`, never the task's other rows."""


def _closed_by_fields(connection: Connection, row: Mapping[str, Any]) -> bool:
    """Whether the request of a `task.close` row also wrote the task's `task.fields` row with its status - the fields
    route closes a task that way, so the change is one event, never two. That route appends its `task.close` and then
    its `task.fields` row in one transaction, under the audit lock held to the commit (`agent_hub.tasks.fields.update`,
    `agent_hub.audit.chain.AUDIT_LOCK`): no other request's row of the task can stand between them. So the close is the
    fields route's exactly when the task's next row that sets its category is a `task.fields` row naming `completed` -
    a later close by another path writes a `task.close` of its own first, a reopen a `task.fields` row of another
    category (`CLOSED_SQL`)."""
    key = {"org": row["org_id"], "task": str(row["task_id"]), "seq": row["seq"]}
    found = connection.execute(CLOSED_SQL, key).fetchone()
    return found is not None and (found[0], found[1]) == ("task.fields", fields.COMPLETED)


COMPLETIONS = (
    "(a.action = 'task.fields' AND a.detail ->> 'status' = 'completed' AND NOT a.detail ? 'cause')"
    " OR a.action = 'task.close'"
)
"""The audit rows that complete a task and are events: a `task.fields` row whose category became `completed` (not a
consequence of the hub, `cause`), and a `task.close`. The fields route appends its `task.close` before its
`task.fields` row (`agent_hub.tasks.fields.update`), so the last row of such a request is its `task.fields` row."""
MOVES = "a.action = 'task.fields' AND a.detail ? 'parent_id'"
"""The audit rows that give a task another parent (or none): a `task.fields` row naming `parent_id`."""
SETTLED_SQL = (
    "SELECT c.parent_id FROM hub.task c WHERE c.id = %(child)s AND c.parent_id IS NOT NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.task s WHERE s.parent_id = c.parent_id AND s.status <> 'completed')"
    " AND NOT EXISTS (SELECT 1 FROM hub.task s CROSS JOIN (VALUES ('task.fields'), ('task.close')) AS k (action)"
    "  CROSS JOIN LATERAL (SELECT a.action, a.detail, a.result FROM hub.audit a WHERE a.org_id = s.org_id"
    "  AND a.target_id = s.id::text AND a.action = k.action AND (- a.seq) < - %(seq)s::bigint ORDER BY (- a.seq)) a"
    f"  WHERE s.parent_id = c.parent_id AND a.result = 'ok' AND ({COMPLETIONS} OR {MOVES}))"
)
"""`_children`: the child's present parent when every child of it is completed and none of them has a completion or a
move after `seq` - one probe of the index `audit_org_target_action_newest` per child (at most `CHILDREN_MAX` of
`agent_hub.workitems.task_fields`) and action, in that index's own order, never the range of the primary key after
`seq`, which holds the rows of every task. These rows name their task as the target (`CLOSED_SQL`)."""


def _children(connection: Connection, row: Mapping[str, Any], base: Mapping[str, Any]) -> list[Event]:
    """`children_done` on the parent of a completed task, once per transition "the last open child was completed" -
    only a completion fires, a move never does (ADR-906 section 8, "Built by WM-14"). The event is the completing row of
    a child, on the parent the child has now, when:

    - every child the parent has now is completed, and none of them - the completed child included - has a completing
      row or a move later in the chain (children completed one after another before a pass are one event, the last
      row's; a child reopened and completed again is a new transition with a row of its own; a repeated request writes
      no row; a child that moved after its completion, or into the parent after it, leaves it without an event);
    - no task that was a child of the parent at that row moved away later (`_moved_away`).

    So a change of the parent's children after the completion and before the job reads it leaves the completion without
    an event: the job judges the state at the completion only where no child came or went since. The parent the child
    has now is the parent it had at the row exactly then: a move of the child after the row is a move into its present
    parent."""
    settled = connection.execute(SETTLED_SQL, {"child": row["task_id"], "seq": row["seq"]}).fetchone()
    seq = row["seq"]
    if settled is None or _moved_away(connection, row["org_id"], settled[0], seq):
        return []
    return [Event(trigger=catalog.CHILDREN_DONE, key=f"children:{seq}", **{**base, "task": settled[0]})]


MOVED_AWAY_SQL = (
    "SELECT count(*), bool_or(a.action = 'task.fields' AND a.detail ->> 'from_parent_id' = %(parent)s::text),"
    " bool_or(a.action = 'task.fields' AND a.detail ? 'parent_id' AND NOT a.detail ? 'from_parent_id')"
    " FROM (SELECT action, detail FROM hub.audit WHERE org_id = ANY(%(orgs)s::uuid[]) AND seq > %(seq)s"
    "  ORDER BY org_id, seq DESC LIMIT %(cap)s) a"
)
"""`_moved_away`: one range of the index `audit_org` in its own order (`org_id`, `seq` DESC), at most `WINDOW` + 1
rows, nothing read per row. The newest rows first: whether the organization holds more than `WINDOW` rows after `seq`,
and whether one of them is a move from the parent, is the same question in either order. The organization is named as
an array of one (`orgs`), never as an equality the planner folds into a constant: so `org_id` stays part of the order,
which only `audit_org` gives, and the planner never takes the primary key, whose range after `seq` holds the rows of
every organization (with an equality it did: 200,000 rows of another organization read and dropped)."""


def _moved_away(connection: Connection, org: UUID, parent: UUID, seq: int) -> bool:
    """Whether a task that was a child of `parent` at the audit row `seq` moved later - or whether the job cannot tell:
    it reads the organization's next `WINDOW` audit rows (the index `audit_org`); a move among them names the parent the
    task left (`from_parent_id`, `agent_hub.workitems.task_fields.audit_detail`), and the first move of a child of
    `parent` after `seq` names `parent`. A move that names no parent it left (a row of a hub before that detail) cannot
    tell, and neither can more rows than `WINDOW`: the completion has no event, and the job writes the line
    `UNDECIDED` (WARNING) with the completion's audit row and the reason (`window`, `unnamed_move`) and counts it
    (`undecided`). The trace is a log line of the operator, never a run record: a record on the parent would tell its
    readers that the organization wrote many rows, also of workgroups they cannot read (invariant 2)."""
    scanned, moved, unnamed = cast(tuple[int, bool | None, bool | None], connection.execute(
        MOVED_AWAY_SQL, {"orgs": [org], "parent": parent, "seq": seq, "cap": WINDOW + 1}
    ).fetchone())  # fmt: skip
    if moved:
        # a child of the parent left it: whatever else the rows hold
        return True
    reason = WINDOW_PASSED if scanned > WINDOW else UNNAMED_MOVE if unnamed else None
    if reason is None:
        return False
    UNDECIDED_COUNT[reason] += 1
    LOG.warning("%s seq=%s reason=%s", UNDECIDED, seq, reason)
    return True


UNDECIDED = "automation.children_undecided"
"""The log line of a completion `children_done` cannot judge (`_moved_away`)."""
WINDOW_PASSED, UNNAMED_MOVE = "window", "unnamed_move"
UNDECIDED_COUNT: Counter[str] = Counter()
"""The completions this process could not judge, by reason (`_moved_away`): the count of the log lines `UNDECIDED`."""


def _rules(connection: Connection, orgs: Sequence[UUID]) -> dict[UUID, list[Rule]]:
    """The enabled rules of the organizations, by organization, in the order of their IDs."""
    rows = connection.execute(
        f"SELECT {_RULE} FROM hub.automation_rule WHERE state = 'enabled' AND org_id = ANY(%s::uuid[]) ORDER BY id",
        (list(orgs),),
    ).fetchall()
    found: dict[UUID, list[Rule]] = {}
    for row in rows:
        rule = Rule(*row)
        found.setdefault(rule.org, []).append(rule)
    return found


def _fits(rule: Rule, event: Event) -> bool:
    """The event is the rule's trigger, after the rule's last save (a rule saved or enabled never acts on a change made
    before, even one the cursor has not passed yet)."""
    return (
        rule.trigger == event.trigger and (rule.field is None or rule.field == event.field) and event.seq > rule.since
    )


def _cursor(connection: Connection, *, lock: bool) -> int:
    return int(
        cast(
            tuple[int],
            connection.execute(
                f"SELECT seq FROM hub.automation_cursor WHERE id = 1{' FOR UPDATE' if lock else ''}"
            ).fetchone(),
        )[0]
    )


def _move(connection: Connection, seq: int, now: datetime) -> None:
    """Move the cursor forward to `seq` (never back); a hold of an event it passes ends (`step`)."""
    connection.execute(
        "UPDATE hub.automation_cursor SET seq = GREATEST(seq, %(seq)s), at = %(at)s,"
        " held_tries = CASE WHEN held_seq <= %(seq)s THEN 0 ELSE held_tries END,"
        " held_seq = CASE WHEN held_seq <= %(seq)s THEN NULL ELSE held_seq END WHERE id = 1",
        {"seq": seq, "at": now},
    )


def _hold(pool: Any, event: Event, held: tuple[int | None, int], now: datetime) -> None:
    """The pass ends at `event` (a transient error outlasted the tries of a run, `run_one`): the cursor stays before it,
    so the next pass takes it again, and the passes ended at it are counted (`PASS_TRIES`)."""
    tries = held[1] + 1 if held[0] == event.seq else 1
    with transaction(pool) as connection:
        _cursor(connection, lock=True)
        _move(connection, event.seq - 1, now)
        connection.execute(
            "UPDATE hub.automation_cursor SET held_seq = %s, held_tries = %s WHERE id = 1", (event.seq, tries)
        )


def _audit_rows(connection: Connection, after: int, upto: int, orgs: Sequence[UUID]) -> list[dict[str, Any]]:
    found = connection.execute(
        "SELECT seq, at, action, result, actor_kind, actor_id, agent_id, org_id, task_id, detail FROM hub.audit"
        " WHERE seq > %s AND seq <= %s AND action = ANY(%s::text[]) AND org_id = ANY(%s::uuid[])"
        " ORDER BY seq LIMIT %s",
        (after, upto, list(ACTIONS), list(orgs), EVENTS_MAX),
    ).fetchall()
    names = ("seq", "at", "action", "result", "actor_kind", "actor_id", "agent_id", "org_id", "task_id", "detail")
    return [dict(zip(names, item, strict=True)) for item in found]


def step(pool: Any, switches: Switches, clock: Any) -> int:
    """One step (module docstring); the number of audit rows it passed (0: nothing new, or the pass ends at an event a
    transient error holds, `_hold`)."""
    with transaction(pool) as connection:
        cursor = _cursor(connection, lock=False)
        held = cast(tuple[int | None, int], connection.execute(
            "SELECT held_seq, held_tries FROM hub.automation_cursor WHERE id = 1"
        ).fetchone())  # fmt: skip
        newest = cast(tuple[int | None], connection.execute("SELECT max(seq) FROM hub.audit").fetchone())[0] or 0
        if newest <= cursor:
            return 0
        orgs = [row[0] for row in connection.execute(
            "SELECT DISTINCT org_id FROM hub.automation_rule WHERE state = 'enabled'"
        ).fetchall()]  # fmt: skip
        # while no rule is enabled anywhere, nothing after the cursor can run a rule: the cursor moves to the newest row
        upto = min(cursor + WINDOW, newest) if orgs else newest
        found = _audit_rows(connection, cursor, upto, orgs) if orgs else []
        if len(found) == EVENTS_MAX:
            upto = found[-1]["seq"]
        events = [event for row in found for event in events_of(connection, row)]
        rules = _rules(connection, sorted({event.org for event in events}))
    for event in events:
        final = held[0] == event.seq and held[1] + 1 >= PASS_TRIES
        for rule in rules.get(event.org, []):
            if not _fits(rule, event):
                continue
            try:
                run_one(pool, switches, clock, event, rule, final=final)
            except _Held:
                LOG.warning("automation.rules: a transient error holds the event %s for a later pass", event.seq)
                _hold(pool, event, held, clock())
                return 0
    with transaction(pool) as connection:
        _cursor(connection, lock=True)
        _move(connection, upto, clock())
    return upto - cursor


def _switch(pool: Any, switches: Switches, clock: Any) -> bool:
    """The switch of the feature, as the cursor keeps it (module docstring, "Off and on again"): while the feature is
    off the job marks the cursor paused once and does nothing else; the first pass after it is on again moves the
    cursor to the newest audit row, so no event of the time off is run. Whether to go on."""
    on = switches.enabled(WORK_MANAGEMENT)
    with transaction(pool) as connection:
        paused = bool(cast(tuple[bool], connection.execute(
            "SELECT paused FROM hub.automation_cursor WHERE id = 1 FOR UPDATE"
        ).fetchone())[0])  # fmt: skip
        if not on:
            if not paused:
                connection.execute("UPDATE hub.automation_cursor SET paused = TRUE, at = %s WHERE id = 1", (clock(),))
            return False
        if paused:
            newest = cast(tuple[int | None], connection.execute("SELECT max(seq) FROM hub.audit").fetchone())[0] or 0
            connection.execute(
                "UPDATE hub.automation_cursor SET paused = FALSE, seq = GREATEST(seq, %s), at = %s WHERE id = 1",
                (newest, clock()),
            )
    return True


def run(context: Any) -> int:
    """One pass of the job `automation.rules` (module docstring); the audit rows it passed."""
    switches: Switches = context.config.features
    if not _switch(context.pool, switches, context.clock):
        return 0
    total = 0
    for _ in range(PASS_STEPS):
        passed = step(context.pool, switches, context.clock)
        if not passed:
            break
        total += passed
    return total


# --- one run ---


@dataclass(frozen=True)
class _Task:
    row: TaskRow
    topic: UUID | None
    assignee: UUID | None


def _task(connection: Connection, task: UUID) -> _Task | None:
    found = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason, topic_id, assignee_id FROM hub.task WHERE id = %s",
        (task,),
    ).fetchone()
    return None if found is None else _Task(TaskRow(*found[:6]), found[6], found[7])


def _chain(connection: Connection, event: Event, run: UUID) -> tuple[UUID, int]:
    """The chain of the run and its depth: the cause's chain one deeper, else a chain of its own."""
    if event.cause is not None:
        found = connection.execute(
            "SELECT chain_id, depth FROM hub.automation_run WHERE id = %s", (event.cause,)
        ).fetchone()
        if found is not None:
            return found[0], int(found[1]) + 1
    return run, 0


ACTED = (DONE, UNCHANGED, SKIPPED, FAILED)
"""The outcomes of runs that set out to act: the throttle counts these alone, so a rule that seldom matches is not
stopped by the events it does not match."""
_ACTED_SQL = ", ".join(f"'{outcome}'" for outcome in ACTED)
"""`ACTED` as SQL literals, the predicate of the partial index `automation_run_recent` of the migration."""
THROTTLE_SQL = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.automation_run WHERE rule_id = %s AND wg_id = %s AND at > %s"
    f" AND outcome IN ({_ACTED_SQL}) LIMIT %s) r"
)
"""The throttle's count (`_stopped`): the outcomes are literals, so the planner proves the predicate of the partial
index `automation_run_recent` from the statement's text and reads at most the bound of its entries, whatever number of
runs that did not act the window holds."""


def _stopped(connection: Connection, rule: Rule, task: TaskRow, chain: tuple[UUID, int], now: datetime) -> str | None:
    """The loop protection's outcome for a run, None when it may act (module docstring). The throttle counts the runs
    of the rule in the task's own workgroup: an outcome a reader sees on a task never depends on runs on tasks of
    another workgroup, which the reader may not read (invariant 2)."""
    if chain[1] > DEPTH_MAX:
        return DEPTH
    again = connection.execute(
        "SELECT 1 FROM hub.automation_run WHERE chain_id = %s AND rule_id = %s AND task_id = %s LIMIT 1",
        (chain[0], rule.id, task.id),
    ).fetchone()
    if again is not None:
        return LOOP
    recent = cast(
        tuple[int],
        connection.execute(THROTTLE_SQL, (rule.id, task.wg_id, now - THROTTLE_WINDOW, THROTTLE)).fetchone(),
    )[0]
    return THROTTLED if recent >= THROTTLE else None


def _access(connection: Connection, rule: Rule, task: _Task) -> str | None:
    """The saver's access to the task's workgroup as a member of its organization, None without it (module docstring):
    `read` or `write`; an archived workgroup is read only."""
    if rights.org_role(connection, rule.org, rule.saved_by) != "admin":
        return None
    access = rights.wg_access(connection, task.row.wg_id, rule.saved_by)
    if access == rights.WRITE and rights.wg_archived(connection, task.row.wg_id):
        return rights.READ
    return access


def _matches(connection: Connection, rule: Rule, event: Event, task: _Task, now: datetime) -> bool:
    actor = rule.condition.get("actor")
    if actor == catalog.PERSON and event.person is None:
        return False
    if actor == catalog.NOBODY and event.person is not None:
        return False
    if actor not in (None, catalog.PERSON, catalog.NOBODY) and str(event.person) != actor:
        return False
    where = catalog.where_of(rule.condition)
    if where is None:
        return True
    # a rule has no reader (ADR-906 section 8): the catalog refused every function of a reader, so the reader only
    # carries the time of the run and the UTC day (invariant 15)
    reader = query.Reader(user=rule.saved_by, now=now)
    clauses, params = query.condition(where, reader)
    found = connection.execute(
        f"SELECT EXISTS (SELECT 1 FROM hub.task t WHERE t.id = %s AND {' AND '.join(clauses)})",
        (task.row.id, *params),
    ).fetchone()
    return bool(cast(tuple[bool], found)[0])


def _who(value: str, event: Event) -> UUID | None:
    if value == catalog.ACTOR:
        return event.person
    return UUID(value)


def _changes(rule: Rule, event: Event) -> dict[str, Any]:
    """The fields the rule's actions set, in the form of `PUT /v1/tasks/{task}/fields`."""
    changes: dict[str, Any] = {}
    known = fields.registered()
    for action in rule.actions:
        kind = action["kind"]
        if kind == catalog.STATUS:
            if "status_id" in action:
                changes["status_id"] = UUID(action["status_id"])
            else:
                changes["status"] = action["status"]
        elif kind == catalog.ASSIGN:
            target = action["to"]
            if target == catalog.NOBODY:
                changes["assignee_id"] = None
            elif target != catalog.ACTOR or event.person is not None:
                changes["assignee_id"] = _who(target, event)
        elif kind == catalog.FIELD:
            name = action["field"]
            changes[name] = known[name].parse(action["value"], f"/{name}")
    return changes


@dataclass(frozen=True)
class _Plan:
    """What a run's actions do, resolved by reads before its first audited write (`_plan`): the run takes the global
    audit lock (`agent_hub.audit.chain.AUDIT_LOCK`, held to its commit) with its first audited write, and the task's row
    lock with its first write, so everything that needs neither is done before either."""

    changes: dict[str, Any]
    """The fields the actions set (`_changes`)."""
    watch: list[UUID]
    """The people the `watch` actions add, in their order."""
    told: set[UUID]
    """Every recipient of every `notify` action, each once: told in one set-based write (`work.notify_each`)."""
    offer: bool
    offered: UUID | None
    """The person an `offer` is made to (None: nobody of the task may write it)."""
    stale: UUID | None
    """The person of the task's open offer who may no longer write the task: that offer lapses (`_offer`)."""


def _plan(connection: Connection, rule: Rule, event: Event, task: _Task) -> _Plan:
    """The run's actions, resolved before its writes (`_Plan`). The task's assignee after the run is the one an
    `assign` action sets, else the present one; its watchers after the run are the present ones, the people its
    `watch` actions add and that assignee (an assignment adds a watch, `agent_hub.watchers`). Whom a row finally
    reaches - a reader of the workgroup with the kind switched on - `work.notify_each` decides."""
    changes = _changes(rule, event)
    assignee: UUID | None = changes.get("assignee_id", task.assignee)
    watch = [person for action in rule.actions if action["kind"] == catalog.WATCH
             for person in [_who(action["who"], event)] if person is not None]  # fmt: skip
    told: set[UUID] = set()
    for action in rule.actions:
        if action["kind"] != catalog.NOTIFY:
            continue
        to = action["to"]
        if to == "assignee":
            told |= _some(assignee)
        elif to == "reporter":
            told.add(task.row.owner_id)
        elif to == "watchers":
            told |= {*watchers.watching(connection, task.row.id), *watch, *_some(assignee)}
        else:
            told |= _some(_who(to, event))
    offer = any(action["kind"] == catalog.OFFER for action in rule.actions)
    offered = stale = None
    if offer:
        offered = next((person for person in (assignee, task.row.owner_id)
                        if person is not None and rights.wg_access(connection, task.row.wg_id, person) == rights.WRITE),
                       None)  # fmt: skip
        held = connection.execute(
            "SELECT offered_to FROM hub.automation_offer WHERE task_id = %s AND state = 'open'", (task.row.id,)
        ).fetchone()
        person = None if held is None else held[0]
        if person is not None and rights.wg_access(connection, task.row.wg_id, person) != rights.WRITE:
            stale = person
    return _Plan(changes, watch, told, offer, offered, stale)


def _some(person: UUID | None) -> set[UUID]:
    return set() if person is None else {person}


def _offer(  # noqa: PLR0917 - the parts of one run
    connection: Connection, switches: Switches, rule: Rule, run: UUID, task: TaskRow, plan: _Plan, now: datetime
) -> tuple[bool, list[Any]]:
    """The offer to start an agent (ADR-906 section 8): recorded on the task and told to the person who may start -
    the assignee where that person may write the task, else its owner - unless an offer is open already. An open offer
    whose person may no longer write the task lapses first (`lapsed`, the time in `answered_at`, nobody answered it;
    never deleted), so it never blocks the task's offers for good. It starts nothing."""
    if plan.stale is not None:
        connection.execute(
            "UPDATE hub.automation_offer SET state = 'lapsed', answered_at = %s"
            " WHERE task_id = %s AND state = 'open' AND offered_to = %s",
            (now, task.id, plan.stale),
        )
    offer = new_id(now)
    stored = connection.execute(
        "INSERT INTO hub.automation_offer (id, rule_id, run_id, org_id, wg_id, task_id, offered_to, created_at, state)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open') ON CONFLICT (task_id) WHERE state = 'open' DO NOTHING"
        " RETURNING id",
        (offer, rule.id, run, task.org_id, task.wg_id, task.id, plan.offered, now),
    ).fetchone()
    if stored is None:
        return False, []
    audit(connection, HUB, "task.offer", task, now, detail={"offer_id": str(offer)})
    told = work.notify(
        connection,
        switches,
        TASK_AGENT_OFFER,
        task,
        [] if plan.offered is None else [plan.offered],
        actor=None,
        now=now,
        ref=reference(rule.id, offer),
    )
    return True, told


def _act(  # noqa: PLR0917 - the parts of one run
    connection: Connection,
    switches: Switches,
    rule: Rule,
    run: UUID,
    event: Event,
    task: _Task,
    now: datetime,
    effects: Effects,
) -> str:
    """Carry out the actions (module docstring); the outcome. Everything that needs no lock is read first (`_plan`);
    then the fields, the watches, the offer and one set-based write of every notice, in a fixed number of statements
    whatever the number of `notify` actions and of their recipients - so the run holds the audit lock and the task's
    row lock for a bounded time."""
    plan = _plan(connection, rule, event, task)
    changed = False
    if plan.changes:
        written = fields.write_checked(
            connection, switches, task.row.id, (task.row.wg_id, task.row.org_id), plan.changes, now=now, actor=HUB,
            effects=effects,
        )  # fmt: skip
        changed = written is not None
    else:
        # the task's row before a watch or an offer, as the fields route's write takes it (`LOCK_ORDER` step 3)
        lock_task(connection, task.row.id)
    for person in plan.watch:
        changed |= watchers.add(connection, task.row, person, watchers.RULE, actor=HUB, now=now)
    offered: list[Any] = []
    if plan.offer:
        made, offered = _offer(connection, switches, rule, run, task.row, plan, now)
        changed |= made
    if offered:
        work.announce(effects, task.row.id, now)
    ref = reference(rule.id, run)
    told = work.notify_each(
        connection, switches, AUTOMATION_NOTICE, [(task.row, person) for person in sorted(plan.told)], actor=None,
        now=now, ref=ref,
    ) if plan.told else []  # fmt: skip
    if told:
        work.announce_ref(effects, AUTOMATION_NOTICE, ref, now)
    return DONE if changed or offered or told else UNCHANGED


_SKIPPING = frozenset({"request_invalid"})
"""A refusal of an action that skips the run (a status the topic's workflow does not have, a value the task does not
take); every other refusal fails it."""


def _record(  # noqa: PLR0917 - the parts of one run
    connection: Connection,
    rule: Rule,
    run: UUID,
    event: Event,
    task: _Task,
    chain: tuple[UUID, int],
    outcome: str,
    now: datetime,
) -> None:
    """The run's record, in the transaction of its actions; a record that exists already rolls it back (`_Repeat`)."""
    if not _store(connection, rule, run, event, (task.row.org_id, task.row.wg_id), chain, outcome, now):
        raise _Repeat


def _store(  # noqa: PLR0917 - the parts of one record
    connection: Connection,
    rule: Rule,
    run: UUID,
    event: Event,
    scope: tuple[UUID, UUID],
    chain: tuple[UUID, int],
    outcome: str,
    now: datetime,
) -> bool:
    """Insert the record of a run (`scope`: the task's organization and workgroup); False when the run is recorded
    already (`automation_run_once`)."""
    stored = connection.execute(
        "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq, event_key,"
        " chain_id, depth, outcome, acted_as, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (rule_id, task_id, event_key) DO NOTHING RETURNING id",
        (run, rule.id, rule.version, scope[0], scope[1], event.task, event.trigger, event.seq, event.key, chain[0],
         chain[1], outcome, rule.saved_by, now),
    ).fetchone()  # fmt: skip
    return stored is not None


def _decide(  # noqa: PLR0917, PLR0911 - the parts of one run, one outcome each
    connection: Connection,
    switches: Switches,
    rule: Rule,
    run: UUID,
    event: Event,
    task: _Task,
    chain: tuple[UUID, int],
    now: datetime,
    effects: Effects,
    *,
    last: bool = True,
    final: bool = True,
) -> str:
    """The outcome of one run, its actions carried out where they may (module docstring). A run whose actions met a
    transient error of the database (`psycopg.errors.OperationalError`: a deadlock, a serialization failure, a lock or
    a statement that timed out), a busy workflow or a running follow (`_following`) is tried again (`_Retry`), at
    most `RETRIES` times; after the last try the pass ends at the event (`_Held`), and in the last pass that may
    (`final`) the run is recorded `failed`.
    Every other refusal of the database or of the hub fails the run alone: one rule
    never holds up the others."""
    stopped = _stopped(connection, rule, task.row, chain, now)
    if stopped is not None:
        return stopped
    access = _access(connection, rule, task)
    if access is None:
        return NO_ACCESS
    try:
        matched = _matches(connection, rule, event, task, now)
    except HubError:
        # a stored condition the catalog no longer takes (a field of a feature that is off, a removed field)
        return FAILED
    if not matched:
        return NOT_MATCHED
    if access != rights.WRITE:
        return NO_ACCESS
    token = RULE_RUN.set((rule.id, run))
    # the actions' frames and signals are kept only once their savepoint holds: a refused action rolls back its
    # changes, and nothing of them is sent
    acted = Effects()
    try:
        with connection.transaction():
            outcome = _act(connection, switches, rule, run, event, task, now, acted)
    except psycopg.errors.OperationalError:
        # transient: a deadlock, a serialization failure, a lock or a statement that timed out (`run_one`)
        return _again(last, final)
    except psycopg.Error:
        # a check of the database refused the change (`task_key_exhausted`, a sprint that closed meanwhile, ...)
        return FAILED
    except HubError as error:
        if error.code == "unavailable" or _following(error):
            # a change of the topic's workflow holds it, or the follow of the task's parent (both end by themselves)
            return _again(last, final)
        return SKIPPED if error.code in _SKIPPING else FAILED
    finally:
        RULE_RUN.reset(token)
    effects.extend(acted)
    return outcome


RETRIES = 3
"""The tries of a run that met a transient error of the database, a busy workflow or a running follow."""


def _following(error: HubError) -> bool:
    """Whether an action was refused because the sub-tasks of the task's parent are still following it (`409
    conflict`, `follow_running`, `agent_hub.workitems.task_fields`): transient by construction - the job
    `workitems.follow` ends every follow `done` or `failed` within bounded steps -, so the run is tried again like one
    that met a busy workflow; once the follow ended, the write is judged as any other (a sub-task takes its parent's
    topic, or the write is refused `hierarchy` and the run fails). Every other `conflict` fails the run at once."""
    return error.code == "conflict" and (error.detail or {}).get("reason") == FOLLOW_RUNNING


class _Retry(Exception):
    """The run's transaction is rolled back and the run tried again."""


class _Held(Exception):
    """A transient error outlasted the run's tries: the pass ends at its event, which the next pass takes again
    (`step`, `PASS_TRIES`)."""


def _again(last: bool, final: bool) -> str:
    """The signal to try again; on the last try the end of the pass (`_Held`), or `failed` in the last pass that may
    end at the event (`final`)."""
    if not last:
        raise _Retry
    if final:
        return FAILED
    raise _Held


def run_one(pool: Any, switches: Switches, clock: Any, event: Event, rule: Rule, *, final: bool = True) -> str | None:
    """One run of `rule` on the event's task in a transaction of its own (module docstring), tried at most `RETRIES`
    times; its outcome, None when nothing was recorded (the cursor passed the event meanwhile, the rule changed, the
    task is not the rule's, or the run is recorded already).

    An error outside the actions' savepoint - in the loop protection, the rights, the condition, the record, an
    operational error of the database - aborts the run's transaction. A transient one (`psycopg.errors.
    OperationalError`: a deadlock, a serialization failure, a lock or a statement that timed out), here or in an
    action (`_decide`), tries the run again, at most `RETRIES` times; after that the pass ends at the event (`_Held`,
    the cursor stays before it) and a later pass tries again - only in the last pass that may end at it (`final`,
    `PASS_TRIES`) is the run recorded `failed`. Every other error is deterministic: the run is recorded `failed` at
    once, in a fresh transaction (`_fail`). So a passing fault never consumes an event, and no event stops the job.

    The run's frames and signals are sent after its commit, outside this handling (`Effects.flush`, as every writer of
    the hub sends them): a publisher or subscriber that fails there is logged by `flush` and `agent_hub.signals.emit`
    and never turns the committed run into an error, so nothing of it is lost but what that one receiver missed."""
    attempt = 1
    while True:
        try:
            outcome, effects = _try(pool, switches, clock, event, rule, last=attempt >= RETRIES, final=final)
        except _Retry:
            attempt += 1
        except _Held:
            raise
        except psycopg.errors.OperationalError:
            if attempt < RETRIES:
                attempt += 1
                continue
            LOG.exception("automation.rules: the run of rule %s on task %s met a transient error", rule.id, event.task)
            if not final:
                raise _Held from None
            return _fail(pool, clock, event, rule)
        except Exception:
            LOG.exception("automation.rules: the run of rule %s on task %s failed", rule.id, event.task)
            return _fail(pool, clock, event, rule)
        else:
            effects.flush()
            return outcome


def _fail(pool: Any, clock: Any, event: Event, rule: Rule) -> str | None:
    """Record the run `failed` in a transaction of its own after its own was aborted (`run_one`), on the same terms as
    a run (`_try`): the cursor has not passed the event, the rule is enabled and the event its trigger, the task exists
    in the rule's organization and, for a rule of a topic, in that topic, the run is not recorded yet. It reads no more
    than those rows (none of the steps that may have failed); its chain is its own, depth 0."""
    with transaction(pool) as connection:
        if _cursor(connection, lock=True) >= event.seq:
            return None
        current = connection.execute(
            f"SELECT {_RULE} FROM hub.automation_rule WHERE id = %s AND state = 'enabled'", (rule.id,)
        ).fetchone()
        scope = connection.execute(
            "SELECT org_id, wg_id, topic_id FROM hub.task WHERE id = %s", (event.task,)
        ).fetchone()
        if current is None or scope is None:
            return None
        held = Rule(*current)
        if not _fits(held, event) or scope[0] != held.org or held.topic not in (None, scope[2]):
            return None
        now = clock()
        run = new_id(now)
        stored = _store(connection, held, run, event, (scope[0], scope[1]), (run, 0), FAILED, now)
    return FAILED if stored else None


def _try(
    pool: Any, switches: Switches, clock: Any, event: Event, rule: Rule, *, last: bool, final: bool
) -> tuple[str | None, Effects]:
    """One try of a run in its transaction: its outcome (None: nothing recorded, `run_one`) and the effects to send
    once it committed."""
    effects = Effects()
    try:
        with transaction(pool) as connection:
            if _cursor(connection, lock=True) >= event.seq:
                return None, effects
            current = connection.execute(
                f"SELECT {_RULE} FROM hub.automation_rule WHERE id = %s AND state = 'enabled'", (rule.id,)
            ).fetchone()
            if current is None or not _fits(Rule(*current), event):
                return None, effects
            held = Rule(*current)
            task = _task(connection, event.task)
            if task is None or task.row.org_id != held.org or (held.topic is not None and held.topic != task.topic):
                return None, effects
            known = connection.execute(
                "SELECT 1 FROM hub.automation_run WHERE rule_id = %s AND task_id = %s AND event_key = %s",
                (held.id, task.row.id, event.key),
            ).fetchone()
            if known is not None:
                return None, effects
            now = clock()
            run = new_id(now)
            chain = _chain(connection, event, run)
            outcome = _decide(connection, switches, held, run, event, task, chain, now, effects, last=last, final=final)
            _record(connection, held, run, event, task, chain, outcome, now)
    except _Repeat:
        return None, Effects()
    return outcome, effects
