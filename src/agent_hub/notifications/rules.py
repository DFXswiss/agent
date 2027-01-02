"""In-app notifications (03-api.md section 4.9, 02-data-model.md section 2.6, ADR-020): the rules that create them.

A `notification` row holds no content of a task: recipient, kind, org, workgroup, task, a reference and two times. The
reference is made of IDs and fixed words; only that of `branch.red` and `branch.green` also names a repository and a
branch. Rules:

- `whiteboard.entry` (`notify_whiteboard`, inside the transaction that stores and projects a new entry sent with
  `notify:true`): one row for every user who reads the entry's level - org level: the active user members of the org;
  workgroup and task level: the active users with access to the workgroup - except the author, `ref` = the entry. The
  same transaction writes the session pings (`agent_hub.notifications.pings`) and the audit row `whiteboard.notify`
  (`{level, recipients}`, `event_id` = the entry's event; always written, also with no recipient, because the
  whiteboard rebuild reads the entry's `notify` flag from it).
- `task.idle` (`task_rule`): to the task owner when the task became `idle` because its main session went
  `working` -> `idle` after at least `IDLE_AFTER` of `working` (device times of the two session transitions);
  `created_at` = the hub receive time of the `idle` transition. A turn that long whose end told nobody, because the
  task then waited for something that ends by itself (ADR-4783) or its work went on, is not lost: the rule runs again
  when such a wait ends without a turn (`attention.rested`), and the end of a shorter turn tells it as well
  (`_idle_end`). Nothing is told once a person wrote to the task after the long turn, and no end twice, also not to
  another owner later (`_UNTOLD`).
- `task.failed` (`task_rule`): to the task owner when the task became `failed`; `created_at` = the task transition.
  Both task rules notify an owner only while the owner still reads the task's workgroup. No `task.idle` is written
  while the task's attention record is `needs_decision` or `blocked` (`task.attention` covers it, ADR-076 section 5)
  or says that an instruction still waits for the device (`pending/device`, `PROMPT_WAITS`, ADR-4783), and no
  `task.failed` while it is `needs_decision` for another reason than an open question or approval
  (`ASKED_REASONS`): the question was notified when it opened, and the owner must still learn of the failure (ADR-076
  addendum 2026-12-14). A record that waits for a person by name (`assigned`) holds back neither: it was notified
  when the step was recorded and stays while an agent works on the step (ADR-2911 decision 5) - except while that agent
  waits for credit, a device or model quota (the record's `need`), which `task.attention` told the owner.
- `task.attention` (`attention_rule`, KOR-39): to the task owner (while the owner reads the workgroup) when the task's
  attention record entered an occasion of `needs_decision` or `blocked` and still is in it - for `needs_decision/
  assigned` (a task captured for another person, ADR-351) and `needs_decision/confirmation` (a send a person must
  confirm, ADR-4759) to that person instead -, once per occasion
  (`ref` = `<category>:<reason>:<seq>`). What an agent on an open step waits for (the record's `need`, ADR-2911
  decision 5) is an occasion of its own with the need as its reason, told to the owner also while the notice of the
  step itself is unread, as the step is told while a notice of its waiting agent is; the two requests below follow it
  as well. Causes that concern the whole workgroup
  (`WG_WIDE`: no computer, computer unreachable, all busy) notify an owner once per workgroup and reason while an
  earlier such notification is unread (`ref` = `<category>:<reason>:wg`). A task that stands still because the provider
  refused a login (`needs_decision/model_refused` with the task's reason `model_authentication_failed`) notifies the
  person who can renew that login once, however many tasks wait for it (`subscription.attention`,
  `agent_hub.models.refused_login`, ADR-4686); without a subscription record the owner is told once per workgroup. Of a
  subagent that waits for a model access that does not exist (`blocked/model_access_missing`, a deleted credential) the
  owner is told once per wait, however often its order is renewed or the record changes, and also while the main session
  of the task works on (`access_rule`). A
  `blocked` record of a failed task is covered by `task.failed` and notifies nothing; `created_at` = the hub time of the
  rule.
- `operator.request` (`request_rule`, ADR-079 section 4, rule E-05): when a task's attention record enters an occasion
  of `credit_empty` (reason `credit_exhausted`) or of `device_missing` with the task waiting
  `platform_access_required`, every user with the platform role `operator` is asked: an account-level row (no org,
  `ref` = `<reason>:<org>`), once per organization and reason per occasion - not again after an earlier request of the
  same organization and reason that is newer than the last answer (`credit.changed` of the org; an
  `org_platform_access` of the org or a `platform_policy` in the platform log) - and, against a flood of
  organizations, not while an earlier request of the same reason is unread (the operator's list of waiting work,
  `GET /v1/platform/waiting`, names every organization). Without any operator nothing is written and the hub logs
  `operator_request_unanswered`.
- `device.needed` (`request_rule`, ADR-079 section 4): when a task's record enters `device_missing` while it waits
  `no_device` (the organization may assign a device itself), every admin of the organization except the task owner
  (who has `task.attention`) is asked to assign a computer, once per workgroup while an earlier one is unread (`ref`
  = the workgroup).
- `invite.accepted` (`invite_rule`): to the admin who created the org invitation (while still an admin of the org;
  never to the accepting subject itself), `ref` = the subject (user or device).
- `model.switched` (`switch_rule`, KOR-50, ADR-081 section 5): to the task owner (while the owner reads the task's
  workgroup) when the hub stores a runner's audit row `session.model_switched`, `ref` =
  `<from_access>:<to_access>:<until or empty>`; `created_at` = the receive time.
- `prompt.waiting_for_device` (`waiting_rule`, KOR-46, ADR-083 section 3): to the author of a prompt that waits for a
  device - routed to a main session without a device (none was online) or whose device is offline
  (`agent_hub.tasks.service`), or pending on a device that went offline (`device.presence`, the subscriber of
  `agent_hub.notifications.signals`); `ref` = the prompt event. Once per prompt and author (a later wait of the same
  prompt notifies nobody again), and only while the author still reads the task's workgroup.
- `subscription.attention` (`agent_hub.subscriptions.need`, 2026-12-01): to the owner of a subscription that cannot be
  measured, or soon will not be, when the device that measures it reports a new blocker - only a person can go on (a
  check for humans, a login in the subscription's own way, a mailbox). An account-level row (no org), `ref` =
  `<blocker>:<record ID>:<cause>`, not again while the same one is unread; written inside the outbox push, sent after
  its commit.
- `task.reply` (`notify_reply`, `closed_rule`, ADR-351): on a task assigned to another person than its owner, the
  answer and the follow-up question travel between the two: a new task-level whiteboard entry (inside the storing
  transaction; `ref` = the entry, nothing for an entry sent with `notify:true`, which notifies every reader already)
  and the close of the task (`ref` = `completed`, `created_at` = the close) reach the owner and the assignee except
  the author or closer (the user of an agent), each only while it reads the task's workgroup, once per reference.
- `skills.failed` (`agent_hub.notifications.skills`, ADR-433 section 5): to every admin of the organization when the
  hub stores a runner's audit row `session.skills` with the outcome `failed`; `ref` = `skills:<setting>:<error>`, not
  again while the same one is unread.
- `host.waiting` (`host_waiting_rule`, ADR-904 section 4, stage S4b): to the task owner when the hub admits a host
  operation of the owner's laptop bridge (`agent_hub.hostbridge.service.admit`) that waits for the laptop with
  `wait_seconds` because the bridge is not connected - "a session wants your laptop"; `ref` = the operation, once per
  operation (an operation is admitted once) and not again for the same task while an earlier one is unread, only
  while the owner reads the task's workgroup. It names no command, path
  or parameter; written in the admitting transaction and sent after its commit (also as a push notification).
- `model.access_none` (`no_access_rule`, 2026-12-14): to every admin of an organization when the hub's access decision
  orders a session a wait, or the periodic job finds a session of the organization waiting
  (`agent_hub.models.occasions.outage`), while every subscription of the organization of every agent program (its
  further subscriptions and the further programs' subscriptions it holds) is used up as a whole or exhausted or blocked
  by a limit the hub keeps (`agent_hub.models.access.org_outage`, the organization's state alone) - `ref` the earliest
  true release, none while one of them has no known release (a time of the next try is no release). Once per outage: not
  again for an admin while no session of the organization got an order on one of its subscriptions without a wait since
  the earlier row, so many waiting sessions and every next try notify once; written in the deciding transaction or the
  job's transaction of that organization and sent after its commit (also as a push notification).
- `message.direct` (`direct_message_rule`, ADR-1050 C5): to the recipient person of a new direct message, inside the
  transaction that stores it (`agent_hub.directmessages.store`); `ref` = `<sender person>:<message>`.
- `deploy.attention` (`write_deploy`, ADR-849 section 7): to each person asked for an open deploy request who reads
  the target's workgroup, once per request and person (`agent_hub.deploy.attention`), `ref` =
  `deploy:<target>:<request ID>`, no task; written in the transaction that inserts the person's attention record and
  sent after its commit (also as a push notification).
- `workgroup.merge_constraints` (`agent_hub.notifications.constraints`, ADR-1316 D-7): to every admin of the
  organization when the hub cannot merge for a workgroup because it keeps no current merge constraints of the newest
  settings event; `ref` = `<cause>:<scope_seq>`, once per admin, workgroup, settings event and cause, no task; written
  and sent by the notification worker.
- `measuring.standstill` (`standstill_rule`, ADR-2852): to the assignee, else the owner, of the task the measuring
  runs of an organization belong to when one of its runs stands still, only while that person reads the task's
  workgroup; `ref` = the run. Once per standstill: the job that notices it (`agent_hub.measuring.standstill`) writes
  the row in the transaction that keeps the standstill, which also sends it (`tell_rows`).
- `measuring.standstill_over` (`standstill_over_rule`, ADR-2852): to the person who was told of that standstill, only
  while that person reads the workgroup, when the run moves again or ends; `ref` = the run. Once per standstill, written
  and sent by the transaction that ends it.
- `branch.red` and `branch.green` (`branch_rule`, ADR-4979): to the admins of the organization and the people
  responsible for the pull requests in question when a listed branch of a core repository turned red, and to the same
  when it is green again; `ref` = `<red phase>:<causes>:<owner>/<name>:<branch>`, no task. Each once per red phase:
  `agent_hub.pulls.redbranch.notices` writes the rows in the transaction that opens or ends the phase; a later one of
  its own notes the notice as sent, and its commit sends the frames (`tell_rows`).
- `rotation.required` is no longer created (KOR-34, ADR-058 section 3: owed rotations run silently in the admins'
  browsers, 06-web.md section 11 job 4); the kind stays valid so that existing rows still list and render.

The after-commit rules run from the subscribers of `agent_hub.notifications.signals` and are idempotent: a row whose
recipient, kind, org, task, reference and time match an existing row is not written again (task and invitation rules),
so a repeated signal never notifies twice. `task_rule`, `attention_rule` and `request_rule` read what they tell again
under the global audit lock and the lock of the task's row (`_lock`), in the transaction that writes the row: a signal
that arrives late tells nothing of a task that went on, and of two hub processes the later one sees the row of the
former. They wait for these locks and for that of a refused login for a moment only, and the subscriber repeats a
refused one. They take the time from a clock, and that of the row only once they hold the locks: a row never claims to
be older than an answer that was stored while its rule waited. The row of a refused login alone takes its time before
that wait, since a login renewed meanwhile still closes its notice. The requests to many people are one statement
(`_write_unasked`), for every other writer of the hub waits for the audit lock meanwhile.

Every created row goes to the recipient's browsers as the stream frame `notification` (`publish_rows`, after the
commit, or `tell_rows`, with a commit), with the hub's `detail` and `target` (`agent_hub.notifications.view`) and the
recipient's unread count, read after the commit of the row.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.store import acting_user
from agent_hub.attention.derive import (
    ACCESS_MISSING,
    ASSIGNED,
    BLOCKED,
    CLOSED,
    MODEL_REFUSED,
    NAMED_PERSON,
    NEEDS_DECISION,
    OCCASIONS,
    PROMPT_WAITS,
    QUESTION_TYPES,
    RESULT_UNREAD,
    UNPROVEN,
    WG_WIDE,
)
from agent_hub.audit.chain import AuditRow, append_audit, wait_audit_lock
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs.turns import WAITS_MS, bound
from agent_hub.notifications import pings, view
from agent_hub.push import sender, store
from agent_hub.sessions.derive import stands_still, unserved_subagents_sql
from agent_hub.stream.bus import tell_all
from agent_hub.stream.publish import Audience, Published, publish
from agent_hub.tasks import requests
from agent_hub.whiteboards.projection import NOTIFY_ACTION, ORG, BoardEvent
from agent_hub.whiteboards.projection import TASK as TASK_LEVEL

Connection = psycopg.Connection[Any]
Clock = Callable[[], datetime]
LOG = logging.getLogger("agent_hub.notifications")
FRAME = "notification"
"""The stream frame of a row (`agent_hub.stream.publish`)."""
WHITEBOARD, TASK_IDLE, TASK_FAILED = "whiteboard.entry", "task.idle", "task.failed"
TASK_ATTENTION = "task.attention"
INVITE_ACCEPTED, ROTATION_REQUIRED = "invite.accepted", "rotation.required"
MODEL_SWITCHED = "model.switched"
WAITING_FOR_DEVICE = "prompt.waiting_for_device"
IDLE_AFTER = timedelta(seconds=10)
PERSON_OF_AUTHOR = "COALESCE((SELECT a.user_id FROM hub.agent a WHERE a.id = e.author_id), e.author_id)"
"""SQL of the person of an event `e`: the user of an agent author, else the author (as `acting_user`)."""
COLUMNS = "id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at, read_at"


@dataclass(frozen=True)
class Notification:
    """One notification row."""

    id: UUID
    recipient_id: UUID
    kind: str
    org_id: UUID | None
    wg_id: UUID | None
    task_id: UUID | None
    ref: str | None
    created_at: datetime
    read_at: datetime | None
    unread: int = 0
    """The recipient's unread count (`agent_hub.push.store.unread`), read by `publish_rows` after the commit; only the
    stream frame and the push payload carry it."""
    counted_at: int | None = None
    """When `unread` was counted (`agent_hub.push.store.counted`); None for a count the writing transaction read."""

    def to_json(self) -> dict[str, Any]:
        """The `notification_row` of the API, with the hub's `detail` and `target` (`agent_hub.notifications.view`)."""
        return {
            "notification_id": str(self.id),
            "kind": self.kind,
            "org_id": None if self.org_id is None else str(self.org_id),
            "wg_id": None if self.wg_id is None else str(self.wg_id),
            "task_id": None if self.task_id is None else str(self.task_id),
            "ref": view.reference(self.kind, self.ref),
            "detail": view.detail(self.kind, self.ref),
            "target": view.target(self.kind, self.org_id, self.wg_id, self.task_id, self.ref),
            "created_at": format_time(self.created_at),
            "read_at": None if self.read_at is None else format_time(self.read_at),
        }

    def frame(self) -> dict[str, Any]:
        """The data of the stream frame `notification`: the row, the recipient's unread count and when it was counted,
        unless the writing transaction counted."""
        counted = {} if self.counted_at is None else {"counted_at": self.counted_at}
        return {**self.to_json(), "unread": self.unread, **counted}


