"""ADR-1191: a part of a push appends the audit rows of its `audit` items in one append (`agent_hub.outbox.process`,
rule 3c).

Appended alone, each row costs the lock statement, a read of the chain's head and an insert while the part holds the
lock of the audit chain, which the pushes of all devices wait for (`agent_hub.audit.turns.PUSHES`). The rows keep their
order in the chain, also around a row that is appended at once, and a refused item leaves the rows of the others as
they always were."""

from __future__ import annotations

import itertools
import threading
import time
from typing import Any

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.http import timing
from agent_hub.outbox import handlers_audit, process
from agent_hub.sessions import transitions
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox

ROUTE = "/v1/device/outbox"
ALERT = "runner.alert"
READ = "read.session.get_operation"
PING = "ping.delivered"
STEP = "subagent.finished"
APPEND = "INSERT INTO hub.audit"
LOOKED = ("SELECT s.id, s.org_id", "SELECT org_id, wg_id, task_id, id, device_id", "SELECT s.depth", "SELECT p.")
"""How the reads of a session, of its actor and of open pings begin, for one item and for all of a part."""
REFUSED = 4
"""The alert the database refuses as data in the tests of a refused row (`refusing`)."""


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


@pytest.fixture
def selects(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The reads of sessions and of open pings by the pushes, in their order."""
    found: list[str] = []
    done = timing.statement_done

    def measured(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == ROUTE and options.get("fixed") is None and not options.get("command"):
            text = timing.shape_of(query).text
            if text.startswith(LOOKED):  # a shape is cut, so its beginning tells it
                found.append(text)

    monkeypatch.setattr(timing, "statement_done", measured)
    return found


def test_the_sessions_and_open_pings_of_a_part_are_read_once(outbox: Outbox, selects: list[str]) -> None:
    """Every read of a step asks for its session, its actor and the pings it proves: once per part, not per item."""
    sessions = [outbox.session()[1] for _ in range(2)]
    assert outbox.statuses(alert(outbox, 1)) == [(1, "ok", None)]
    selects.clear()
    # the first item takes the audit lock, behind which the pings are read together
    items = [alert(outbox, 2), *(read(outbox, seq, sessions[seq % 2]) for seq in range(3, 11))]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 9
    assert len(selects) == 2, selects
    rows = outbox.desk.rows("SELECT session_id, actor_id, actor_kind FROM hub.audit WHERE action = %s", READ)
    assert {(str(row[0]), str(row[1]), row[2]) for row in rows} == {(each, each, "main_agent") for each in sessions}


def _ping(outbox: Outbox, session: str) -> str:
    """An open ping of an ended step of the session."""
    ping, now = new_id(), outbox.hub.clock()
    outbox.desk.execute(
        "INSERT INTO hub.session_ping (id, session_id, kind, ref, created_at, attempts, next_at)"
        " VALUES (%s, %s, %s, %s, %s, 1, %s)",
        ping,
        session,
        STEP,
        new_id(),
        now,
        now,
    )
    return ping


def test_a_person_removed_while_a_delivery_waits_for_the_audit_lock_is_not_named(outbox: Outbox) -> None:
    """Another transaction holds the audit lock and removes the person the session acts for, while the delivery of a
    ping waits for that lock: the row behind the removal names nobody, and neither do those of the later items."""
    _task, session = outbox.session()
    pings = [_ping(outbox, session) for _ in range(2)]
    outbox.desk.execute("UPDATE hub.session SET triggered_by = owner_id WHERE id = %s", session)
    org, person = outbox.desk.rows("SELECT org_id, triggered_by FROM hub.session WHERE id = %s", session)[0]
    items = [
        outbox.audit(seq, PING, {"ping_id": ping, "kind": STEP, "via": "hook"}, session_id=session)
        for seq, ping in enumerate(pings, 1)
    ]
    answers: list[Any] = []
    waiting = "SELECT count(*) FROM pg_locks WHERE NOT granted AND locktype = 'advisory'"
    with outbox.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        push = threading.Thread(target=lambda: answers.append(outbox.push(*items)))
        push.start()
        until = time.monotonic() + 10
        while int(outbox.desk.rows(waiting)[0][0]) == 0:
            assert time.monotonic() < until, "the push never waited for the audit lock"
            time.sleep(0.005)
        removed = holder.execute(
            "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
            (org, person),
        )
        assert removed.rowcount == 1
    push.join(30)
    assert [result["status"] for result in answers[0].json()["results"]] == ["ok"] * 2
    rows = outbox.desk.rows("SELECT actor_id, on_behalf_of FROM hub.audit WHERE action = %s ORDER BY seq", PING)
    assert [(str(actor), person) for actor, person in rows] == [(session, None)] * 2


def test_an_unknown_session_among_known_ones_is_refused_alone(outbox: Outbox) -> None:
    _task, session = outbox.session()
    items = [read(outbox, 1, session), read(outbox, 2, new_id()), read(outbox, 3, session)]
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "rejected", "not_found"), (3, "ok", None)]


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


@pytest.fixture
def refusing(migrated_db: HubDatabase) -> None:
    """The database refuses the alert `REFUSED` as data: a check of the test's own on the chain, which the rows the
    scene wrote before need not pass. The form of the row is right, so the hub's own check (`validate_row`) keeps it."""
    with migrated_db.admin() as admin:
        admin.execute(
            "ALTER TABLE hub.audit ADD CONSTRAINT audit_refused_in_the_test"
            f" CHECK (action <> '{ALERT}' OR detail->>'value' <> '{REFUSED}') NOT VALID"
        )


@pytest.mark.usefixtures("refusing")
@pytest.mark.parametrize("between", [False, True], ids=["at the end of the part", "before an item of another kind"])
def test_a_kept_row_the_database_refuses_is_rejected_alone(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch, between: bool
) -> None:
    """The refusal comes with the common append, after the item that kept the row was handled: at the end of the part,
    or before the next item of another kind. The part runs again with a savepoint per item (`_with_rows`,
    `SavepointsFirst`), where the refused row is appended by its own item and refuses that item alone."""
    _task, session = outbox.session()
    assert outbox.statuses(alert(outbox, 1)) == [(1, "ok", None)]  # the first push creates the device's stream row
    runs: list[bool] = []
    with_rows = process._with_rows

    def ran(push: Any, run: Any) -> Any:
        runs.append(push.bare)
        return with_rows(push, run)

    monkeypatch.setattr(process, "_with_rows", ran)
    other = [outbox.usage(5, session)] if between else [alert(outbox, 5)]
    items = [alert(outbox, 2), alert(outbox, 3), alert(outbox, REFUSED), *other, alert(outbox, 6)]
    assert outbox.statuses(*items) == [
        (2, "ok", None),
        (3, "ok", None),
        (REFUSED, "rejected", "request_invalid"),
        (5, "ok", None),
        (6, "ok", None),
    ]
    assert runs == [True, False]  # without savepoints, then with one per item
    assert chain(outbox) == ([1, 2, 3, 6] if between else [1, 2, 3, 5, 6])
    assert [detail["origin_seq"] for detail in outbox.rejected_audit()] == [REFUSED]
    assert outbox.receipts() == [
        (1, "audit", "ok", None),
        (2, "audit", "ok", None),
        (3, "audit", "ok", None),
        (REFUSED, "audit", "rejected", "request_invalid"),
        (5, "usage" if between else "audit", "ok", None),
        (6, "audit", "ok", None),
    ]
    assert outbox.position() == 6


def test_a_delivered_ping_later_in_the_part_is_marked_with_the_rows_kept_before_it(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What follows a delivered ping may read the chain (`agent_hub.outbox.handlers_audit._mark_ping`): the rows the
    items before it kept are appended when the ping is marked, and the row of the delivery comes behind them."""
    _task, session = outbox.session()
    ping, now = new_id(), outbox.hub.clock()
    outbox.desk.execute(
        "INSERT INTO hub.session_ping (id, session_id, kind, ref, created_at, attempts, next_at)"
        " VALUES (%s, %s, %s, %s, %s, 1, %s)",
        ping,
        session,
        STEP,
        new_id(),
        now,
        now,
    )
    assert outbox.statuses(alert(outbox, 1)) == [(1, "ok", None)]
    seen: list[tuple[list[int], bool]] = []
    follow = handlers_audit._follow_wake

    def followed(item: Any, found: Any) -> None:
        rows = item.connection.execute("SELECT detail FROM hub.audit WHERE action = %s ORDER BY seq", (ALERT,))
        alerts = [int(row[0]["value"]) for row in rows.fetchall()]
        marked = item.connection.execute(
            "SELECT delivered_at IS NOT NULL FROM hub.session_ping WHERE id = %s", (ping,)
        ).fetchone()
        seen.append((alerts, bool(marked[0])))
        follow(item, found)

    monkeypatch.setattr(handlers_audit, "_follow_wake", followed)
    delivered = outbox.audit(5, PING, {"ping_id": ping, "kind": STEP, "via": "hook"}, session_id=session)
    items = [alert(outbox, 2), alert(outbox, 3), alert(outbox, 4), delivered, alert(outbox, 6)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 5
    assert seen == [([1, 2, 3, 4], True)]
    assert chain(outbox) == [1, 2, 3, 4, 6]
    actions = outbox.desk.rows("SELECT action FROM hub.audit WHERE action = ANY(%s) ORDER BY seq", [ALERT, PING])
    assert [action for (action,) in actions] == [ALERT] * 4 + [PING, ALERT]
    marked = outbox.desk.rows("SELECT delivered_at FROM hub.session_ping WHERE id = %s", ping)
    assert marked == [(outbox.hub.clock(),)]


def test_the_inserts_of_a_part_of_audit_items_alone_and_with_items_of_another_kind_between(
    outbox: Outbox, appends: list[str]
) -> None:
    """The figures of docs/platform/hub-call-inventory/V2.PR5290.md. A part of eight audit items one after the other
    inserts twice: the row that takes the lock, and the seven others together. An item of another kind ends the common
    append of the rows kept before it, so six audit items around two such items insert four times: the row that takes
    the lock, the two before each of the other items, and the last one at the end of the part."""
    _task, session = outbox.session()
    assert outbox.statuses(alert(outbox, 1)) == [(1, "ok", None)]  # the first push creates the device's stream row
    appends.clear()
    items = [alert(outbox, seq) for seq in range(2, 10)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 8
    consecutive = len(appends)
    appends.clear()
    items = [alert(outbox, 10), alert(outbox, 11), alert(outbox, 12), outbox.usage(13, session)]
    items += [alert(outbox, 14), alert(outbox, 15), outbox.usage(16, session), alert(outbox, 17)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 8
    assert (consecutive, len(appends)) == (2, 4)
    assert chain(outbox) == [*range(1, 13), 14, 15, 17]
