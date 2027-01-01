"""The one hold of a send for the owner's confirmation (ADR-904 decision 8; stages S2a and S2b; rule E-76; 03-api.md
sections 4.8 and 6.1).

A send that acts as its owner - a `telegram.send` with a vault item of kind `telegram_account` (stage S2b,
`agent_hub.vault.telegram`) or a `mail.send` with a mailbox record (stage S2a, `agent_hub.mailboxes.writing`) - can
wait for the confirmation of one user. Both are held here, in `hub.vault_send`, keyed by the operation and the
**subject** (`SUBJECTS`: `vault_item`, the item; `mailbox`, the mailbox record), so an operation that asks for a second
item or mailbox is held there anew and only that subject's confirming user sees and decides it.

- `hold`: the hub stores the send, waiting until `CONFIRM_SECONDS` later, and the device that executes it is answered
  `held_until` with `retry_after_seconds` (`ASK_AGAIN_SECONDS`): it sends nothing and asks again after that long - the
  hub, not the device, sets the schedule (rule E-76).
- `asked_again`: a send asked about before is allowed (no confirmation asked for, or confirmed), `declined`, run out
  (`unconfirmed`) or still held.
- `confirmations_for` (`GET /v1/me/vault-confirmations`): the sends held for the user now, of both subjects, newest
  first, only while their operation is still `accepted` or `executing` (an ended send needs no decision); each names
  its `subject` and, as `item_id`, the ID of the subject - the `{id}` of the decision's path.
- `confirm` (`PUT /v1/vault/items/{id}/confirmations/{operation}`, `{id}` the subject): the confirming user confirms or
  declines one held send. A decided one is not decided again (`409 conflict`, `decided`; the same decision repeated
  changes nothing), one that ran out neither (`expired`); a send held for another user, or no such send, is
  `404 not_found`. Audited as `vault.decision` (a vault item) or `mail.confirm` (a mailbox), never content.

A held send is no work: from the beginning of the hold to its decision or its end the task shows the wait for that user
(`agent_hub.sessions.work.CONFIRMATION`, ADR-4759), stored in the transaction that holds or decides (`waits_changed`).

The message itself - chat and text, or recipients, subject and body - stays in the operation's sealed parameters, which
the user opens as a member of the workgroup (the agent tool shows them, `vault held`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
VAULT_ITEM = "vault_item"
MAILBOX = "mailbox"
SUBJECTS = (VAULT_ITEM, MAILBOX)
"""The kinds of a hold's subject (`hub.vault_send.subject`)."""
OPEN_STATES = ("accepted", "executing")
CONFIRM_SECONDS = 900
"""How long the hub holds a send for the confirmation (decision 8): the 15 minutes an operation waits for the task
owner to connect GitHub (KOR-25, `agent_runner.operations.pipeline.HOLD_S`)."""
ASK_AGAIN_SECONDS = 5
"""How long the executing device waits before it asks again about a held send (`retry_after_seconds`, at most the
contract's 60): a few seconds, so a confirmation is carried out at once, at one small request per held send."""
MAX_CONFIRMATIONS = 100
"""At most this many held sends answered at once (the contract's bound; each waits at most `CONFIRM_SECONDS`)."""
DECISIONS = {VAULT_ITEM: ("vault.decision", "vault_item"), MAILBOX: ("mail.confirm", "credential")}
"""The audit action and target kind of a decision, per subject."""


