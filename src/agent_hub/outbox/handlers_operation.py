"""Outbox item `operation_transition` (03-api.md sections 6.1 and 9, 02-data-model.md section 2.5).

The operation was registered through `POST /v1/device/operations` (HUB-12); the outbox reports how its execution went.
`device:session`: the operation must belong to the pushing device (`404 not_found` for an unknown operation,
`403 forbidden` for another device's). An operation the hub
routed to a central executor (`executor_id`, rule E-62, ADR-538 section 4, step P1) is reported by that executor, whose
`operation.result` event it then names; the session's device may only give it up (`expired`, `403 forbidden` for
every other step). Allowed steps: `accepted` →
`executing`; `accepted`/`executing` → `succeeded` or `failed`; `received`/`accepted`/`executing` → `expired`. The
current state again changes nothing (a retry with another `origin_seq`), except that `executing` again with another
`test_vm` (a `test.run` the runner carries out itself, ADR-4759: it waits for its VM or its command runs there) stores
that word and derives the task again; every other step - in particular from a
final state - is `400 request_invalid`, with one exception (`_expired_by_hub`, ADR-4685): the hub itself ended the
operation `expired` with `timeout` because nobody reported its end in time, and the executor reports the real end after
all. `succeeded` or `failed` then replaces the assumption, with the reported error code, and the task is told once more.
Not for `mac.request`, whose booking the hub voided with the expiry. `test_vm` of another operation type is
`400 request_invalid` as well. A `result_event_id` must name the device's
`operation.result` event of this operation (`ref` = operation), which the runner sends earlier in the outbox.

Effects: the operation row (`state`, `error_code`, `retryable`, `result_event_id`; `started_at` = receive time of
`executing`, `finished_at` = receive time of a final state), an `operation_transition` row (`at` = device clock,
`by_id` = device), the release of the operation's dedupe slot on `failed` and `expired` (02-data-model.md section
2.5), on `succeeded` of a push or rebase the head it published in a core repository (`written`,
`agent_hub.automerge.heads`; auto-merge decides that repository's pull requests again after the commit), on a final
state the one audit row `operation.<state>` of the operation, which also names when it was accepted and started
(`agent_hub.operations.steps`; `executing` leaves its transition row alone; actor: the operation's session as
`main_agent`/`subagent` on behalf of the operation's stored `triggered_by` while it names an active member of the org,
else nobody - `steps.on_behalf_of`, ADR-095 section 4, ADR-636; `device_id` the device; with the operation's
`github_identity` and `triggered_by`), on a final state the durable wake of the task that waits for it
(`agent_hub.notifications.steps.operation_ended`, ADR-4685; before the attention record is refreshed, so the record
shows the wake and never a finished task in between), the task's state, which follows its running operations
(`agent_hub.sessions.taskstate.settle_all`, ADR-4581: the task row is taken after the operation row, under the audit
lock this handler takes), with the refresh of the task's attention record (`agent_hub.attention.store`, ADR-076) -
once for all steps of a part, after its last item (`ItemContext.settles`) - and the `operation` frame for the org's
browsers after the commit. Pings to the requesting session and other reactions are added by later areas as handlers of
the same kind (ADR-030).

Lock order: the handler takes the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`) first, then the operation row
(`FOR UPDATE`), then the dedupe slot - the order of a registration (`agent_hub.operations.register`: audit lock, then
the slot) and of the expiry job (`agent_hub.operations.jobs`). The push cannot be relied on to hold the audit lock
already: since the owner decision of 2026-12-15 (ADR-063 section 4) `append_events` writes no audit row for an
`operation.result` (`agent_hub.audit.eventbatch.BATCHED_KINDS`), so a push of only that event and a `failed` or
`expired` step would otherwise lock the row and the slot before it waits for the audit lock, the reverse of a
registration.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from functools import partial
from typing import Any, cast
from uuid import UUID

from agent_hub.audit.agents import agent_kind
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, hold
from agent_hub.automerge import heads
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.notifications import steps
from agent_hub.operations import reviews, waiting
from agent_hub.operations.steps import end_detail, identity_detail, on_behalf_of
from agent_hub.outbox.base import Connection, ItemContext, moment
from agent_hub.outbox.bodies import OperationTransitionBody

ALLOWED_FROM = {
    "executing": frozenset({"accepted"}),
    "succeeded": frozenset({"accepted", "executing"}),
    "failed": frozenset({"accepted", "executing"}),
    "expired": frozenset({"received", "accepted", "executing"}),
}
TEST_RUN = "test.run"
RESULT_KIND = "operation.result"
RELEASES_SLOT = frozenset({"failed", "expired"})
RESULTS = frozenset({"succeeded", "failed"})
"""The states an executor reports with a result."""
UNDONE_WITH_EXPIRY = frozenset({"mac.request"})
"""Types whose expiry the hub acted on itself (`agent_hub.operations.jobs.void_bookings`): no late result."""
ROW_COLUMNS = (
    "id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, error_code, retryable, duplicate_of,"
    " attempt, params_event_id, result_event_id, created_at, decided_at, started_at, finished_at, github_identity,"
    " triggered_by, executor_id"
)
ROW_FIELDS = (
    "operation_id",
    "org_id",
    "wg_id",
    "task_id",
    "session_id",
    "device_id",
    "actor_id",
    "type",
    "state",
    "error_code",
    "retryable",
    "duplicate_of",
    "attempt",
    "params_event_id",
    "result_event_id",
    "created_at",
    "decided_at",
    "started_at",
    "finished_at",
    "github_identity",
    "triggered_by",
    "executor_id",
)


def _json(value: object) -> object:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return format_time(value)
    return value


def operation_row(connection: Connection, operation_id: UUID | str) -> dict[str, Any]:
    """The operation as the `operation` frame carries it (`contracts/api/objects.json` `operation_row`)."""
    return operation_row_sent(connection, operation_id)()


def operation_row_sent(connection: Connection, operation_id: UUID | str) -> Callable[[], dict[str, Any]]:
    """`operation_row` with its answer read by the returned call, for a statement that goes out in a pipeline."""
    sent = connection.execute(f"SELECT {ROW_COLUMNS} FROM hub.operation WHERE id = %s", (operation_id,))

    def read() -> dict[str, Any]:
        row = cast(tuple[object, ...], sent.fetchone())
        return {name: _json(value) for name, value in zip(ROW_FIELDS, row, strict=True)}

    return read


def tasks_of(connection: Connection, operations: Collection[str]) -> dict[str, UUID]:
    """The task of each of these operations, whoever reports them, in one read without a lock: the push asks before it
    takes the audit lock (`agent_hub.outbox.process`, rule 3b). An unknown one is left out; its step is refused."""
    return dict(
        connection.execute(
            "SELECT id::text, task_id FROM hub.operation WHERE id = ANY(%b::uuid[])",
            ([UUID(operation) for operation in sorted(operations)],),
        ).fetchall()
    )


def _check_result_event(item: ItemContext, event_id: str, operation_id: UUID) -> None:
    """The result event is the device's own, of this operation, and came before the step: stored already, or earlier in
    the same part, which stores it with the step (`PushContext.arriving`)."""
    arriving = item.push.arriving.get(event_id)
    if arriving is not None and arriving[0] < item.origin_seq and arriving[1:] == (RESULT_KIND, str(operation_id)):
        return
    row = item.connection.execute("SELECT kind, author_id, ref FROM hub.event WHERE id = %s", (event_id,)).fetchone()
    if row is None or tuple(row) != (RESULT_KIND, item.device, str(operation_id)):
        raise HubError("request_invalid")


def _check_reporter(reporter: UUID, device: UUID, executor: UUID | None, state: str) -> None:
    """The pushing device may report this step (module docstring): the session's device, or - for an operation routed
    to a central executor - that executor, while the session's device may then only give it up (`expired`)."""
    if executor is None or executor == device:
        if reporter != device:
            raise HubError("forbidden")
        return
    if reporter == executor or (reporter == device and state == "expired"):
        return
    raise HubError("forbidden")