def row(values: tuple[Any, ...]) -> Notification:
    """A `Notification` from a row in the order of `COLUMNS`."""
    return Notification(*values)


def new_id(at: datetime) -> UUID:
    """A UUIDv7 with the time of `at`."""
    return UUID(uuid7(int(at.timestamp() * 1000)))


_INSERT = (
    "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
    " SELECT %(id)s, %(recipient)s, %(kind)s, %(org)s, %(wg)s, %(task)s, %(ref)s, %(at)s"
)
_ONCE = (
    " WHERE NOT EXISTS (SELECT 1 FROM hub.notification WHERE recipient_id = %(recipient)s AND kind = %(kind)s"
    " AND org_id = %(org)s AND task_id IS NOT DISTINCT FROM %(task)s AND ref IS NOT DISTINCT FROM %(ref)s"
    " AND created_at = %(at)s)"
)


def _write(
    connection: Connection,
    recipient: UUID,
    kind: str,
    at: datetime,
    *,
    org_id: UUID | None,
    wg_id: UUID | None = None,
    task_id: UUID | None = None,
    ref: str | None = None,
    once: bool = False,
) -> list[Notification]:
    """Write one row and return it; with `once` nothing (empty list) if a row with the same recipient, kind, org,
    task, ref and time exists."""
    values = {"id": new_id(at), "recipient": recipient, "kind": kind, "org": org_id, "wg": wg_id, "task": task_id}
    values.update({"ref": ref, "at": at})
    rows = connection.execute(_INSERT + (_ONCE if once else "") + f" RETURNING {COLUMNS}", values).fetchall()
    return [row(found) for found in rows]


