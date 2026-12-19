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
`PASS_STEPS` steps. While the feature `work_management` is off the job does nothing and writes nothing (invariant 10).

**Once, across a crash.** A run's record, every change its actions make and their audit rows commit in one
transaction, and the record is unique per rule, task and event (`automation_run_once`): a run after a crash finds the
record and leaves the run alone, so no action is carried out twice. The cursor moves after the runs of an event; a
crash before it only repeats the look-up of the runs already recorded. The event's identity (`event_key`) is the audit
row (`seq:<seq>`) except for a status change, which is the task and the time of its request (`status:<time>`): a close
by the fields route writes `task.close` and `task.fields` in one request, and one change is one event.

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

**The actor of the trigger** is the person who made the change: the audit row's actor of kind `user` without an agent
(`agent_id`). The hub, a device, an agent's session, an agent's request and a rule are no person.

**Loop protection.** A change a run made names the run in its audit row; the run it triggers belongs to the same chain
(`chain_id`, the first run) one step deeper (`depth`). A run deeper than `DEPTH_MAX` is recorded `depth`, a rule that
ran on the task in the chain already `loop`, and a rule that ran `THROTTLE` times within `THROTTLE_WINDOW` `throttled`
- each without acting.

**Outcomes** of a run: `done` (an action changed something), `unchanged`, `not_matched` (the condition is false),
`skipped` (a status the topic's workflow does not have, or a value the task does not take), `no_access`, `failed` (an
action was refused: its changes are rolled back, the run is recorded), `depth`, `loop`, `throttled`.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.automation import catalog
from agent_hub.automation.notification_kinds import AUTOMATION_NOTICE, TASK_AGENT_OFFER, reference
from agent_hub.crypto.encoding import format_time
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
"""The deepest run of a chain of rules that acts: a run caused by a change of the fifth run of its chain is stopped."""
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
_RULE = "id, org_id, topic_id, trigger, trigger_field, condition, actions, version, saved_by"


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


class _Repeat(Exception):
    """The run's record exists already: its transaction is rolled back (a concurrent writer recorded it)."""


def _person(row: Mapping[str, Any]) -> UUID | None:
    if row["actor_kind"] == "user" and row["agent_id"] is None and row["actor_id"] is not None:
        return UUID(str(row["actor_id"]))
    return None


def _cause(detail: Mapping[str, Any]) -> UUID | None:
    found = detail.get("run_id")
    return UUID(found) if isinstance(found, str) else None


