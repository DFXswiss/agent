"""Mentions named to the hub (ADR-906 section 9; `hub.task_mention`, migration `20261211180947_work_watchers`).

A mention stands in the sealed text of a task's chat or whiteboard, which the hub cannot read. So the client that
stored the text names, in IDs, whom it mentions: `POST /v1/tasks/{task}/mentions` `{event_id, user_ids}` (`task:write`).

- `event_id` is an event of this task that the caller wrote - a prompt, or a whiteboard entry or edit of the task
  level (`EVENT_KINDS`); the person of an agent author is its user (ADR-082). Anything else is `400 request_invalid`
  at `/event_id`: nobody names mentions in another person's text or in a text of another task.
- A named person who reads the task (an active member with access to its workgroup) is stored once per event
  (`task_mention_once`), watches the task from that moment (`agent_hub.watchers.store`, source `mention`) and is told
  `task.mentioned` - once: a repeated request stores and notifies nothing again, a person who mentions themselves is
  not told, and a person the stored entry already reached with `whiteboard.entry` or `task.reply` (the same entry,
  `agent_hub.notifications.rules`) is not told a second time (ADR-906 section 9, "nobody is notified twice"). An edit
  of an entry (`whiteboard.edit`) notifies nobody by itself: a person it newly mentions is told once, and one that an
  earlier event of the same entry mentioned already is not told again (`_reached`).
- A named person who does not read the task is answered in `skipped` and gets nothing (invariant 2). The caller
  named that person and learns only what the member list of the workgroup says anyway.

The answer is `{mentioned, skipped}`, each in the order of the request. Every newly stored mention is an audit row of
the task (`task.mention {event_id, user_id}`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.notifications import work
from agent_hub.notifications.rules import PERSON_OF_AUTHOR, TASK_REPLY, WHITEBOARD, new_id
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, audit
from agent_hub.tasks.links import readable_task
from agent_hub.tasks.service import task_for_write
from agent_hub.watchers import store
from agent_hub.watchers.notification_kinds import TASK_MENTIONED, reference

Connection = psycopg.Connection[Any]
USERS_MAX = 20
"""The most people one request names."""
EVENT_KINDS = ("prompt", "whiteboard.entry", "whiteboard.edit")
"""The kinds of event whose text can hold a mention: the task's chat and its whiteboard."""


EDIT = "whiteboard.edit"


def _reached(
    connection: Connection, task_id: UUID, event_id: UUID, event: tuple[str, str], new: Sequence[UUID]
) -> set[UUID]:
    """Those of the newly mentioned people who were told of this text already (module docstring): for a prompt or a
    new entry, whom the entry reached as `whiteboard.entry` or `task.reply`; for an edit, whom an earlier event of
    the same entry - the entry or another edit - named as mentioned already. A person the edit newly mentions is
    told once, even when the original entry reached them: that told them of the entry, not of the mention."""
    if not new:
        return set()
    ref, kind = event
    if kind == EDIT:
        rows = connection.execute(
            "SELECT m.user_id FROM hub.task_mention m JOIN hub.event e ON e.id = m.event_id"
            " WHERE m.task_id = %s AND m.user_id = ANY(%s) AND m.event_id <> %s AND e.ref::text = %s",
            (task_id, list(new), event_id, ref),
        ).fetchall()
    else:
        rows = connection.execute(
            "SELECT recipient_id FROM hub.notification WHERE task_id = %s AND kind = ANY(%s) AND ref = %s",
            (task_id, [WHITEBOARD, TASK_REPLY], ref),
        ).fetchall()
    return {row[0] for row in rows}


def mention(
    context: HubContext, user: UUID, task_id: UUID, event_id: UUID, users: Sequence[UUID]
) -> tuple[dict[str, Any], Effects]:
    """`POST /v1/tasks/{task}/mentions` (module docstring): the answer and the effects to send after the commit."""
    now, effects, actor = context.clock(), Effects(), Actor("user", user)
    named = list(dict.fromkeys(users))
    with context.pool.connection() as connection, connection.transaction():
        readable_task(connection, user, task_id)  # `404` for a task the caller cannot read, before any `403`
        task = task_for_write(connection, user, task_id)
        event = connection.execute(
            f"SELECT e.ref::text, e.kind FROM hub.event e WHERE e.id = %s AND e.task_id = %s AND e.scope_id = %s"
            f" AND e.kind = ANY(%s) AND {PERSON_OF_AUTHOR} = %s",
            (event_id, task_id, task.wg_id, list(EVENT_KINDS), user),
        ).fetchone()
        if event is None:
            raise HubError("request_invalid", detail={"pointers": ["/event_id"]})
        reading = work.readers(connection, task.wg_id, named)
        new: list[UUID] = []
        for person in named:
            stored = (
                person in reading
                and connection.execute(
                    "INSERT INTO hub.task_mention (id, org_id, task_id, event_id, user_id, by_id, at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (event_id, user_id) DO NOTHING RETURNING id",
                    (new_id(now), task.org_id, task_id, event_id, person, user, now),
                ).fetchone()
            )
            if stored:
                audit(
                    connection,
                    actor,
                    "task.mention",
                    task,
                    now,
                    detail={"event_id": str(event_id), "user_id": str(person)},
                )
                store.add(connection, task, person, store.MENTION, actor=actor, now=now)
                new.append(person)
        told = work.notify(
            connection,
            context.config.features,
            TASK_MENTIONED,
            task,
            set(new) - _reached(connection, task_id, event_id, (event[0], event[1]), new),
            actor=user,
            now=now,
            ref=reference(user, str(event_id)),
        )
        if told:
            work.announce(effects, task_id, now)
        if not new:
            unchanged()
    body = {
        "mentioned": [str(person) for person in named if person in reading],
        "skipped": [str(person) for person in named if person not in reading],
    }
    return body, effects