_WRITE_UNASKED = (
    "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, ref, created_at)"
    " SELECT a.id, a.person, %(kind)s::text, %(org)s::uuid, %(wg)s::uuid, %(ref)s::text, %(at)s::timestamptz"
    " FROM unnest(%(ids)s::uuid[], %(people)s::uuid[]) AS a(id, person)"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.notification n WHERE n.recipient_id = a.person AND n.kind = %(kind)s::text"
    f" AND ({{asked}})) ORDER BY a.person RETURNING {COLUMNS}"
)
"""`_write_unasked`; `{asked}`: the condition over an earlier row `n` of the same kind that still asks its recipient."""


def _write_unasked(
    connection: Connection, people: Sequence[UUID], kind: str, at: datetime, *, asked: str, **values: Any
) -> list[Notification]:
    """One row to each of `people` whom no earlier row of the kind still asks (`asked`), in one statement whatever their
    number. `values`: `ref`, `org` and `wg` of the rows (None where not given) and what `asked` names."""
    if not people:
        return []
    params: dict[str, Any] = {"org": None, "wg": None, **values, "kind": kind, "at": at}
    params |= {"ids": [new_id(at) for _person in people], "people": list(people)}
    return [row(found) for found in connection.execute(_WRITE_UNASKED.format(asked=asked), params).fetchall()]


def write_account(connection: Connection, recipient: UUID, kind: str, at: datetime, *, ref: str) -> list[Notification]:
    """One account-level row (no org): `subscription.attention` (`agent_hub.subscriptions.need`)."""
    return _write(connection, recipient, kind, at, org_id=None, ref=ref)


DIRECT_MESSAGE = "message.direct"


def direct_message_rule(
    connection: Connection, recipient: UUID, org_id: UUID, *, sender: UUID, message_id: UUID, at: datetime
) -> list[Notification]:
    """`message.direct` to the recipient of a new direct message (module docstring)."""
    return _write(connection, recipient, DIRECT_MESSAGE, at, org_id=org_id, ref=f"{sender}:{message_id}")


def milestone_rule(
    connection: Connection, recipient: UUID, kind: str, at: datetime, *, org_id: UUID, wg_id: UUID | None, ref: str
) -> list[Notification]:
    """One row of a milestone's transition to `at_risk`, `overdue` or `reached` (ADR-1049 section 4): the caller
    (`agent_hub.milestones.service.record`) writes it once per recorded transition, `ref` `<milestone>:<seq>`, no
    task."""
    return _write(connection, recipient, kind, at, org_id=org_id, wg_id=wg_id, ref=ref)


DEPLOY_ATTENTION = "deploy.attention"


def write_deploy(
    connection: Connection, recipient: UUID, at: datetime, *, org_id: UUID, wg_id: UUID, ref: str
) -> list[Notification]:
    """One `deploy.attention` row (ADR-849 section 7): the caller (`agent_hub.deploy.attention`) writes it once per
    request and person, `ref` `deploy:<target>:<request ID>`, no task."""
    return _write(connection, recipient, DEPLOY_ATTENTION, at, org_id=org_id, wg_id=wg_id, ref=ref)


def _wg_reader(connection: Connection, wg_id: UUID, user_id: UUID) -> bool:
    found = connection.execute(
        "SELECT 1 FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id JOIN hub.org_member m ON m.org_id = w.org_id"
        " AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
        " WHERE a.wg_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL",
        (wg_id, user_id),
    ).fetchone()
    return found is not None


def branch_rule(
    connection: Connection, kind: str, people: Iterable[UUID], at: datetime, *, org_id: UUID, ref: str
) -> None:
    """One row of `branch.red` or `branch.green` to each of `people` (module docstring); the caller asks for each once
    per red phase."""
    for person in people:
        _write(connection, person, kind, at, org_id=org_id, ref=ref)


def branch_rows(connection: Connection, kind: str, ref: str) -> list[Notification]:
    """The rows of one notice of a red phase, for the later transaction that sends them with its commit (`tell_rows`)
    and notes the notice as sent."""
    found = connection.execute(
        f"SELECT {COLUMNS} FROM hub.notification WHERE kind = %s AND ref = %s ORDER BY recipient_id", (kind, ref)
    ).fetchall()
    return [row(item) for item in found]


MEASURING_STANDSTILL = "measuring.standstill"
MEASURING_STANDSTILL_OVER = "measuring.standstill_over"


def standstill_rule(connection: Connection, task_id: UUID, run_id: UUID, now: datetime) -> list[Notification]:
    """`measuring.standstill` to one person (module docstring); the caller asks for it once per standstill."""
    found = connection.execute(
        "SELECT org_id, wg_id, COALESCE(assignee_id, owner_id) FROM hub.task WHERE id = %s", (task_id,)
    ).fetchone()
    if found is None or not _wg_reader(connection, found[1], found[2]):
        return []
    org, wg, person = found
    return _write(connection, person, MEASURING_STANDSTILL, now, org_id=org, wg_id=wg, task_id=task_id, ref=str(run_id))