def events_of(connection: Connection, row: Mapping[str, Any]) -> list[Event]:  # noqa: PLR0911 - one per audit action
    """The events of one audit row (module docstring; the triggers of `agent_hub.automation.catalog`)."""
    action, detail, task = row["action"], row["detail"] or {}, row["task_id"]
    if task is None or row["org_id"] is None or row["result"] != "ok":
        return []
    base = {"seq": row["seq"], "task": task, "org": row["org_id"], "person": _person(row), "cause": _cause(detail)}
    own = f"seq:{row['seq']}"
    if action == "task.create":
        return [Event(trigger=catalog.TASK_CREATED, key=own, **base)]
    if action == "task.fields":
        return _fields_events(connection, row, detail, base)
    if action == "task.close":
        at = format_time(row["at"])
        return [
            Event(trigger=catalog.STATUS_CHANGED, key=f"status:{at}", **base),
            *_children(connection, task, at, base),
        ]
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
    of the parent of a task it completed."""
    if "cause" in detail:
        # a move under the container rule or a sub-task that followed its parent: the hub's consequence of a change of
        # configuration or of the parent, which tells no watcher either (ADR-906 section 9)
        return []
    at = format_time(row["at"])
    found = [
        Event(trigger=catalog.FIELD_CHANGED, key=f"seq:{row['seq']}", field=name, **base)
        for name in catalog.trigger_fields()
        if name in detail
    ]
    if "status" in detail or "status_id" in detail:
        found.append(Event(trigger=catalog.STATUS_CHANGED, key=f"status:{at}", **base))
    if detail.get("status") == fields.COMPLETED:
        found += _children(connection, row["task_id"], at, base)
    return found


def _children(connection: Connection, child: UUID, at: str, base: Mapping[str, Any]) -> list[Event]:
    """`children_done` on the parent of a completed task whose direct children are all completed now."""
    found = connection.execute(
        "SELECT p.id FROM hub.task c JOIN hub.task p ON p.id = c.parent_id WHERE c.id = %s"
        " AND NOT EXISTS (SELECT 1 FROM hub.task s WHERE s.parent_id = p.id AND s.status <> 'completed')",
        (child,),
    ).fetchone()
    if found is None:
        return []
    return [Event(trigger=catalog.CHILDREN_DONE, key=f"children:{at}:{child}", **{**base, "task": found[0]})]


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
    return rule.trigger == event.trigger and (rule.field is None or rule.field == event.field)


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
    """Move the cursor forward to `seq` (never back)."""
    connection.execute("UPDATE hub.automation_cursor SET seq = GREATEST(seq, %s), at = %s WHERE id = 1", (seq, now))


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
    """One step (module docstring); the number of audit rows it passed (0: nothing new)."""
    with transaction(pool) as connection:
        cursor = _cursor(connection, lock=False)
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
        for rule in rules.get(event.org, []):
            if _fits(rule, event):
                run_one(pool, switches, clock, event, rule)
    with transaction(pool) as connection:
        _cursor(connection, lock=True)
        _move(connection, upto, clock())
    return upto - cursor


def run(context: Any) -> int:
    """One pass of the job `automation.rules` (module docstring); the audit rows it passed."""
    switches: Switches = context.config.features
    if not switches.enabled(WORK_MANAGEMENT):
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


def _stopped(connection: Connection, rule: Rule, task: UUID, chain: tuple[UUID, int], now: datetime) -> str | None:
    """The loop protection's outcome for a run, None when it may act (module docstring)."""
    if chain[1] > DEPTH_MAX:
        return DEPTH
    again = connection.execute(
        "SELECT 1 FROM hub.automation_run WHERE chain_id = %s AND rule_id = %s AND task_id = %s LIMIT 1",
        (chain[0], rule.id, task),
    ).fetchone()
    if again is not None:
        return LOOP
    recent = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM (SELECT 1 FROM hub.automation_run WHERE rule_id = %s AND at > %s"
            " AND outcome NOT IN ('depth', 'loop', 'throttled') LIMIT %s) r",
            (rule.id, now - THROTTLE_WINDOW, THROTTLE),
        ).fetchone(),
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


def _notify(  # noqa: PLR0917 - the parts of one run
    connection: Connection, switches: Switches, rule: Rule, run: UUID, task: _Task, to: str, event: Event, now: datetime
) -> list[Any]:
    """`automation.notice` to the recipients an action `notify` names (`catalog.NOTIFY_TO`, or one person)."""
    if to == "assignee":
        named = [task.assignee] if task.assignee is not None else []
    elif to == "reporter":
        named = [task.row.owner_id]
    elif to == "watchers":
        named = watchers.watching(connection, task.row.id)
    else:
        person = _who(to, event)
        named = [] if person is None else [person]
    ref = reference(rule.id, run)
    return work.notify(connection, switches, AUTOMATION_NOTICE, task.row, named, actor=None, now=now, ref=ref)


