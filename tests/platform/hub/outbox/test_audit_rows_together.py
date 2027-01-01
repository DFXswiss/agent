"""ADR-1191: a part of a push appends the audit rows of its `audit` items in one append (`agent_hub.outbox.process`,
rule 3c).

Appended alone, each row costs the lock statement, a read of the chain's head and an insert while the part holds the
lock of the audit chain, which the pushes of all devices wait for (`agent_hub.audit.turns.PUSHES`). The rows keep their
order in the chain, also around a row that is appended at once, and a refused item leaves the rows of the others as
they always were."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.sessions import transitions
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox

ROUTE = "/v1/device/outbox"
ALERT = "runner.alert"
READ = "read.session.get_operation"
APPEND = "INSERT INTO hub.audit"


@pytest.fixture
def appends(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The inserts into the audit chain by the pushes, in their order."""
    found: list[str] = []
    done = timing.statement_done

    def measured(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == ROUTE and options.get("fixed") is None and not options.get("command"):
            text = timing.shape_of(query).text
            if text.upper().startswith(APPEND.upper()):
                found.append(text)

    monkeypatch.setattr(timing, "statement_done", measured)
    return found


def alert(outbox: Outbox, origin_seq: int) -> Any:
    """An alert whose value names its item."""
    return outbox.audit(origin_seq, ALERT, {"alert": "vm_budget_exceeded", "value": origin_seq}, target_kind="device")


def read(outbox: Outbox, origin_seq: int, session: str) -> Any:
    return outbox.audit(
        origin_seq, READ, {"result_count": origin_seq}, session_id=session, target_kind="operation", target_id="op-1"
    )


def chain(outbox: Outbox) -> list[int]:
    """The items of the alerts and reads in the chain, in its order; the chain links every row to the one before."""
    rows = outbox.desk.rows("SELECT seq, prev_hash, hash, action, detail FROM hub.audit ORDER BY seq")
    for before, after in itertools.pairwise(rows):
        assert (after[0], after[1]) == (before[0] + 1, before[2])
    return [
        int(row[4]["value"] if row[3] == ALERT else row[4]["result_count"]) for row in rows if row[3] in (ALERT, READ)
    ]


def test_the_audit_rows_of_a_part_are_appended_together(outbox: Outbox, appends: list[str]) -> None:
    assert outbox.statuses(alert(outbox, 1)) == [(1, "ok", None)]  # the first push creates the device's stream row
    appends.clear()
    items = [alert(outbox, seq) for seq in range(2, 10)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 8
    # the row that takes the lock and the seven others together; eight while each item appended its own
    assert len(appends) <= 2, appends
    assert chain(outbox) == list(range(1, 10))


def test_a_kept_row_keeps_its_place_before_a_row_that_is_appended_at_once(outbox: Outbox, appends: list[str]) -> None:
    """The first read of a window is appended by its item, which opens the window with the stored row
    (`agent_hub.outbox.handlers_audit`): the rows kept before it go into the chain with it, before it."""
    _task, session = outbox.session()
    items = [alert(outbox, 1), alert(outbox, 2), alert(outbox, 3), read(outbox, 4, session), alert(outbox, 5)]
    items += [alert(outbox, 6)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 6
    assert len(appends) <= 3, appends
    assert chain(outbox) == [1, 2, 3, 4, 5, 6]


def test_a_failed_session_later_in_the_part_reads_the_rows_kept_before_it(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What follows a failure is decided from the chain (`agent_hub.sessions.transitions._next` reads the refused
    prompts of the session): a row an item before it kept is appended by then, and a row after it is not."""
    _task, session = outbox.session()
    assert outbox.statuses(alert(outbox, 1)) == [(1, "ok", None)]
    seen: list[list[int]] = []
    decide = transitions._next

    def decided(connection: Any, *found: Any) -> Any:
        rows = connection.execute("SELECT detail FROM hub.audit WHERE action = %s ORDER BY seq", (ALERT,)).fetchall()
        seen.append([int(row[0]["value"]) for row in rows])
        return decide(connection, *found)

    monkeypatch.setattr(transitions, "_next", decided)
    items = [alert(outbox, seq) for seq in (2, 3, 4)]
    items += [outbox.transition(5, session, "failed", "agent_exited"), alert(outbox, 6)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 5
    assert seen == [[1, 2, 3, 4]]
    assert chain(outbox) == [1, 2, 3, 4, 6]


def test_a_refused_item_leaves_the_rows_of_the_others_once_and_in_order(outbox: Outbox) -> None:
    """The part runs again with a savepoint per item (`SavepointsFirst`): the rows kept by the run that was rolled back
    are gone with it, and the second run appends each by its own item."""
    _task, session = outbox.session()
    items = [alert(outbox, 1), alert(outbox, 2), outbox.usage(3, new_id()), alert(outbox, 4), outbox.usage(5, session)]
    assert outbox.statuses(*items) == [
        (1, "ok", None),
        (2, "ok", None),
        (3, "rejected", "not_found"),
        (4, "ok", None),
        (5, "ok", None),
    ]
    assert chain(outbox) == [1, 2, 4]
    assert [detail["origin_seq"] for detail in outbox.rejected_audit()] == [3]
    assert outbox.position() == 5