def standstill_over_rule(connection: Connection, run_id: UUID, now: datetime) -> list[Notification]:
    """`measuring.standstill_over` to whoever was told of the standstill the run has in its row (module docstring); the
    caller asks for it once, in the transaction that ends this standstill and before it empties the row."""
    found = connection.execute(
        "SELECT n.recipient_id, n.org_id, n.wg_id, n.task_id FROM hub.measuring_run r JOIN hub.notification n"
        " ON n.kind = %s AND n.ref = %s AND n.created_at = r.stands_at WHERE r.id = %s ORDER BY n.recipient_id",
        (MEASURING_STANDSTILL, str(run_id), run_id),
    ).fetchall()
    told: list[Notification] = []
    for person, org, wg, task in found:
        if _wg_reader(connection, wg, person):
            told += _write(
                connection, person, MEASURING_STANDSTILL_OVER, now, org_id=org, wg_id=wg, task_id=task, ref=str(run_id)
            )
    return told


def whiteboard_recipients(connection: Connection, event: BoardEvent) -> list[UUID]:
    """The users who read the level of the entry, without its author (the user of an agent author), sorted."""
    author = acting_user(connection, event.author_id)
    if event.level == ORG:
        rows = connection.execute(
            "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND removed_seq IS NULL"
            " AND principal_id <> %s ORDER BY principal_id",
            (event.org_id, author),
        ).fetchall()
    else:
        rows = connection.execute(
            "SELECT a.user_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
            " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
            " WHERE a.wg_id = %s AND a.revoked_seq IS NULL AND a.user_id <> %s ORDER BY a.user_id",
            (event.wg_id, author),
        ).fetchall()
    return [found[0] for found in rows]


def notify_whiteboard(connection: Connection, event: BoardEvent) -> int:
    """The notification rows, session pings and the audit row of a new entry sent with `notify:true`; the number
    of recipients (module docstring)."""
    recipients = whiteboard_recipients(connection, event)
    for recipient in recipients:
        _write(
            connection,
            recipient,
            WHITEBOARD,
            event.received_at,
            org_id=event.org_id,
            wg_id=event.wg_id,
            task_id=event.task_id,
            ref=str(event.ref),
        )
    pings.create_whiteboard_pings(connection, event)
    append_audit(
        connection,
        AuditRow(
            at=event.received_at,
            actor_kind="user",
            actor_id=acting_user(connection, event.author_id),
            action=NOTIFY_ACTION,
            result="ok",
            org_id=event.org_id,
            wg_id=event.wg_id,
            task_id=event.task_id,
            target_kind="whiteboard_entry",
            target_id=str(event.ref),
            detail={"level": event.level, "recipients": len(recipients)},
            event_id=event.id,
        ),
    )
    return len(recipients)


def whiteboard_rows(connection: Connection, entry_id: UUID) -> list[Notification]:
    """The notification rows of an entry (sent after the commit)."""
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.notification WHERE kind = %s AND ref = %s ORDER BY recipient_id",
        (WHITEBOARD, str(entry_id)),
    ).fetchall()
    return [row(found) for found in rows]


_UNTOLD = (
    " AND {end} >= COALESCE({person}, '-infinity'::timestamptz)"
    " AND NOT EXISTS (SELECT 1 FROM hub.notification o WHERE o.recipient_id = ANY(ARRAY("
    "SELECT m.user_id FROM hub.task k JOIN hub.wg_access m ON m.wg_id = k.wg_id WHERE k.id = %(task)s))"
    f" AND o.created_at >= {{end}} AND o.kind = '{TASK_IDLE}' AND o.task_id = %(task)s)"
)
"""The condition that the end of a turn (`{end}`) is still to be told: no person wrote to the task after it
(`{person}`), and no `task.idle` named it since, to this owner or to an earlier one. The people with
access to the workgroup, also a former one, lead each look to the index `notification_recipient`."""
_IDLE_AT = (
    "SELECT i.received_at FROM hub.session_transition i"
    " JOIN hub.session_transition w ON w.session_id = i.session_id AND w.seq = i.seq - 1"
    " WHERE i.session_id = (SELECT id FROM hub.session WHERE task_id = %(task)s AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1)"
    " AND i.seq = (SELECT max(seq) FROM hub.session_transition WHERE session_id = i.session_id AND state = 'idle')"
    " AND w.state = 'working' AND i.at - w.at >= %(after)s" + _UNTOLD.replace("{end}", "i.received_at")
)
"""`_idle_end`: the end of the newest turn, where it worked for `IDLE_AFTER` and its end is still to be told."""
_UNTOLD_AT = (
    "SELECT n.received_at FROM hub.session_transition n"
    " JOIN hub.session_transition b ON b.session_id = n.session_id AND b.seq = n.seq - 1"
    " CROSS JOIN LATERAL (SELECT i.received_at FROM hub.session_transition i"
    " JOIN hub.session_transition w ON w.session_id = i.session_id AND w.seq = i.seq - 1"
    " WHERE i.session_id = n.session_id AND i.seq < n.seq AND i.state = 'idle' AND w.state = 'working'"
    " AND i.at - w.at >= %(after)s ORDER BY i.seq DESC LIMIT 1) e"
    " WHERE n.session_id = (SELECT id FROM hub.session WHERE task_id = %(task)s AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1)"
    " AND n.seq = (SELECT max(seq) FROM hub.session_transition WHERE session_id = n.session_id AND state = 'idle')"
    " AND b.state = 'working'" + _UNTOLD.replace("{end}", "e.received_at")
)
"""`_idle_end`: the end of the newest turn, where the end of the newest earlier turn of at least `IDLE_AFTER` is still
to be told."""
ASKED_REASONS = frozenset(reason for _category, reason in QUESTION_TYPES.values())
"""The reasons of an open question or approval: a failed task whose record shows one still gets `task.failed`."""
_FAILED_AT = (
    "SELECT at FROM hub.task_transition WHERE task_id = %(task)s AND state = 'failed' ORDER BY seq DESC LIMIT 1"
)


def _lock(connection: Connection, task_id: UUID, wait_ms: int) -> None:
    """The locks under which a rule decides and writes (module docstring): the global audit lock, then the row of the
    task, in the one lock order (`agent_hub.sessions.taskstate.lock_task`). Each wait ends after `wait_ms`
    (`agent_hub.jobs.turns.REFUSED`): the caller rolls back and repeats the rule."""
    from agent_hub.sessions.taskstate import lock_task  # noqa: PLC0415 - its areas notify through this module

    bound(connection, wait_ms)
    lock_task(connection, task_id)


def task_rule(
    connection: Connection, task_id: UUID, state: str, clock: Clock, wait_ms: int = WAITS_MS[0]
) -> list[Notification]:
    """`task.idle` / `task.failed` for a task that entered `state` and is still in it (module docstring)."""
    # a look without locks first: most signals have nothing to tell and hold up nobody
    if state not in ("idle", "failed") or _end_to_tell(connection, task_id, state, clock()) is None:
        return []
    _lock(connection, task_id, wait_ms)
    # every writer of a session derives the state of its task under this lock, so the task rests until the commit; each
    # statement reads what was committed before it, so a notice written while this one waited is seen
    found = _end_to_tell(connection, task_id, state, clock())
    if found is None:
        return []
    org, wg, owner, at = found
    kind = TASK_IDLE if state == "idle" else TASK_FAILED
    return _write(connection, owner, kind, at, org_id=org, wg_id=wg, task_id=task_id, once=True)


