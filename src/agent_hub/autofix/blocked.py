"""What auto-fix cannot do, decided by the hub alone (ADR-1088 section 8).

- `fork_unwritable`: the head is a fork (`Pull.head_is_fork`) and the platform's App is known not to be installed on its
  owner (`installed`, I-6); `store.decide` blocks it before any order, with the install link as its step
  (`store._step`). While the hub does not know the installation (`None`), it orders, and the session's refusal below
  tells it.
- The refusal of the order's own turn (`refusal`): the first `github.merge_base` or `github.push` of the session the
  order was handed to, from `handed_at` to the end of the order's turn (`store.turn_end`; while that turn runs or has
  not begun, up to now), whose error code is one of `store.OPERATION_CODES` or `store.FORK_CODES`. The window starts at
  the hand-over, not at the device's `taken` report, which comes up to a fetch later than the session's first operation.
  An operation the central state links to another pull request (`pulls.PullState.elsewhere`: another repository or
  number) is no refusal of the order; the parameters of a refused operation are sealed, so one the central state links
  to no pull request counts. The order then ends `blocked` with that code as its reason and a person is told once.
  Type, state and error code of an operation are in the clear (04-crypto.md section 7); no device and no GitHub read is
  needed. An operation outside that window - before the hand-over, or in a later turn - is no refusal of the order.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast
from uuid import UUID

from . import pulls as port
from . import store

OPERATIONS = ("github.merge_base", "github.push")
CANDIDATES = 50
"""The refused operations of one order's window one read looks at, the oldest first."""


def installed(connection: store.Connection, state: port.PullState, pull: port.Pull) -> bool | None:
    """Whether the platform's App is installed on the head's owner of a fork (None: not a fork, or not known)."""
    if not pull.head_is_fork or pull.head_owner_id is None:
        return None
    return state.installed(connection, port.APP_SLUG, [pull.head_owner_id]).get(pull.head_owner_id)


def refusal(connection: store.Connection, state: port.PullState, order: store.Order) -> str | None:
    """The code of the first refused `github.merge_base` or `github.push` of the order's turn on its pull request
    (module docstring)."""
    until = store.turn_end(connection, order)
    rows: list[Any] = connection.execute(
        "SELECT id, error_code FROM hub.operation WHERE session_id = %s AND type = ANY(%s) AND created_at >= %s"
        " AND (%s::timestamptz IS NULL OR created_at <= %s) AND error_code = ANY(%s) ORDER BY created_at, id LIMIT %s",
        (
            order.session_id,
            list(OPERATIONS),
            order.handed_at,
            until,
            until,
            [*store.OPERATION_CODES, *store.FORK_CODES],
            CANDIDATES,
        ),
    ).fetchall()
    other = state.elsewhere(connection, order.pull_id, [cast(UUID, row[0]) for row in rows])
    return next((cast(str, row[1]) for row in rows if row[0] not in other), None)


def refusals(decision: store.Decision, state: port.PullState, taken: Iterable[store.Order]) -> None:
    """Block every taken order whose turn's own operation was refused (module docstring), told once; a refusal of a
    branch the platform cannot write (`store.FORK_CODES`) is `fork_unwritable`. An order read without a refusal is
    marked read (`checked_at`), and once its turn has ended settled (`settled_at`): it is not read again."""
    connection, now = decision.connection, decision.now
    for order in taken:
        code = refusal(connection, state, order)
        if code is None:
            ended = store.turn_end(connection, order) is not None
            connection.execute(
                "UPDATE hub.pr_fix SET checked_at = %s, settled_at = %s WHERE id = %s",
                (now, now if ended else None, order.id),
            )
            continue
        reason = store.FORK_UNWRITABLE if code in store.FORK_CODES else code
        blocked = store.set_row(connection, order, state=store.BLOCKED, reason=reason, error_code=code, ended_at=now)
        decision.audit(blocked, store.BLOCKED, code)
        store.notify(decision, blocked)


def taken_orders(connection: store.Connection, limit: int) -> list[store.Order]:
    """The taken orders whose turn is not settled that the sweep reads the refusal of, the one read longest ago (or
    never) first."""
    rows: list[Any] = connection.execute(
        f"SELECT {store.COLUMNS} FROM hub.pr_fix WHERE state = 'taken' AND settled_at IS NULL"
        " ORDER BY checked_at NULLS FIRST, taken_at, id LIMIT %s FOR UPDATE SKIP LOCKED",
        (limit,),
    ).fetchall()
    return [store.Order(*row) for row in rows]
