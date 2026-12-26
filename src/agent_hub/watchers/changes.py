"""What a change of a task does for its watchers (ADR-906 section 9; work package WM-16a): the automatic watchers
and the notification rows of `task.assigned`, `task.status` and `task.changed`.

Every function takes the hub's switches and does nothing while `work_management` is off (invariant 10): no watcher
row, no notification row, and inside a request no extra read. Four occasions:

- `created` (inside `POST /v1/tasks`): the creator watches the task, and so does the person it was captured for,
  who is told `task.assigned`.
- `snapshot` and `changed` (around the write of the task's fields, inside its transaction and under the task's row
  lock: `PUT /v1/tasks/{task}/fields`): `changed` compares the stored values of the registered task fields
  (`agent_hub.tasks.fields`) with the snapshot. It reads the registry only - a field tells its watchers when its
  entry says `notifies`, and with the kind its entry names (`notify_kind`, else `task.changed`) - so the package of
  a new field changes nothing here. A new assignee watches the task and is told `task.assigned`; the watchers are
  told once per write: the kind of the first changed field that names one (`task.status` for a status), else
  `task.changed`, with the names of the changed fields.
- `status_moved` (inside `POST /v1/tasks/{task}/prompts`): the hub itself moved the status because an agent starts
  on the prompt (todo, or a closed task's completed, becomes inProgress); the watchers are told `task.status`.
- `closed` (after the commit of any close, from the signal `task.state`): the watchers are told `task.status`. A
  write that completes a task therefore tells through this path alone, whichever route, job or agent closed it:
  `changed` writes no row for a write that closes the task, by whichever field (it asks the task's state before and
  after the write, not the value of one field); a person it assigns the finished task to still watches it.
- `requested` (inside the registration of `person.request`, `agent_hub.tasks.requests.create`): a session captured
  the task for another person; the owner watches it as its creator and the person as its assignee, and nobody is
  told `task.assigned` - the attention record `needs_decision/assigned` tells the person (`task.attention`). A task
  captured with `task.capture` has no assignee: only the owner watches it.

**Nobody is notified twice** (ADR-906 section 9, "Compatible"). One write tells a person once: the new assignee gets
`task.assigned` and not also the watchers' row. Against the existing kinds: a person the write makes the one the task
waits for (`task.attention` with the reason `assigned`, ADR-351 - a `todo` task without an agent that is assigned
to another person than its owner) is told by that kind alone; the owner and the assignee of a task assigned to
another person, who hear of its close by `task.reply` (ADR-351), get no `task.status` for that close. The acting
person is never told of their own change; a change no person made (the hub, an agent's session) leaves nobody out.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.store import acting_user
from agent_hub.attention.derive import ASSIGNED
from agent_hub.features import WORK_MANAGEMENT, Switches
from agent_hub.notifications import work
from agent_hub.notifications.rules import Notification
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow
from agent_hub.tasks import fields
from agent_hub.watchers import store
from agent_hub.watchers.notification_kinds import FIELDS_MAX, TASK_ASSIGNED, TASK_CHANGED, TASK_STATUS, reference

Connection = psycopg.Connection[Any]
ASSIGNEE = "assignee_id"
Snapshot = tuple[Mapping[str, Any], UUID | None, bool]
"""A task before a write: the stored values of the registered fields, the person it waits for, and whether it is
closed."""
_TASK = "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"
_CLOSED = "SELECT state = 'closed' FROM hub.task WHERE id = %s"


def _closed(connection: Connection, task_id: UUID) -> bool:
    found = connection.execute(_CLOSED, (task_id,)).fetchone()
    return found is not None and bool(found[0])


def _awaited(connection: Connection, task_id: UUID) -> UUID | None:
    """The person the task waits for as the one it was captured for (`task.attention` tells them, ADR-351)."""
    found = connection.execute(
        "SELECT ref_id FROM hub.task_attention WHERE task_id = %s AND category = %s AND reason = %s",
        (task_id, *ASSIGNED),
    ).fetchone()
    return None if found is None else found[0]


def _assigned(
    connection: Connection, switches: Switches, task: TaskRow, assignee: UUID, *, actor: Actor, now: datetime
) -> list[Notification]:
    """`task.assigned` to the new assignee, unless `task.attention` tells them that the task waits for them."""
    if _awaited(connection, task.id) == assignee:
        return []
    ref = reference(actor.id)
    return work.notify(connection, switches, TASK_ASSIGNED, task, [assignee], actor=actor.id, now=now, ref=ref)


def created(
    connection: Connection,
    switches: Switches,
    task: TaskRow,
    assignee: UUID | None,
    *,
    now: datetime,
    effects: Effects,
) -> None:
    """A task was created by its owner (module docstring); call it after the task's attention record was written."""
    if not switches.enabled(WORK_MANAGEMENT):
        return
    actor = Actor("user", task.owner_id)
    store.add(connection, task, task.owner_id, store.CREATOR, actor=actor, now=now)
    if assignee is None:
        return
    store.add(connection, task, assignee, store.ASSIGNEE, actor=actor, now=now)
    if _assigned(connection, switches, task, assignee, actor=actor, now=now):
        work.announce(effects, task.id, now)