def _end_to_tell(
    connection: Connection, task_id: UUID, state: str, now: datetime
) -> tuple[UUID, UUID, UUID, datetime] | None:
    """The organization, the workgroup and the owner of a task whose end is to be told, with the time of that end. None
    once the task left `state`: what it does next tells its own end. A close takes nothing back: the agent's own report
    closes the task in the transaction that ends its turn, and the owner hears of that end. A task that stands still
    (`stands_still`) rests like an idle one: when its wait `model_retry` ends without a turn, a refresh of its record
    alone, before the job of the times settles both, says so before its row does. While that wait lasts the record holds
    the notice back, and where an open step hides the wait from the record, its time does (`_continues`)."""
    task = connection.execute(
        "SELECT org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (task_id,)
    ).fetchone()
    if task is None or not _wg_reader(connection, task[1], task[2]):
        return None
    if task[3] not in (state, CLOSED) and not (state == "idle" and stands_still(task[3], task[4])):
        return None
    # a failure with an open question is no decision the record notifies: the question was notified when it opened,
    # and so was an open step, whose record says of the agent that worked on it only what it waits for (`need`). A wait
    # that ends by itself (`attention.derive.QUIET_WAITS`) holds `task.idle` back: the task is not done. An end the hub
    # cannot prove (`UNPROVEN`) starts no notice of its own, so it holds back none of a turn nobody was told of; the
    # wake for an unread result may still come. An instruction no turn took yet (`PROMPT_WAITS`) goes on by itself as
    # well: only its record is asked, since the end of that record alone says that the task rests (`attention.rested`)
    unproven = set(UNPROVEN) - {RESULT_UNREAD[1]}
    passed = {ASSIGNED[1], *(unproven if state == "idle" else ASKED_REASONS)}
    waits = PROMPT_WAITS if state == "idle" else None
    if _needs_attention(connection, task_id, OCCASIONS if state == "idle" else (NEEDS_DECISION,), passed, waits):
        return None
    if state == "idle":
        at = _idle_end(connection, task_id)
    else:
        at = connection.execute(_FAILED_AT, {"task": task_id}).fetchone()
    # last, for only an end that would be told needs this read
    if at is None or (state == "idle" and stands_still(task[3], task[4]) and _continues(connection, task_id, now)):
        return None
    return task[0], task[1], task[2], at[0]


def _continues(connection: Connection, task_id: UUID, now: datetime) -> bool:
    """Whether the platform is still to continue a refused turn of a task that stands still: the time its record is
    derived from (`attention.derive.Inputs.retry_until`), which the record of an open step does not name."""
    from agent_hub.attention.store import read_inputs_all  # noqa: PLC0415 - its areas notify through this module

    return read_inputs_all(connection, [task_id], now)[task_id].inputs.retry_until is not None


def _idle_end(connection: Connection, task_id: UUID) -> tuple[Any, ...] | None:
    """When the newest turn ended, if it was a long one nobody was told of (`_IDLE_AT`) or a short one after such a
    long one (`_UNTOLD_AT`)."""
    from agent_hub.attention.store import person_input  # noqa: PLC0415 - its areas notify through this module

    person = person_input("%(task)s")
    for query in (_IDLE_AT, _UNTOLD_AT):
        found = connection.execute(query.format(person=person), {"task": task_id, "after": IDLE_AFTER}).fetchone()
        if found is not None:
            return cast(tuple[Any, ...], found)
    return None


def _needs_attention(
    connection: Connection,
    task_id: UUID,
    categories: Iterable[str],
    passed: Iterable[str] = (),
    waits: tuple[str, str] | None = None,
) -> bool:
    """Whether the task's record is in one of `categories` with a reason not in `passed` or with a `need`, or is the
    wait `waits` (category and reason)."""
    category, reason = waits or (None, None)  # no record equals NULL
    found = connection.execute(
        "SELECT 1 FROM hub.task_attention WHERE task_id = %s AND (category = ANY(%s)"
        " AND (NOT reason = ANY(%s::text[]) OR need IS NOT NULL) OR category = %s::text AND reason = %s::text)",
        (task_id, sorted(categories), sorted(passed), category, reason),
    ).fetchone()
    return found is not None


@dataclass(frozen=True)
class Occasion:
    """The ids of the signal `task.attention` (`agent_hub.attention.store`)."""

    task_id: UUID
    category: str
    reason: str
    seq: int
    task_state: str


_ACCESS_MISSING = (
    "SELECT t.org_id, t.wg_id, t.owner_id, COALESCE(a.seq, 1), u.missing_since FROM hub.task t"
    " LEFT JOIN hub.task_attention a ON a.task_id = t.id"
    f" CROSS JOIN LATERAL {unserved_subagents_sql('t.id')} u WHERE t.id = %s AND u.missing_since IS NOT NULL"
)
_ACCESS_TOLD = (
    "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND task_id = %s AND ref LIKE %s"
    " AND created_at >= %s LIMIT 1"
)


def access_rule(connection: Connection, task_id: UUID, now: datetime) -> list[Notification]:
    """`task.attention` to the owner of a task of which a subagent waits for a model access that does not exist, once
    per wait (module docstring): from its record, and from the order itself while its main session works on
    (`agent_hub.models.access.decide`)."""
    found = connection.execute(_ACCESS_MISSING, (task_id,)).fetchone()
    if found is None or not _wg_reader(connection, found[1], found[2]):
        return []
    org_id, wg_id, owner_id, seq, since = found
    occasion = ":".join(ACCESS_MISSING)
    told = connection.execute(_ACCESS_TOLD, (owner_id, TASK_ATTENTION, task_id, f"{occasion}:%", since)).fetchone()
    if told is not None:
        return []
    ref = f"{occasion}:{seq}"
    return _write(connection, owner_id, TASK_ATTENTION, now, org_id=org_id, wg_id=wg_id, task_id=task_id, ref=ref)


def _asked(connection: Connection, occasion: Occasion) -> tuple[UUID, UUID, UUID, bool] | None:
    """The organization and the workgroup of a task whose record still is in the occasion, and who must act - the owner,
    or the person the record names (`NAMED_PERSON`) - while that person reads the workgroup; last whether the occasion
    is the `need` of the agent on an open step."""
    found = connection.execute(
        "SELECT a.org_id, a.wg_id, CASE WHEN %(named)s THEN a.ref_id ELSE a.owner_id END,"
        " a.reason <> %(reason)s FROM hub.task_attention a WHERE a.task_id = %(task)s AND a.category = %(category)s"
        " AND (a.reason = %(reason)s OR a.need = %(reason)s) AND a.seq = %(seq)s",
        {"named": occasion.reason in NAMED_PERSON, "reason": occasion.reason, "task": occasion.task_id}
        | {"category": occasion.category, "seq": occasion.seq},
    ).fetchone()
    if found is None or not _wg_reader(connection, found[1], found[2]):
        return None
    return found[0], found[1], found[2], found[3]