@dataclass(frozen=True)
class Operation:
    """The operation a send belongs to: its ID and where it runs."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID


def hold(
    connection: Connection,
    op: Operation,
    subject: str,
    subject_id: UUID,
    *,
    confirm_by: UUID | None,
    now: datetime,
) -> datetime | None:
    """Store a send asked about for the first time (module docstring); the time it is held until (None: no confirmation
    is asked for - only a vault item's send is stored without one, for the rate bound of `telegram.send`)."""
    until = None if confirm_by is None else now + timedelta(seconds=CONFIRM_SECONDS)
    item, mailbox = (subject_id, None) if subject == VAULT_ITEM else (None, subject_id)
    connection.execute(
        "INSERT INTO hub.vault_send (operation_id, subject, item_id, mailbox_id, org_id, wg_id, task_id, session_id,"
        " asked_at, confirm_by, until) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (op.id, subject, item, mailbox, op.org_id, op.wg_id, op.task_id, op.session_id, now, confirm_by, until),
    )
    return until


def lock(connection: Connection, subject_id: UUID) -> None:
    """Serialise the uses of one subject until the transaction ends, before its stored send is read: two first asks at
    once never both insert (the primary key would refuse the second) nor both record a new hold."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"vault_send:{subject_id}",))


def held(connection: Connection, operation_id: UUID, subject_id: UUID) -> tuple[Any, ...] | None:
    """The stored send of the operation and subject, locked (`confirm_by`, `until`, `allow`), None before it is asked
    about."""
    return connection.execute(
        "SELECT confirm_by, until, allow FROM hub.vault_send WHERE operation_id = %s AND subject_id = %s FOR UPDATE",
        (operation_id, subject_id),
    ).fetchone()


def asked_again(row: tuple[Any, ...], now: datetime) -> tuple[str | None, datetime | None, bool]:
    """A send asked about before (`held`): the reason of a refusal or None, the time it is still held until (None: act
    now), and whether this answer is new (False: still held, asked again - nothing new to record)."""
    held_by, until, allow = row
    if held_by is None or allow is True:
        return None, None, True
    if allow is False:
        return "declined", None, True
    if until <= now:
        return "unconfirmed", None, True
    unchanged()  # still waiting: asked again, nothing new to record
    return None, until, False


COLUMNS = "operation_id, subject_id, task_id, session_id, org_id, wg_id, asked_at, until, allow, decided_at, subject"


def _confirmation(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "operation_id": str(row[0]),
        "subject": row[10],
        "item_id": str(row[1]),
        "task_id": str(row[2]),
        "session_id": str(row[3]),
        "org_id": str(row[4]),
        "wg_id": str(row[5]),
        "asked_at": format_time(row[6]),
        "until": format_time(row[7]),
        "allow": row[8],
        "decided_at": None if row[9] is None else format_time(row[9]),
    }


def confirmations_for(connection: Connection, user: UUID, now: datetime) -> list[dict[str, Any]]:
    """`GET /v1/me/vault-confirmations` (module docstring)."""
    columns = ", ".join(f"s.{name.strip()}" for name in COLUMNS.split(","))
    rows = connection.execute(
        f"SELECT {columns} FROM hub.vault_send s JOIN hub.operation o ON o.id = s.operation_id"
        " WHERE s.confirm_by = %s AND s.decided_at IS NULL AND s.until > %s AND o.state = ANY(%s)"
        " ORDER BY s.asked_at DESC, s.operation_id DESC, s.subject_id DESC LIMIT %s",
        (user, now, list(OPEN_STATES), MAX_CONFIRMATIONS),
    ).fetchall()
    return [_confirmation(row) for row in rows]


def subject_of(connection: Connection, subject_id: UUID, operation_id: UUID) -> str | None:
    """The subject kind of the stored send of the operation and subject, None when there is none."""
    row = connection.execute(
        "SELECT subject FROM hub.vault_send WHERE operation_id = %s AND subject_id = %s", (operation_id, subject_id)
    ).fetchone()
    return None if row is None else str(row[0])


def waits_changed(connection: Connection, task_id: UUID, now: datetime, effects: Effects) -> None:
    """A hold of the task began or was decided: its state and its record follow in this transaction (ADR-4759), which
    holds the audit lock since it recorded that step. The end of a hold nobody decided has no writer;
    `agent_hub.operations.jobs.settle_lagging` brings it along."""
    from agent_hub.sessions import taskstate  # noqa: PLC0415 - the sessions area reads the holds

    taskstate.settle(connection, task_id, now, taskstate.HUB, effects)


def confirm(
    connection: Connection,
    subject_id: UUID,
    operation_id: UUID,
    *,
    user: UUID,
    allow: bool,
    now: datetime,
    effects: Effects,
) -> dict[str, Any]:
    """The confirming user's decision on one held send (module docstring)."""
    row = connection.execute(
        f"SELECT {COLUMNS}, confirm_by FROM hub.vault_send WHERE operation_id = %s AND subject_id = %s FOR UPDATE",
        (operation_id, subject_id),
    ).fetchone()
    if row is None or row[11] != user:
        raise HubError("not_found")
    if row[8] is not None:
        if row[8] is not allow:
            raise HubError("conflict", detail={"reason": "decided"})
        unchanged()
        return _confirmation(row)
    if row[7] <= now:
        raise HubError("conflict", detail={"reason": "expired"})
    connection.execute(
        "UPDATE hub.vault_send SET allow = %s, decided_at = %s WHERE operation_id = %s AND subject_id = %s",
        (allow, now, operation_id, subject_id),
    )
    action, target_kind = DECISIONS[row[10]]
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=row[4],
            wg_id=row[5],
            task_id=row[2],
            session_id=row[3],
            target_kind=target_kind,
            target_id=str(subject_id),
            detail={"operation_id": str(operation_id), "allow": allow},
        ),
    )
    waits_changed(connection, row[2], now, effects)
    return _confirmation((*row[:8], allow, now, row[10]))