def _expired_by_hub(connection: Connection, operation: UUID, kind: str) -> bool:
    """The hub ended the operation `expired` for want of a report (`agent_hub.operations.jobs`), no device did: its
    newest transition is the hub's own (`by_id` NULL) with `timeout`. One that expired `hub_unreachable` was never
    decided, so nothing of it can have run."""
    if kind in UNDONE_WITH_EXPIRY:
        return False
    newest = connection.execute(
        "SELECT state, error_code, by_id FROM hub.operation_transition WHERE operation_id = %s"
        " ORDER BY seq DESC LIMIT 1",
        (operation,),
    ).fetchone()
    return newest is not None and tuple(newest) == ("expired", "timeout", None)


def _person(item: ItemContext, org: UUID, triggered_by: UUID | None) -> UUID | None:
    """On whose behalf the operation runs (`on_behalf_of`), read once per push (`PushContext.members`)."""
    members = item.push.members
    if (org, triggered_by) not in members:
        members[org, triggered_by] = on_behalf_of(item.connection, org, triggered_by)
    return members[org, triggered_by]


def handle(item: ItemContext, body: OperationTransitionBody) -> None:
    """Apply the reported operation step (module docstring)."""
    connection = item.connection
    with connection.pipeline():
        # the audit lock before the operation row and its dedupe slot (lock order of the module docstring)
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        locking = connection.execute(
            "SELECT o.id, o.org_id, o.wg_id, o.task_id, o.session_id, o.device_id, o.type, o.state, o.duplicate_of,"
            " o.github_identity, o.triggered_by, s.depth, o.executor_id, o.test_vm, o.decided_at, o.started_at"
            " FROM hub.operation o"
            " JOIN hub.session s ON s.id = o.session_id WHERE o.id = %s FOR UPDATE OF o",
            (body.operation_id,),
        )
    found = locking.fetchone()
    if found is None:
        raise HubError("not_found")
    (
        operation,
        org,
        wg,
        task,
        session,
        device,
        kind,
        state,
        duplicate_of,
        github_identity,
        triggered_by,
        depth,
        executor,
        test_vm,
        decided_at,
        started_at,
    ) = found
    _check_reporter(item.device, device, executor, body.state)
    if body.test_vm is not None and kind != TEST_RUN:
        raise HubError("request_invalid")
    if state == body.state:
        if body.test_vm is not None and body.test_vm != test_vm:
            connection.execute("UPDATE hub.operation SET test_vm = %s WHERE id = %s", (body.test_vm, operation))
            item.settles.append(task)
        return
    late = state == "expired" and body.state in RESULTS and _expired_by_hub(connection, operation, kind)
    if state not in ALLOWED_FROM[body.state] and not late:
        raise HubError("request_invalid")
    if body.result_event_id is not None:
        _check_result_event(item, body.result_event_id, operation)
    at = moment(body.at)
    final = body.state != "executing"
    person = _person(item, org, triggered_by)
    asking: steps.Asking | None = None
    # behind the audit lock the hub waits once for all of it (ADR-1191, ADR-5802)
    with connection.pipeline():
        connection.execute(
            # the `timeout` of an expiry that a late result replaces does not stay beside it
            "UPDATE hub.operation SET state = %s, error_code = COALESCE(%s, CASE WHEN NOT %s THEN error_code END),"
            " retryable = COALESCE(%s, retryable), result_event_id = COALESCE(%s, result_event_id),"
            " started_at = CASE WHEN %s THEN COALESCE(started_at, %s) ELSE started_at END,"
            " finished_at = CASE WHEN %s THEN %s ELSE finished_at END, test_vm = COALESCE(%s, test_vm) WHERE id = %s",
            (
                body.state,
                body.error_code,
                late,
                body.retryable,
                body.result_event_id,
                not final,
                item.now,
                final,
                item.now,
                body.test_vm,
                operation,
            ),
        )
        connection.execute(
            "INSERT INTO hub.operation_transition (operation_id, seq, state, error_code, at, by_id) VALUES"
            " (%s, (SELECT COALESCE(MAX(seq), 0) + 1 FROM hub.operation_transition WHERE operation_id = %s), %s, %s,"
            " %s, %s)",
            (operation, operation, body.state, body.error_code, at, item.device),
        )
        if final:  # one row per operation, the one of its end (`agent_hub.operations.steps`)
            hold(  # with the rows of the part's other steps in one append (`agent_hub.outbox.process`, rule 3c)
                connection,
                AuditRow(
                    at=item.now,
                    actor_kind=agent_kind(depth),
                    actor_id=session,
                    action=f"operation.{body.state}",
                    result="ok",
                    org_id=org,
                    wg_id=wg,
                    task_id=task,
                    session_id=session,
                    device_id=item.device,
                    target_kind="operation",
                    target_id=str(operation),
                    detail={
                        "type": kind,
                        "error_code": body.error_code,
                        "duplicate_of": None if duplicate_of is None else str(duplicate_of),
                        "local_check": None,
                        **identity_detail(github_identity, triggered_by),
                        **end_detail(decided_at, started_at),
                    },
                    on_behalf_of=person,
                ),
            )
        read_row = operation_row_sent(connection, operation)
        if final:
            asking = steps.asker_sent(connection, operation)
    item.effects.org_frame(org, "operation", read_row())
    if state == "accepted":  # the device's backlog may be one operation shorter: the open pages learn it
        item.after.append(partial(waiting.reported, decided_at, item.push.clock or (lambda: item.now)))
    if body.state in RELEASES_SLOT:
        reviews.release_ended(connection, operation, item.now)  # the slot, and the claim (ADR-1145)
    if body.state == "succeeded":
        # the head a push or rebase published in a core repository (`agent_hub.automerge.heads`)
        repo = heads.published(
            connection, operation=operation, org=org, task=task, kind=kind, written=body.written, at=item.now
        )
        if repo is not None:  # after the commit: a pull request that waited for the proof of its head
            item.after.append(partial(heads.decide_again, repo))
    if final:
        item.ended = (kind, session, task, org)
        # the durable wake of the task that waits for it (ADR-4685), before its record is refreshed with its state
        steps.operation_ended(
            connection, operation, item.now, item.effects, told=not late, at=at, late=late, asking=asking
        )
    # the task works while an operation of a live session of it runs (ADR-4581): its state follows, then its record,
    # once for all steps of the part
    item.settles.append(task)