def attention_rule(
    connection: Connection, occasion: Occasion, clock: Clock, wait_ms: int = WAITS_MS[0]
) -> list[Notification]:
    """`task.attention` for a task whose record entered an occasion (module docstring)."""
    covered = occasion.category == BLOCKED and occasion.task_state == "failed"
    if covered or _asked(connection, occasion) is None:
        return []
    if occasion.reason == ACCESS_MISSING[1]:
        _lock(connection, occasion.task_id, wait_ms)  # as the decision that tells the same wait
        return access_rule(connection, occasion.task_id, clock())
    login = False
    if occasion.reason == MODEL_REFUSED[1]:
        from agent_hub.models import refused_login  # noqa: PLC0415 - it writes its notification through this module

        bound(connection, wait_ms)  # `tell` waits for the lock of the login's notices
        stop = refused_login.stop_of(connection, occasion.task_id)
        login = stop is not None
        told = None if stop is None else refused_login.tell(connection, stop, clock(), waited=False)
        if told is not None:
            return told
    # after the login, whose notice has a lock of its own; what was read before the wait is read again
    _lock(connection, occasion.task_id, wait_ms)
    found = _asked(connection, occasion)
    if found is None:
        return []
    # `needed`: the agent on an open step waits. The notice of a step and that of its waiting agent say different
    # things, so an unread one holds back only its own kind
    org_id, wg_id, owner_id, needed = found
    step = occasion.reason == ASSIGNED[1]
    wide = login or occasion.reason in WG_WIDE
    ref = f"{occasion.category}:{occasion.reason}:{'wg' if wide else occasion.seq}"
    duplicate = connection.execute(
        "SELECT 1 FROM hub.notification WHERE recipient_id = %(owner)s AND kind = %(kind)s AND (org_id = %(org)s"
        " AND ref = %(ref)s"
        " AND (CASE WHEN %(wide)s THEN wg_id = %(wg)s AND read_at IS NULL ELSE task_id = %(task)s END)"
        " OR NOT %(wide)s AND task_id = %(task)s AND read_at IS NULL"
        " AND (NOT %(apart)s OR (ref LIKE %(steps)s) = %(step)s))",
        {"owner": owner_id, "kind": TASK_ATTENTION, "org": org_id, "ref": ref, "wide": wide, "wg": wg_id}
        | {"task": occasion.task_id, "apart": needed or step, "step": step}
        | {"steps": f"{NEEDS_DECISION}:{ASSIGNED[1]}:%"},
    ).fetchone()
    if duplicate is not None:
        return []
    return _write(
        connection, owner_id, TASK_ATTENTION, clock(), org_id=org_id, wg_id=wg_id, task_id=occasion.task_id, ref=ref
    )


OPERATOR_REQUEST, DEVICE_NEEDED = "operator.request", "device.needed"
CREDIT_EMPTY, DEVICE_MISSING = "credit_empty", "device_missing"
CREDIT_EXHAUSTED, PLATFORM_ACCESS_REQUIRED, NO_DEVICE = "credit_exhausted", "platform_access_required", "no_device"
_ANSWERED = {
    CREDIT_EXHAUSTED: "SELECT max(at) FROM hub.audit WHERE action = 'credit.changed' AND org_id = %(org)s",
    PLATFORM_ACCESS_REQUIRED: (
        "SELECT max(received_at) FROM hub.platform_entry WHERE type = 'platform_policy'"
        " AND entry_text::jsonb -> 'body' ->> 'name' = 'open_platform_access'"
        " OR type = 'org_platform_access' AND subject_id = %(org)s"
    ),
}


_LEFT = (
    "SELECT 1 FROM hub.task_attention WHERE task_id = %(task)s AND reason <> %(reason)s"
    " AND need IS DISTINCT FROM %(reason)s"
)
"""The record of the task no longer names the reason of the occasion: nobody has to be asked for it any more."""


_NEEDED = "n.ref = %(ref)s AND n.wg_id = %(wg)s AND n.read_at IS NULL"
"""A `device.needed` still asks an admin: unread and of the same workgroup, which its `ref` names as well, for the index
`notification_kind_ref`."""
_REQUESTED = (
    "n.ref = %(ref)s AND (%(since)s::timestamptz IS NULL OR n.created_at > %(since)s)"
    " OR n.read_at IS NULL AND n.ref LIKE %(like)s"
)
"""An `operator.request` still asks an operator: newer than the last answer, or unread and of the same reason."""


def request_rule(
    connection: Connection, occasion: Occasion, clock: Clock, wait_ms: int = WAITS_MS[0]
) -> list[Notification]:
    """`operator.request` / `device.needed` for a task whose record entered an occasion (module docstring)."""
    if occasion.reason not in (CREDIT_EMPTY, DEVICE_MISSING):
        return []
    # the requests count per workgroup, organization or reason, not per task: the global audit lock covers them all
    _lock(connection, occasion.task_id, wait_ms)
    now = clock()  # after the wait: the last answer may have been stored during it, and this request is newer
    task = connection.execute(
        "SELECT org_id, wg_id, owner_id, state_reason FROM hub.task WHERE id = %s", (occasion.task_id,)
    ).fetchone()
    left = connection.execute(_LEFT, {"task": occasion.task_id, "reason": occasion.reason}).fetchone()
    if task is None or left is not None:
        return []
    org_id, wg_id, owner_id, waiting = task
    if occasion.reason == CREDIT_EMPTY:
        return _operator_request(connection, org_id, CREDIT_EXHAUSTED, now)
    if waiting == PLATFORM_ACCESS_REQUIRED:
        return _operator_request(connection, org_id, PLATFORM_ACCESS_REQUIRED, now)
    if waiting != NO_DEVICE:
        return []
    admins = connection.execute(
        "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'"
        " AND removed_seq IS NULL AND principal_id <> %s ORDER BY principal_id",
        (org_id, owner_id),
    ).fetchall()
    people = [found[0] for found in admins]
    return _write_unasked(connection, people, DEVICE_NEEDED, now, asked=_NEEDED, org=org_id, wg=wg_id, ref=str(wg_id))


def _operator_request(connection: Connection, org_id: UUID, reason: str, now: datetime) -> list[Notification]:
    operators = connection.execute(
        "SELECT user_id FROM hub.platform_role WHERE role = 'operator' AND revoked_seq IS NULL ORDER BY user_id"
    ).fetchall()
    if not operators:
        LOG.warning("operator_request_unanswered reason=%s org_id=%s", reason, org_id)
        return []
    answered = connection.execute(_ANSWERED[reason], {"org": org_id}).fetchone()
    since = None if answered is None else answered[0]
    people = [found[0] for found in operators]
    about: dict[str, Any] = {"ref": f"{reason}:{org_id}", "since": since, "like": f"{reason}:%"}
    return _write_unasked(connection, people, OPERATOR_REQUEST, now, asked=_REQUESTED, **about)


def invite_rule(
    connection: Connection, org_id: UUID, invite_id: str, subject_id: UUID, now: datetime
) -> list[Notification]:
    """`invite.accepted` to the inviting admin (module docstring)."""
    found = connection.execute(
        "SELECT i.created_by FROM hub.invite i JOIN hub.org_member m ON m.org_id = i.org_id"
        " AND m.principal_id = i.created_by AND m.role = 'admin' AND m.removed_seq IS NULL"
        " WHERE i.id = %s AND i.org_id = %s AND i.created_by <> %s",
        (invite_id, org_id, subject_id),
    ).fetchone()
    if found is None:
        return []
    duplicate = connection.execute(
        "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND org_id = %s AND ref = %s",
        (found[0], INVITE_ACCEPTED, org_id, str(subject_id)),
    ).fetchone()
    if duplicate is not None:
        return []
    return _write(connection, found[0], INVITE_ACCEPTED, now, org_id=org_id, ref=str(subject_id))


