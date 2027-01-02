"""Outbox item `audit` (03-api.md section 6.1, 02-data-model.md section 2.9): a runner-side audit row.

Only the actions of `contracts/enums/outbox-audit-actions.json` are accepted, each with the detail schema of its
action (`agent_hub.outbox.bodies`). A row that names a session is the agent's (ADR-095 section 4): actor = the session
as `main_agent`/`subagent` (`agent_hub.audit.agents`), `on_behalf_of` = the session's `triggered_by` while it is an
active member of the org (else null), `device_id` = the device; a row without a session is attributed to the device
(`actor_kind` `device`). Its scope comes from the hub's own rows, never from the runner: with `session_id` the
session must run on the device (`device:session`; a `task_id` given as well must be the session's task, else
`400 request_invalid`), with only `task_id` the task's workgroup must be one the device is assigned to
(`device:wg`); org, workgroup and task are copied from those rows.
`ping.delivered` needs `session_id` (05-runner.md section 9). A hub ping (`whiteboard.entry`) additionally marks the
durable `session_ping` row of the session delivered (an unknown ping or one of another session or kind is
`404 not_found`; a ping delivered before keeps its first time). So does the ping of an ended step (`subagent.finished`,
`operation.finished`) the hub wrote (`agent_hub.notifications.steps`, ADR-4685), whose delivery the hub then follows no
further; the attention record of a task whose main session rests is refreshed, since it no longer waits for it. One
the runner made alone has no `session_ping` row: its delivery is audited without marking anything, unless the ID
is a hub ping of that session of another kind (`404 not_found`; other sessions' pings are not looked at, so a device
learns nothing about them). The device is trusted for its own sessions here as for every runner-side audit row.

`session.prompt_refused` of a session takes a waiting prompt without a turn (`agent_hub.sessions.prompts`), so no
transition tells it: the state and the attention record of the session's task follow in the same push
(`ItemContext.settles`, ADR-4783).

A read row (`read.*`, a session's read of the platform such as `read.session.get_operation`) goes through the read
windows of ADR-063 section 3 like a read over HTTP (`agent_hub.http.readlog`): the first read of a key in its window
(everything the row says except its time) is appended in the push's transaction, so it is committed with the push's
receipt; an identical read while that window is open writes no row and is counted after the commit, in the window's
`audit.repeat` row. A session that polls an operation or a subagent therefore leaves one row and a count per 300 s, not
one row per poll. What the items read of their sessions and of open pings is read once per part, by the first of them
behind the audit lock (`_reporter`, `_open_read`): three statements per item were most of what a part with many of them
did while it held that lock, which the whole hub waits for (ADR-1191). Before the lock each item reads for itself, and
one that waited for it reads its actor again: a person removed meanwhile is not named. A push that is rolled back leaves
neither a row nor a count. A read of the result of an ended step in a turn of after its ping also proves that ping,
counted or not (`_read_tells`, ADR-4685 section 4): a runner that acknowledges nothing reports it all the same.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast
from uuid import UUID

from agent_hub.attention import store as attention
from agent_hub.audit.agents import ACTING, SessionActor, agent_kind
from agent_hub.audit.chain import AuditRow, append_audit, append_held, hold, wait_audit_lock
from agent_hub.device import decisions
from agent_hub.errors import HubError
from agent_hub.http.readlog import read_key
from agent_hub.notifications import steps
from agent_hub.outbox.base import ItemContext, Reporter, on_device
from agent_hub.outbox.bodies import AuditBody

PING_DELIVERED = "ping.delivered"
PROMPT_REFUSED = "session.prompt_refused"
"""The guest refused a prompt, or it could not be delivered: it waits no longer."""
RUNNER_ALERT = "runner.alert"
"""A device's alert: the one about a former operator root leaves one row for the job that carries it over (ADR-820,
`agent_hub.device.decisions.ask_carry`)."""
READ_PREFIX = "read."
"""The reads of a session (`read.session.<tool>`): counted in the read windows of `agent_hub.http.readlog`."""
RUNNER_PING_KINDS = frozenset({"subagent.finished", "operation.finished"})


def _reporters(item: ItemContext, sessions: Iterable[UUID]) -> dict[UUID, Reporter]:
    """The sessions as the rows of their `audit` items name them, by ID; an unknown one is missing."""
    rows = item.connection.execute(
        "SELECT s.id, s.org_id, s.wg_id, s.task_id, s.device_id, s.depth, m.principal_id"
        f" FROM hub.session s{ACTING} WHERE s.id = ANY(%s::uuid[])",
        (sorted(set(sessions)),),
    ).fetchall()
    return {
        session: Reporter((org, wg, task, session), device, SessionActor(agent_kind(depth), session, person))
        for session, org, wg, task, device, depth, person in rows
    }


def _reporter(item: ItemContext, session: UUID) -> Reporter:
    """`device:session` of an `audit` item: its session, which runs on the pushing device (else `404 not_found` or
    `403 forbidden`, as `agent_hub.outbox.base.session_on_device`). The first item behind the audit lock reads the
    sessions of all items of the part; one it did not find is read again, as an item between them may have written it.
    Only behind that lock, which every change of a membership and of a session's device holds until its commit: what is
    read before it may be old once the part has it, so it serves the one item alone. Nor is a session kept that the
    part itself moves on."""
    push = item.push
    if not push.audited or session in push.turned:
        found = _reporters(item, [session]).get(session)
    else:
        if push.reporters is None:
            named = [UUID(body.session_id) for body in push.audit_bodies if body.session_id is not None]
            push.reporters = _reporters(item, [session, *named])
        if session not in push.reporters:
            push.reporters.update(_reporters(item, [session]))
        found = push.reporters.get(session)
    if found is None:
        raise HubError("not_found")
    on_device(item, found.device)
    return found


def _scope(
    item: ItemContext, body: AuditBody, reporter: Reporter | None
) -> tuple[UUID | None, UUID | None, UUID | None, UUID | None]:
    """`(org_id, wg_id, task_id, session_id)` of the row (module docstring)."""
    if reporter is not None:
        if body.task_id is not None and UUID(body.task_id) != reporter.scope[2]:
            raise HubError("request_invalid")
        return reporter.scope
    if body.task_id is None:
        return None, None, None, None
    row = item.connection.execute("SELECT org_id, wg_id, id FROM hub.task WHERE id = %s", (body.task_id,)).fetchone()
    if row is None:
        raise HubError("not_found")
    if not item.view().reads_wg(row[1]):
        raise HubError("forbidden")
    return row[0], row[1], row[2], None


def _follow_wake(item: ItemContext, session: UUID) -> None:
    """A resting main session was told the end of its step: its task no longer waits for that wake (ADR-4685), so its
    attention record follows. A session at work shows its turn, whatever was delivered in it."""
    row = item.connection.execute(
        "SELECT task_id FROM hub.session WHERE id = %s AND depth = 0 AND state IN ('idle', 'suspended')", (session,)
    ).fetchone()
    if row is not None:
        attention.refresh(item.connection, row[0], item.now, item.effects)


def _mark_ping(item: ItemContext, body: AuditBody, session: UUID | None) -> None:
    if session is None:
        raise HubError("request_invalid")
    # before the ping's row, as every other writer of it (`agent_hub.notifications.steps`, "Lock order"); the audit row
    # of the delivery needs the lock in any case
    wait_audit_lock(item.connection)
    append_held(item.connection)  # what follows a delivered ping may read the chain (`process`, rule 3c)
    _forget(item, session)
    marked = item.connection.execute(
        "UPDATE hub.session_ping SET delivered_at = COALESCE(delivered_at, %s), next_at = NULL"
        " WHERE id = %s AND session_id = %s AND kind = %s"
        " RETURNING id, kind, ref, COALESCE(step_ended_at, created_at)",
        (item.now, body.detail["ping_id"], session, body.detail["kind"]),
    ).fetchone()
    if marked is not None:
        if body.detail["kind"] in RUNNER_PING_KINDS:
            # the second ping of the same end too
            steps.told(item.connection, session, [marked], item.now, item.effects)
            _follow_wake(item, session)
        return
    if body.detail["kind"] in RUNNER_PING_KINDS:
        hub_ping = item.connection.execute(
            "SELECT 1 FROM hub.session_ping WHERE id = %s AND session_id = %s", (body.detail["ping_id"], session)
        ).fetchone()
        if hub_ping is None:
            return
    raise HubError("not_found")


def _forget(item: ItemContext, session: UUID) -> None:
    """Pings of the session end here: its later reads in the part look for themselves."""
    for read in [read for read in item.push.open_reads or () if read[0] == session]:
        del (item.push.open_reads or {})[read]


def _open_read(item: ItemContext, session: UUID, kind: str, ref: str) -> list[tuple[Any, ...]]:
    """`steps.read_open`, read for all reads of the part at once. Only behind the audit lock, without which no other
    transaction writes the ping of a step, and only for a session whose turn cannot begin in the part: a ping the part
    itself writes is as new as its items, so no turn in it began after that ping."""
    push = item.push
    if not push.audited or session in push.turned:
        return steps.read_open(item.connection, session, kind, ref)
    if push.open_reads is None:
        reads = [
            (UUID(body.session_id), steps.READ_KINDS[body.action], body.target_id)
            for body in push.audit_bodies
            if body.session_id is not None and body.action in steps.READ_KINDS and body.result == "ok"
        ]
        push.open_reads = steps.reads_open(item.connection, [read for read in reads if read[0] not in push.turned])
    found = push.open_reads.get((session, kind, ref))
    return steps.read_open(item.connection, session, kind, ref) if found is None else found


def _read_tells(item: ItemContext, body: AuditBody, session: UUID | None) -> bool:
    """Whether it waited for the audit lock. A session that reads the result of a step in a turn of after its ping was
    told its end (`steps.read_open`), also when the read log only counts this read. The locks as in `_mark_ping`, and
    only when such a ping is open: most reads are polls of a step that still runs."""
    kind = steps.READ_KINDS.get(body.action)
    if session is None or kind is None or body.result != "ok":
        return False
    found = _open_read(item, session, kind, body.target_id)
    if not found:
        return False
    wait_audit_lock(item.connection)
    append_held(item.connection)
    _forget(item, session)
    steps.told(item.connection, session, found, item.now, item.effects)
    _follow_wake(item, session)
    return True


def _append(item: ItemContext, row: AuditRow) -> None:
    """Append the row of the item, or keep it for one append with the rows of the part's other items
    (`agent_hub.audit.chain.hold`, `agent_hub.outbox.process`, rule 3c): appended alone each costs the lock statement, a
    read of the chain's head and an insert while the part holds the lock the pushes of all devices wait for (ADR-1191).
    A row is kept only in a part without savepoints (`PushContext.bare`) that surely holds the audit lock
    (`PushContext.audited`): the append at the end then waits for nothing, so it never waits behind a shared row
    (rule 2c). The first row of a part that does not hold the lock yet is appended here, as before, and takes it."""
    if item.push.bare and item.push.audited:
        hold(item.connection, row)
        return
    append_audit(item.connection, row)
    if item.push.bare:  # no savepoint whose rollback could give the lock back
        item.push.audited = True


def handle(item: ItemContext, body: AuditBody) -> None:
    """Write the audit row (and mark a delivered ping, or one whose step the session read)."""
    reporter = None if body.session_id is None else _reporter(item, UUID(body.session_id))
    org, wg, task, session = _scope(item, body, reporter)
    if body.action == PING_DELIVERED:
        _mark_ping(item, body, session)
        waited = True
    else:
        waited = _read_tells(item, body, session)
    if waited and session is not None:
        reporter = _reporter(item, session)  # as it is behind the lock
    actor = None if reporter is None else reporter.actor
    row = AuditRow(
        at=item.now,
        actor_kind="device" if actor is None else actor.kind,
        actor_id=item.device if actor is None else actor.id,
        action=body.action,
        result=body.result,
        org_id=org,
        wg_id=wg,
        task_id=task,
        session_id=session,
        device_id=item.device,
        target_kind=body.target_kind,
        target_id=body.target_id,
        detail=body.detail,
        on_behalf_of=None if actor is None else actor.on_behalf_of,
    )
    log = item.push.read_log
    if log is None or not body.action.startswith(READ_PREFIX):
        _append(item, row)
        if body.action == PROMPT_REFUSED and session is not None:
            item.settles.append(cast(UUID, task))  # a session's row names its task (`_scope`)
        former = decisions.carried_value(body.detail) if body.action == RUNNER_ALERT else None
        if former is not None:
            # one primary-key insert; the job `device.decision_carry` writes the override (ADR-1191 section 4)
            decisions.ask_carry(item.connection, item.device, former, now=item.now)
        return
    window, key = log.repeat_window(row), read_key(row)
    if window is not None or key in item.push.reads:
        item.later.append(lambda _context: log.count(row, window=window))
        return
    stored = append_audit(item.connection, row)
    item.push.reads.add(key)
    item.later.append(lambda _context: log.opened(stored))
