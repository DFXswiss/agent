"""U-HUB-contexts (ADR-1191 V17, ADR-063 section 1): a report of the conflict watch that audits nothing records the
first row of its window in its own transaction, so its answer waits for one durable commit, and for no other writer of
the audit log: while the audit lock is held, the row waits for its place (`agent_hub.audit.readwait`).

Red on the old state: the request pipeline wrote that row in a second transaction with a commit of its own, and waited
for the lock before it.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AuditRow, StoredAudit, try_append_audits, verify_chain
from agent_hub.audit.readwait import Waiting
from agent_hub.http import writelog
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import TARGET, answer, item, report, scene
from tests.platform.hub.core.test_read_log_wait import audit_lock_held

pytestmark = without_auto_fix


def rows(checkpoints: Checkpoints) -> list[tuple[str, int, bool]]:
    """`(action, seq, written by the transaction that stored the link's state)` of the rows of the route's reports."""
    found = checkpoints.outbox.desk.rows(
        "SELECT a.action, a.seq, a.xmin = w.xmin FROM hub.audit a CROSS JOIN hub.pr_link_watch w"
        " WHERE a.detail->>'route' = %s ORDER BY a.seq",
        TARGET,
    )
    return [(str(action), int(seq), bool(same)) for action, seq, same in found]


def waiting(checkpoints: Checkpoints) -> list[tuple[str, bool, bool]]:
    """`(action, in the chain, written by the transaction that stored the link's state)` of the rows of the route's
    reports that were stored to wait for their place."""
    found = checkpoints.outbox.desk.rows(
        "SELECT q.action, q.chained_seq IS NOT NULL, q.xmin = w.xmin FROM hub.audit_read_wait q"
        " CROSS JOIN hub.pr_link_watch w WHERE q.detail->>'route' = %s ORDER BY q.id",
        TARGET,
    )
    return [(str(action), bool(chained), bool(same)) for action, chained, same in found]


def repeats(checkpoints: Checkpoints) -> list[tuple[int, int]]:
    """`(first_seq, repeats)` of the counted repeats of the route's reports, after the end of every window."""
    checkpoints.outbox.hub.flush_read_log()
    found = checkpoints.outbox.desk.rows(
        "SELECT (r.detail->>'first_seq')::bigint, (r.detail->>'repeats')::int FROM hub.audit r"
        " JOIN hub.audit f ON f.seq = (r.detail->>'first_seq')::bigint"
        " WHERE r.action = 'audit.repeat' AND f.detail->>'route' = %s ORDER BY r.seq",
        TARGET,
    )
    return [(int(first), int(count)) for first, count in found]


def test_the_first_report_of_a_window_writes_its_row_in_its_own_transaction(checkpoints: Checkpoints) -> None:
    scene(checkpoints)
    assert report(checkpoints, item("clean")) == (200, {"items": [answer()]})
    [(action, first, same)] = rows(checkpoints)
    assert (action, same) == ("request.write", True)
    # the pipeline finds the window by the same key: the next reports write no row and are counted
    for _ in range(2):
        assert report(checkpoints, item("clean"))[0] == 200
    assert [row[:2] for row in rows(checkpoints)] == [("request.write", first)]
    assert repeats(checkpoints) == [(first, 2)]
    # the window ended with that count: the next report is a first one again
    assert report(checkpoints, item("clean"))[0] == 200
    assert [(row[0], row[2]) for row in rows(checkpoints)] == [("request.write", False), ("request.write", True)]
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert verify_chain(connection).ok


def test_a_report_with_a_row_of_its_own_writes_no_second_one(checkpoints: Checkpoints) -> None:
    _task, session = scene(checkpoints)
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    assert rows(checkpoints) == []
    assert checkpoints.outbox.desk.rows("SELECT count(*) > 0 FROM hub.audit WHERE action = 'pr.conflict'") == [(True,)]


def test_while_the_audit_lock_is_held_the_answer_does_not_wait_and_the_row_does(checkpoints: Checkpoints) -> None:
    """Another writer holds the lock during two whole reports: both are answered, the first one's row is committed with
    what it stored, and the second one is counted. Once the lock is free the sweep appends the row and the count."""
    scene(checkpoints)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(checkpoints.outbox.hub.pool):
        # a regression waits for the lock here: `result` fails after 10 s
        assert worker.submit(report, checkpoints, item("clean")).result(timeout=10) == (200, {"items": [answer()]})
        assert waiting(checkpoints) == [("request.write", False, True)]
        assert worker.submit(report, checkpoints, item("clean")).result(timeout=10)[0] == 200
        assert [row[:2] for row in waiting(checkpoints)] == [("request.write", False)]
        assert rows(checkpoints) == []
    counted = repeats(checkpoints)
    [(action, first, _same)] = rows(checkpoints)
    assert (action, counted) == ("request.write", [(first, 1)])
    assert [row[:2] for row in waiting(checkpoints)] == [("request.write", True)]
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert verify_chain(connection).ok


def test_two_first_reports_at_once_are_both_recorded(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both found no open window before either records its row: each leaves a row of its own, none is lost or counted
    twice, and the chain holds."""
    scene(checkpoints)
    together = threading.Barrier(2, timeout=20)

    def meet(connection: psycopg.Connection[Any], wanted: Sequence[AuditRow]) -> list[StoredAudit] | None:
        together.wait()
        return try_append_audits(connection, wanted)

    monkeypatch.setattr(writelog, "try_append_audits", meet)
    unknown = [item("clean", tag=letter * 42 + "A") for letter in "BC"]  # links nobody made: no row lock in common
    with ThreadPoolExecutor(max_workers=2) as pool:
        found = list(pool.map(lambda one: report(checkpoints, one)[0], unknown))
    assert found == [200, 200]
    assert repeats(checkpoints) == []
    stored = checkpoints.outbox.desk.rows("SELECT action FROM hub.audit WHERE detail->>'route' = %s", TARGET)
    assert stored == [("request.write",), ("request.write",)]
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert verify_chain(connection).ok


@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_a_report_that_is_rolled_back_leaves_neither_row_nor_window(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """Whether its row was appended or stored to wait: only the refusal is recorded."""
    scene(checkpoints)
    append = writelog.append_first
    kinds: list[type] = []

    def broken(*args: Any) -> StoredAudit | Waiting | None:
        kinds.append(type(append(*args)))
        raise RuntimeError("the transaction fails after its last statement")

    lock = audit_lock_held(checkpoints.outbox.hub.pool) if held else nullcontext()
    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as worker, lock:
        patch.setattr(writelog, "append_first", broken)
        assert worker.submit(report, checkpoints, item("clean")).result(timeout=10)[0] == 503
    assert kinds == [Waiting if held else StoredAudit]
    assert repeats(checkpoints) == []
    stored = checkpoints.outbox.desk.rows(
        "SELECT action FROM hub.audit WHERE detail->>'route' = %s ORDER BY seq", TARGET
    )
    assert stored == [("request.refused",)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.pr_link_watch") == [(0,)]
    # nothing was counted for it: the next report is the first one of its window
    assert report(checkpoints, item("clean"))[0] == 200
    assert [(row[0], row[2]) for row in rows(checkpoints)] == [("request.refused", False), ("request.write", True)]