def switch_rule(connection: Connection, task_id: UUID, detail: dict[str, Any], now: datetime) -> list[Notification]:
    """`model.switched` to the task owner (module docstring)."""
    task = connection.execute("SELECT org_id, wg_id, owner_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if task is None or not _wg_reader(connection, task[1], task[2]):
        return []
    ref = f"{detail['from_access']}:{detail['to_access']}:{detail['until'] or ''}"
    return _write(connection, task[2], MODEL_SWITCHED, now, org_id=task[0], wg_id=task[1], task_id=task_id, ref=ref)


def waiting_rule(connection: Connection, event_ids: Iterable[str], now: datetime) -> list[Notification]:
    """`prompt.waiting_for_device` to the author of each prompt of `event_ids` - the user of an agent author (ADR-082:
    an agent's prompt is its user's) - (module docstring)."""
    found = connection.execute(
        f"SELECT e.id, {PERSON_OF_AUTHOR}, t.org_id, t.wg_id, t.id FROM hub.event e JOIN hub.task t ON t.id = e.task_id"
        " AND t.wg_id = e.scope_id WHERE e.id = ANY(%s::uuid[]) AND e.kind = 'prompt'"
        " AND NOT EXISTS (SELECT 1 FROM hub.notification n"
        f" WHERE n.kind = %s AND n.ref = e.id::text AND n.recipient_id = {PERSON_OF_AUTHOR})"
        " ORDER BY e.scope_seq, e.id",
        (sorted(set(event_ids)), WAITING_FOR_DEVICE),
    ).fetchall()
    written: list[Notification] = []
    for event, author, org, wg, task in found:
        if _wg_reader(connection, wg, author):
            written += _write(
                connection, author, WAITING_FOR_DEVICE, now, org_id=org, wg_id=wg, task_id=task, ref=str(event)
            )
    return written


HOST_WAITING = "host.waiting"


def host_waiting_rule(
    connection: Connection, owner: UUID, *, org: UUID, wg: UUID, task: UUID, operation: UUID, now: datetime
) -> list[Notification]:
    """`host.waiting` to the task owner (module docstring), once per operation and only while the owner reads the
    workgroup, and not again for the same task while an earlier one is unread (a session that waits again and again
    pushes once, Review 2 of #1044); `ref` the operation, nothing of its parameters."""
    if not _wg_reader(connection, wg, owner):
        return []
    unread = connection.execute(
        "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND task_id = %s AND read_at IS NULL",
        (owner, HOST_WAITING, task),
    ).fetchone()
    if unread is not None:
        return []
    return _write(connection, owner, HOST_WAITING, now, org_id=org, wg_id=wg, task_id=task, ref=str(operation))


WRITTEN = "notification.written"
"""The signal of a row a transaction wrote whose caller has no list of rows to publish (`notification_id`): the
notification worker publishes it after the commit (`agent_hub.notifications.signals.on_written`)."""


def written_row(connection: Connection, notification_id: UUID) -> list[Notification]:
    """The row `notification_id` as written (none when it is not there)."""
    found = connection.execute(f"SELECT {COLUMNS} FROM hub.notification WHERE id = %s", (notification_id,)).fetchone()
    return [] if found is None else [row(found)]


MODEL_ACCESS_NONE = "model.access_none"
NOTICE_LOCK = 742180112
"""The class of the advisory lock per organization around writing its notice of an outage (`no_access_rule`)."""
_ADMINS = (
    "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'"
    " AND removed_seq IS NULL ORDER BY principal_id"
)
_SERVED = (
    "SELECT d.decided_at FROM hub.access_decision d WHERE d.org_id = %s AND d.source IN ('shared', 'file')"
    " AND d.wait IS NULL ORDER BY d.decided_at DESC LIMIT 1"
)
"""The newest order of a session of the organization on one of its subscriptions, of any agent program, without a wait:
one row read backwards from the end of the partial index `access_decision_served`, at any size of the log (rule
E-87)."""
_TOLD = (
    "SELECT 1 FROM hub.notification n WHERE n.recipient_id = %(admin)s AND n.kind = %(kind)s AND n.org_id = %(org)s"
    " AND n.created_at >= %(since)s"
)
"""An earlier notice of the same outage: no session of the organization got an order on one of its subscriptions
without a wait (`_SERVED`; `hub.access_decision`, `agent_hub.models.access.record`) since it was written. The
candidates of a decision (`agent_hub.models.access._shared`, `_program_reads`) read the same whole-subscription rule
(`agent_hub.models.quotas.subscription_state`) and the same limits the hub keeps as the state of the organization
(`agent_hub.models.access.org_outage`), and a used-up or blocked candidate gives no such order. So while
that state is an outage no new one is recorded, and the next one marks a moment the organization's subscriptions
served again.
A time of the next try or a passed release alone ends no outage. Orders of the hosted orchestrator are logged under
its own organization and end none of the organization whose subscriptions it uses."""


def no_access_rule(connection: Connection, org_id: UUID, until: datetime | None, now: datetime) -> list[Notification]:
    """`model.access_none` to every admin of the organization (module docstring): once per outage, read or not;
    `ref` the true release `until`, none while nobody knows it."""
    if not _untold_admins(connection, org_id):
        return []  # every admin was told of this outage: a look without locks, nothing is held up
    # one writer of the organization's notice at a time (a decision and the periodic job's check run side by side):
    # the second sees the first's row once it commits and looks again under the locks. The lock of the audit chain
    # comes first, as in every placing transaction (a decision that reached `pool` holds it already; a waiting
    # decision that did not - the second program's own step - and the job take it here), so every transaction takes
    # them in one order: audit, then the organization's notice; nothing takes a lock after it (`_write` only inserts)
    wait_audit_lock(connection)
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (NOTICE_LOCK, str(org_id)))
    ref = None if until is None else format_time(until)
    written: list[Notification] = []
    for admin in _untold_admins(connection, org_id):
        written += _write(connection, admin, MODEL_ACCESS_NONE, now, org_id=org_id, ref=ref)
    return written


def _untold_admins(connection: Connection, org_id: UUID) -> list[UUID]:
    """The admins of the organization not told of its current outage yet (`_SERVED`, `_TOLD`)."""
    served = connection.execute(_SERVED, (org_id,)).fetchone()
    # read once for all admins; never served: every earlier notice belongs to this outage
    since = datetime.min.replace(tzinfo=UTC) if served is None else served[0]
    found = []
    for (admin,) in connection.execute(_ADMINS, (org_id,)).fetchall():
        told = {"admin": admin, "kind": MODEL_ACCESS_NONE, "org": org_id, "since": since}
        if connection.execute(_TOLD, told).fetchone() is None:
            found.append(admin)
    return found


TASK_REPLY = "task.reply"
COMPLETED_REF = "completed"