def _offer(  # noqa: PLR0917 - the parts of one run
    connection: Connection, switches: Switches, rule: Rule, run: UUID, task: _Task, now: datetime
) -> tuple[bool, list[Any]]:
    """The offer to start an agent (ADR-906 section 8): recorded on the task and told to the person who may start -
    the assignee where that person may write the task, else its owner - unless an offer is open already. It starts
    nothing."""
    held = task
    offered = None
    for person in (held.assignee, held.row.owner_id):
        if person is not None and rights.wg_access(connection, held.row.wg_id, person) == rights.WRITE:
            offered = person
            break
    offer = new_id(now)
    stored = connection.execute(
        "INSERT INTO hub.automation_offer (id, rule_id, run_id, org_id, wg_id, task_id, offered_to, created_at, state)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open') ON CONFLICT (task_id) WHERE state = 'open' DO NOTHING"
        " RETURNING id",
        (offer, rule.id, run, held.row.org_id, held.row.wg_id, held.row.id, offered, now),
    ).fetchone()
    if stored is None:
        return False, []
    audit(connection, HUB, "task.offer", held.row, now, detail={"offer_id": str(offer)})
    told = work.notify(
        connection,
        switches,
        TASK_AGENT_OFFER,
        held.row,
        [] if offered is None else [offered],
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
    """Carry out the actions in their order (module docstring); the outcome."""
    changed = False
    told: list[Any] = []
    changes = _changes(rule, event)
    if changes:
        written = fields.write_checked(
            connection, switches, task.row.id, (task.row.wg_id, task.row.org_id), changes, now=now, actor=HUB,
            effects=effects,
        )  # fmt: skip
        changed = written is not None
    else:
        # the task's row before a watch or an offer, as the fields route's write takes it (`LOCK_ORDER` step 3)
        lock_task(connection, task.row.id)
    locked = cast(_Task, _task(connection, task.row.id))
    for action in rule.actions:
        kind = action["kind"]
        if kind == catalog.WATCH:
            person = _who(action["who"], event)
            if person is not None:
                changed |= watchers.add(connection, locked.row, person, watchers.RULE, actor=HUB, now=now)
        elif kind == catalog.NOTIFY:
            told += _notify(connection, switches, rule, run, locked, action["to"], event, now)
        elif kind == catalog.OFFER:
            offered, more = _offer(connection, switches, rule, run, locked, now)
            changed |= offered
            told += more
    if told:
        work.announce(effects, task.row.id, now)
    return DONE if changed or told else UNCHANGED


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
    stored = connection.execute(
        "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq, event_key,"
        " chain_id, depth, outcome, acted_as, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (rule_id, task_id, event_key) DO NOTHING RETURNING id",
        (run, rule.id, rule.version, task.row.org_id, task.row.wg_id, task.row.id, event.trigger, event.seq, event.key,
         chain[0], chain[1], outcome, rule.saved_by, now),
    ).fetchone()  # fmt: skip
    if stored is None:
        raise _Repeat


def _decide(  # noqa: PLR0917 - the parts of one run
    connection: Connection,
    switches: Switches,
    rule: Rule,
    run: UUID,
    event: Event,
    task: _Task,
    chain: tuple[UUID, int],
    now: datetime,
    effects: Effects,
) -> str:
    """The outcome of one run, its actions carried out where they may (module docstring)."""
    stopped = _stopped(connection, rule, task.row.id, chain, now)
    if stopped is not None:
        return stopped
    access = _access(connection, rule, task)
    if access is None:
        return NO_ACCESS
    if not _matches(connection, rule, event, task, now):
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
    except HubError as error:
        if error.code == "unavailable":
            # a change of the topic's workflow holds it: the run is left to the next pass, unrecorded
            raise
        return SKIPPED if error.code in _SKIPPING else FAILED
    finally:
        RULE_RUN.reset(token)
    effects.extend(acted)
    return outcome


def run_one(pool: Any, switches: Switches, clock: Any, event: Event, rule: Rule) -> str | None:
    """One run of `rule` on the event's task in a transaction of its own (module docstring); its outcome, None when
    nothing was recorded (the cursor passed the event meanwhile, the rule changed, the task is not the rule's, or the
    run is recorded already)."""
    effects = Effects()
    try:
        with transaction(pool) as connection:
            if _cursor(connection, lock=True) >= event.seq:
                return None
            current = connection.execute(
                f"SELECT {_RULE} FROM hub.automation_rule WHERE id = %s AND state = 'enabled'", (rule.id,)
            ).fetchone()
            if current is None or not _fits(Rule(*current), event):
                return None
            held = Rule(*current)
            task = _task(connection, event.task)
            if task is None or task.row.org_id != held.org or (held.topic is not None and held.topic != task.topic):
                return None
            known = connection.execute(
                "SELECT 1 FROM hub.automation_run WHERE rule_id = %s AND task_id = %s AND event_key = %s",
                (held.id, task.row.id, event.key),
            ).fetchone()
            if known is not None:
                return None
            now = clock()
            run = new_id(now)
            chain = _chain(connection, event, run)
            outcome = _decide(connection, switches, held, run, event, task, chain, now, effects)
            _record(connection, held, run, event, task, chain, outcome, now)
    except _Repeat:
        return None
    effects.flush()
    return outcome