def requested(
    connection: Connection, switches: Switches, task: TaskRow, assignee: UUID | None, *, actor: Actor, now: datetime
) -> None:
    """A task a session captured for `assignee` with `person.request`, or for nobody with `task.capture` (module
    docstring), in the registration's transaction; `actor` is the session that asked."""
    if not switches.enabled(WORK_MANAGEMENT):
        return
    store.add(connection, task, task.owner_id, store.CREATOR, actor=actor, now=now)
    if assignee is not None:
        store.add(connection, task, assignee, store.ASSIGNEE, actor=actor, now=now)


def snapshot(connection: Connection, switches: Switches, task_id: UUID) -> Snapshot | None:
    """The task before a write (`Snapshot`); None while the feature is off."""
    if not switches.enabled(WORK_MANAGEMENT):
        return None
    # the three parts in one statement (ADR-1191): the values `fields.stored` reads, then what `_awaited` and `_closed`
    # read, of the same row
    names = tuple(fields.registered())
    row = cast(
        tuple[Any, ...],
        connection.execute(
            f"SELECT {', '.join(names)}, (SELECT a.ref_id FROM hub.task_attention a WHERE a.task_id = t.id"
            " AND a.category = %s AND a.reason = %s LIMIT 1), t.state = 'closed' FROM hub.task t WHERE t.id = %s",
            (*ASSIGNED, task_id),
        ).fetchone(),
    )
    return dict(zip(names, row[: len(names)], strict=True)), row[len(names)], bool(row[len(names) + 1])


def changed(
    connection: Connection,
    switches: Switches,
    task: TaskRow,
    before: Snapshot | None,
    *,
    user: UUID | None,
    now: datetime,
    effects: Effects,
    after: Mapping[str, Any] | None = None,
    actor: Actor | None = None,
) -> None:
    """The write of `user` between `snapshot` and now changed the task (module docstring). `after`: the stored values
    of the registered fields as the writer read them once its writes of the task's row were done
    (`agent_hub.tasks.fields.update`); None: read here. `actor`: who made the change when it is not the person `user`
    - the hub for a rule's change (ADR-906 section 8), with `user` None: no person is left out."""
    if before is None:
        return
    after = fields.stored(connection, task.id) if after is None else after
    known = fields.registered()
    names = [name for name, entry in known.items() if entry.notifies and before[0][name] != after[name]]
    if not names:
        return
    actor = Actor("user", user) if actor is None else actor
    assignee = after[ASSIGNEE] if ASSIGNEE in names else None
    if assignee is not None:
        store.add(connection, task, assignee, store.ASSIGNEE, actor=actor, now=now)
    if _closed(connection, task.id) and not before[2]:
        # the write closed the task - by the status of the base or by any other field whose value closes it: the
        # close tells the watchers (`closed`), so this write tells nothing beside it
        return
    written: list[Notification] = []
    if assignee is not None:
        written += _assigned(connection, switches, task, assignee, actor=actor, now=now)
    # a person this write makes the one the task waits for hears of it by `task.attention` alone
    awaited = _awaited(connection, task.id)
    covered = {assignee, awaited if awaited != before[1] else None}
    kind = next(filter(None, (known[name].notify_kind for name in names)), TASK_CHANGED)
    recipients = set(store.watching(connection, task.id)) - covered
    ref = reference(user, ",".join(names[:FIELDS_MAX]))
    written += work.notify(connection, switches, kind, task, recipients, actor=user, now=now, ref=ref)
    if written:
        work.announce(effects, task.id, now)


def status_moved(
    connection: Connection, switches: Switches, task: TaskRow, *, user: UUID, now: datetime, effects: Effects
) -> None:
    """The prompt of `user` made the hub move the task's status (module docstring)."""
    if not switches.enabled(WORK_MANAGEMENT):
        return
    recipients = store.watching(connection, task.id)
    ref = reference(user, fields.STATUS)
    if work.notify(connection, switches, TASK_STATUS, task, recipients, actor=user, now=now, ref=ref):
        work.announce(effects, task.id, now)


def _person(connection: Connection, by: UUID | None) -> UUID | None:
    """The person behind the actor of a transition (the user of an agent account); None for the hub, a device or an
    agent's session, which are no person."""
    if by is None:
        return None
    user = acting_user(connection, by)
    known = connection.execute("SELECT 1 FROM hub.user_identity WHERE user_id = %s", (user,)).fetchone()
    return None if known is None else user


def closed(connection: Connection, switches: Switches, task_id: UUID) -> list[Notification]:
    """`task.status` to the watchers of a task that was closed (module docstring), written at the time of the close;
    the caller publishes the rows. The caller asks the switch before it opens its transaction
    (`agent_hub.watchers.signals`), and the kind's own gate holds whoever calls (`agent_hub.notifications.work`)."""
    found = connection.execute(
        "SELECT at, by_id FROM hub.task_transition WHERE task_id = %s AND state = 'closed' ORDER BY seq DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    row = connection.execute(_TASK, (task_id,)).fetchone()
    if found is None or row is None:
        return []
    task, (at, by) = TaskRow(*row), found
    parties = connection.execute(
        # the two parties of a task assigned to another person hear of the close by `task.reply` (ADR-351)
        "SELECT owner_id, assignee_id FROM hub.task WHERE id = %s AND assignee_id <> owner_id",
        (task_id,),
    ).fetchone()
    person = _person(connection, by)
    recipients = set(store.watching(connection, task_id)) - set(parties or ())
    ref = reference(person, fields.STATUS)
    return work.notify(connection, switches, TASK_STATUS, task, recipients, actor=person, now=at, ref=ref)