def _parties(connection: Connection, task_id: UUID) -> tuple[UUID, UUID, UUID, UUID] | None:
    """`(org, workgroup, owner, assignee)` of a task assigned to another person than its owner (ADR-351), else None."""
    found = connection.execute(
        "SELECT org_id, wg_id, owner_id, assignee_id FROM hub.task"
        " WHERE id = %s AND assignee_id IS NOT NULL AND assignee_id <> owner_id",
        (task_id,),
    ).fetchone()
    return None if found is None else (found[0], found[1], found[2], found[3])


def _reply(connection: Connection, task_id: UUID, actor: UUID | None, at: datetime, ref: str) -> list[Notification]:
    """`task.reply` to the owner and the assignee of the task except `actor` (each while it reads the workgroup)."""
    parties = _parties(connection, task_id)
    if parties is None:
        return []
    org_id, wg_id, owner, assignee = parties
    acting = None if actor is None else acting_user(connection, actor)
    written: list[Notification] = []
    for recipient in (owner, assignee):
        if recipient != acting and _wg_reader(connection, wg_id, recipient):
            written += _write(
                connection, recipient, TASK_REPLY, at, org_id=org_id, wg_id=wg_id, task_id=task_id, ref=ref, once=True
            )
    return written


def ping_asker(connection: Connection, task_id: UUID, ref: str, at: datetime) -> bool:
    """The durable ping of the session that captured the task with `person.request` (ADR-351), while it is active:
    one `session_ping` row (kind `whiteboard.entry`, level `task`, `ref` = the entry or, on the close, the task), once
    per session and reference; whether one was written. The close is the end of the step the session waits for, so its
    row has `step_ended_at` and counts as a wake on the device's page (`pings.KIND_SQL`)."""
    asking = requests.asking_session(connection, task_id)
    if asking is None:
        return False
    session = asking[0]
    known = connection.execute(
        "SELECT 1 FROM hub.session_ping WHERE session_id = %s AND ref = %s", (session, ref)
    ).fetchone()
    if known is not None:
        return False
    connection.execute(
        "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, step_ended_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (new_id(at), session, WHITEBOARD, TASK_LEVEL, ref, at, at if ref == str(task_id) else None),
    )
    return True


def notify_reply(connection: Connection, event: BoardEvent, *, broadcast: bool) -> list[Notification]:
    """`task.reply` for a new task-level whiteboard entry of a task assigned to another person (ADR-351): the owner
    and the assignee except the author hear of it, `ref` = the entry. Nothing for an entry sent with `notify:true`,
    whose `whiteboard.entry` already reaches every reader of the workgroup. The session that captured the task is
    pinged in both cases (`ping_asker`)."""
    if event.task_id is None:
        return []
    ping_asker(connection, event.task_id, str(event.ref), event.received_at)
    if broadcast:
        return []
    return _reply(connection, event.task_id, event.author_id, event.received_at, str(event.ref))


def reply_rows(connection: Connection, entry_id: UUID) -> list[Notification]:
    """The `task.reply` rows of an entry (sent after the commit)."""
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.notification WHERE kind = %s AND ref = %s ORDER BY recipient_id",
        (TASK_REPLY, str(entry_id)),
    ).fetchall()
    return [row(found) for found in rows]


def closed_rule(connection: Connection, task_id: UUID) -> list[Notification]:
    """`task.reply` with `ref` `completed` when a task assigned to another person was closed (completed): to the owner
    and the assignee except who closed it (ADR-351); `created_at` = the close."""
    found = connection.execute(
        "SELECT at, by_id FROM hub.task_transition WHERE task_id = %s AND state = 'closed' ORDER BY seq DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if found is None:
        return []
    ping_asker(connection, task_id, str(task_id), found[0])
    return _reply(connection, task_id, found[1], found[0], COMPLETED_REF)


def publish_rows(rows: Iterable[Notification], pool: Any) -> bool:
    """The stream frame `notification` of every row to its recipient's browsers, after the commit of the rows.

    The recipients' unread counts are read here, after the commit, in one statement (`agent_hub.push.store.counted_of`),
    so the newest frame never carries a count from before a marking or another row that committed in the meantime; the
    frame (`Notification.frame`, the number the bell shows as it is) and the push payload carry that same number. An
    account notification (no org, KOR-24) reaches only the streams opened with `account=1` (`agent_hub.stream.sse`). The
    rows of the pushed kinds also go to the recipient's installed apps as push notifications (`agent_hub.push.sender`).
    A row the hub marked read by itself (`agent_hub.models.refused_login.close`) goes the same way with its `read_at`:
    an open page ends the notice it shows and takes the count, and no push follows. It reads the database: call it off
    the event loop (`publish_rows_async`). The rows are committed already, so a count that cannot be read is logged and
    the frames and pushes are left out (a frame needs the count; the rows stay in the list and the bell's next
    `GET /v1/me`): it never turns the committed request into an error. Whether the frames went out, for a caller that
    sends them again."""
    listed = list(rows)
    if not listed:
        return True
    try:
        with pool.connection() as connection:
            counted = with_counts(connection, listed)
    except Exception:  # after the commit: a failing announcement never turns the request into an error
        LOG.error("notification frames not sent: the unread count could not be read", exc_info=True)
        return False
    _publish(counted)
    return True


def with_counts(connection: Connection, rows: list[Notification]) -> list[Notification]:
    """The rows with the unread count of their recipient and when it was counted, read once for all of them. Right only
    for rows committed before the transaction began, and before it changes any row (`agent_hub.push.store.counted`)."""
    counts = store.counted_of(connection, (n.recipient_id for n in rows))
    counted = []
    for notification in rows:
        unread, at = counts[notification.recipient_id]
        counted.append(replace(notification, unread=unread, counted_at=at))
    return counted


def _publish(counted: list[Notification]) -> None:
    for notification in counted:
        publish(Audience("user", notification.recipient_id), FRAME, notification.frame())
    sender.deliver([notification for notification in counted if notification.read_at is None])


def tell_rows(connection: Connection, rows: Iterable[Notification]) -> None:
    """The frames of `publish_rows`, sent by the transaction that wrote the rows, or that writes them as sent
    (`agent_hub.pulls.redbranch.notices`), with `agent_hub.stream.bus.tell`: with its commit they reach the browsers at
    every hub process, also when this one stops right after it, and never without what it wrote. For a kind without a
    push variant: nothing goes to the push service here.

    Rows an earlier transaction committed come with their counts (`with_counts`), and every hub process delivers their
    frames as they are. For rows of this transaction the count is read here, without what commits beside it, so each hub
    process that delivers the frame counts again after the commit
    (`agent_hub.stream.service.StreamService._recounted`); a count that cannot be read here fails the transaction, which
    its caller does again."""
    listed = list(rows)
    uncounted = {notification.recipient_id for notification in listed if notification.counted_at is None}
    counts = store.counted_of(connection, uncounted) if uncounted else {}
    frames = []
    for notification in listed:
        unread = notification.unread if notification.counted_at is not None else counts[notification.recipient_id][0]
        data = replace(notification, unread=unread).frame()
        frames.append(Published(Audience("user", notification.recipient_id), FRAME, data))
    tell_all(connection, frames)


async def publish_rows_async(context: Any, rows: Iterable[Notification]) -> None:
    """`publish_rows` from a request handler: on a worker thread, so the event loop never waits for the count."""
    listed = list(rows)
    if listed:
        await asyncio.to_thread(publish_rows, listed, context.pool)
