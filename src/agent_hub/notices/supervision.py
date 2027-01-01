"""The wakes of the hub's supervision as the hub hands them (ADR-1490 section 3, ADR-1316 P4).

- `listed`: every wake (`woken` row of `hub.task_supervision`) of `LIST_WINDOW` that is the newest row of its task
  that is not `delivered` (`agent_hub.supervision.rules.newest`), was not delivered, whose task is open and whose
  session is still the task's newest main session, runs on the requesting device and has ended its turn (`idle`,
  `suspended`), while no input of a person came after the one it was ordered under - a person's prompt comes first,
  and the wake is then decided anew. A wake whose case resolved is ended by a `resolved` row (`rules.decide`), so it
  is no longer the task's newest row and never listed again. The text is the hub's (`agent_hub.supervision.texts`),
  `prompt_id` derived from the wake and the session (`agent_hub.autofix.delivery.prompt_id`), so a repeated hand-over
  is the same prompt and the guest takes it once. A wake for open to-dos (ADR-4681, `agent_hub.supervision.todos`) is
  listed by the same rule with the text of the to-dos that are still open, and not at all when none is. The rows of
  the to-dos and those of the pull requests have a newest row each, so neither kind hides a wake of the other.
- `outcome`: `delivered` appends the `delivered` row once (`agent_hub.supervision.store.delivered`), also after the
  hub escalated that wake (E-66: the report is kept, and the decision, the attention record and the list never take
  a `delivered` row for the task's newest row); `held` and `refused` change nothing - the wake stays listed until the
  hub escalates it (`undelivered`). A wake that is not one of the session's on the device is `404 not_found`. A
  repeated `delivered` is answered from a read without the task's row lock: an outcome that changes nothing writes
  nothing, so its commit waits for no flush of the write-ahead log (ADR-1191). Only the first `delivered` takes the
  task's row and reads the delivery again under it, so a second report that raced it waits and then finds it. The
  task row and the global audit lock of the write are each waited for at most `LOCK_WAIT_MS` (ADR-1191); a held lock
  answers `503` with `Retry-After`, nothing is written, and the device reports again.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.store import person_input
from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.errors import HubError, busy
from agent_hub.notices import model_wake
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.supervision import store, texts
from agent_hub.supervision.rules import OF_TODOS, TURN_ENDED, Row

KIND = "supervision"
LINE = texts.LINE
LOCK_WAIT_MS = 50
LIST_WINDOW = timedelta(days=1)
"""How old a wake the devices are still listed: an undelivered one is escalated after `rules.DELIVERY_BOUND`."""
_NEWEST = (
    "JOIN LATERAL (SELECT s.id, s.device_id, s.state FROM hub.session s WHERE s.task_id = w.task_id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s ON true"
)
_LISTED = (
    "SELECT w.id, w.heads, s.id FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    f" JOIN LATERAL (SELECT DISTINCT ON ({OF_TODOS.format(row='n')}) n.id, n.event, n.heads, n.person_at,"
    " n.session_id, n.at FROM hub.task_supervision n WHERE n.task_id = s.task_id AND n.event <> 'delivered'"
    f" ORDER BY {OF_TODOS.format(row='n')}, n.at DESC, n.id DESC) w ON true"
    " WHERE s.device_id = %(device)s AND s.state NOT IN ('stopped', 'failed') AND s.state = ANY(%(ended)s)"
    " AND s.depth = 0 AND t.state <> 'closed' AND w.event = 'woken' AND w.session_id = s.id AND w.at > %(since)s"
    " AND s.id = (SELECT x.id FROM hub.session x WHERE x.task_id = s.task_id AND x.depth = 0"
    " ORDER BY x.created_at DESC, x.id DESC LIMIT 1)"
    " AND NOT EXISTS (SELECT 1 FROM hub.task_supervision d WHERE d.wake_id = w.id AND d.event = 'delivered')"
    " AND {person} IS NOT DISTINCT FROM w.person_at ORDER BY w.at, w.id LIMIT %(limit)s"
)
"""The wakes of the module docstring, read from the device's live sessions (the partial index `session_device_live`)
and the newest row of each kind (`rules.OF_TODOS`) of each of their tasks, so the wakes of other devices are never read
(ADR-1191)."""
_NAMES = (
    "SELECT p.id::text, r.full_name, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.id = ANY(%s::uuid[])"
)
"""The repository and number of the core pull requests a wake names by their rows (`heads`, ADR-1137)."""
_TODOS = (
    "SELECT i.id::text, i.position, COALESCE(r.full_name, o.repo), COALESCE(i.number, o.number)"
    " FROM hub.task_todo_item i LEFT JOIN hub.core_repo r ON r.id = i.repo_id"
    " LEFT JOIN hub.pull_record_pull o ON o.id = i.pull_id"
    " WHERE i.id = ANY(%s::uuid[]) AND i.state = 'open'"
)
"""The open to-dos a wake names by their rows (ADR-4681), with the pull request whose review opened them."""


def _named(heads: list[dict[str, Any]], names: dict[str, tuple[str, int]]) -> list[dict[str, Any]]:
    """The entries of a wake's `heads` with the repository and number of their core pull request (a row of
    `hub.core_pull` is never deleted, E-66)."""
    return [{**head, "repo": names[head["id"]][0], "number": names[head["id"]][1]} for head in heads]


_ONE = (
    "SELECT w.id, w.event, w.key, w.person_at, w.session_id, w.at, w.wake_id, w.reason, w.task_id"
    f" FROM hub.task_supervision w JOIN hub.task t ON t.id = w.task_id {_NEWEST}"
    " WHERE w.id = %(wake)s AND w.event = 'woken' AND w.session_id = %(session)s AND s.id = w.session_id"
    " AND s.device_id = %(device)s AND t.state <> 'closed'"
)
"""A wake of the session on the device, whatever the session does now: the device reports the delivery after the
session took the prompt and works."""


def listed(connection: Any, device: UUID, limit: int, now: datetime) -> list[dict[str, Any]]:
    """At most `limit` wakes the device is to hand now (module docstring), the oldest first; none for a `limit` below
    one."""
    params = {
        "device": device,
        "ended": list(TURN_ENDED),
        "since": now - LIST_WINDOW,
        "limit": max(limit, 0),
    }
    rows = connection.execute(_LISTED.format(person=person_input("s.task_id")), params).fetchall()
    ids = sorted({head["id"] for _wake, heads, _session in rows for head in heads if "id" in head})
    found = connection.execute(_NAMES, (ids,)).fetchall() if ids else []
    names = {row[0]: (row[1], row[2]) for row in found}
    named = _todos(connection, [head["todo"] for _wake, heads, _session in rows for head in heads if "todo" in head])
    notices = []
    for wake, heads, session in rows:
        todos = [named[head["todo"]] for head in heads if head.get("todo") in named]
        if any("todo" in head for head in heads) and not todos:
            continue  # every to-do it names was done or dropped since; the job ends the wake
        notices.append(
            {
                "id": str(wake),
                "kind": KIND,
                "session_id": str(session),
                "prompt_id": str(prompt_id(cast(UUID, wake), cast(UUID, session))),
                "text": texts.todos_text(todos) if todos else texts.text(_named(heads, names)),
                "line": texts.TODOS_LINE if todos else LINE,
                "covers": [str(wake)],
            }
        )
    return notices


def _todos(connection: Any, ids: list[str]) -> dict[str, dict[str, Any]]:
    """The still open ones of the to-dos the wakes name, by ID, as `texts.todos_text` reads them (`_TODOS`)."""
    found = connection.execute(_TODOS, (ids,)).fetchall() if ids else []
    return {row[0]: {"id": row[0], "position": row[1], "repo": row[2], "number": row[3]} for row in found}


def outcome(
    connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the wake `key` handed to `session` (module docstring)."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    row = connection.execute(_ONE, {"wake": key, "session": session, "device": device}).fetchone()
    if row is None:
        # the hub's continuation after a refusal of the model provider travels as this kind (ADR-4686)
        return model_wake.outcome(connection, device, key, outcome, session=session, now=now)
    if outcome != "delivered":
        unchanged()
        return {"state": "open"}
    if store.was_delivered(connection, key):
        unchanged()  # a repeated report, answered from a read without the task's row lock
        return {"state": "delivered"}
    connection.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT_MS}ms'")
    try:  # the whole write: the audit row of `store.delivered` waits for the global audit lock as well
        task = cast(TaskRow, lock_task(connection, row[8]))
        changed = store.delivered(connection, task, Row(*row[:8]), session, now, device=device)
    except psycopg.errors.LockNotAvailable as held:
        raise busy() from held
    if not changed:
        unchanged()  # a repeated report
    return {"state": "delivered"}
