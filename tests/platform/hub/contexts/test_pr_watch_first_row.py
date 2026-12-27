"""U-HUB-contexts (ADR-1191 V17, ADR-063 section 1): a report of the conflict watch that audits nothing writes the first
row of its window in its own transaction, so its answer waits for one durable commit.

Red on the old state: the request pipeline wrote that row in a second transaction with a commit of its own.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import (
    AUDIT_LOCK,
    WAIT_AUDIT_LOCK,
    AuditRow,
    StoredAudit,
    try_append_audits,
    verify_chain,
)
from agent_hub.http import writelog
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import TARGET, answer, item, report, scene

pytestmark = without_auto_fix


def rows(checkpoints: Checkpoints) -> list[tuple[str, int, bool]]:
    """`(action, seq, written by the transaction that stored the link's state)` of the rows of the route's reports."""
    found = checkpoints.outbox.desk.rows(
        "SELECT a.action, a.seq, a.xmin = w.xmin FROM hub.audit a CROSS JOIN hub.pr_link_watch w"
        " WHERE a.detail->>'route' = %s ORDER BY a.seq",
        TARGET,
    )
    return [(str(action), int(seq), bool(same)) for action, seq, same in found]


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


def test_while_the_audit_lock_is_held_the_pipeline_writes_the_row(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer holds the lock at the end of the report: the report commits without waiting for it, and its row
    follows in the pipeline's transaction before the answer, in the same window."""
    scene(checkpoints)
    answers: list[list[StoredAudit] | None] = []

    def held(connection: psycopg.Connection[Any], wanted: Sequence[AuditRow]) -> list[StoredAudit] | None:
        with checkpoints.outbox.hub.pool.connection() as other, other.transaction():
            other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            answers.append(try_append_audits(connection, wanted))
            return answers[-1]

    monkeypatch.setattr(writelog, "try_append_audits", held)
    assert report(checkpoints, item("clean"))[0] == 200
    [(action, first, same)] = rows(checkpoints)
    assert (action, same) == ("request.write", False)
    assert report(checkpoints, item("clean"))[0] == 200
    assert answers == [None]  # the second report found the window of the first one and tried nothing
    assert repeats(checkpoints) == [(first, 1)]


def test_two_first_reports_at_once_are_both_recorded(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both find no open window before either appends: each is recorded, by a row of its own or by a count in the
    window of the other one, and the chain holds."""
    scene(checkpoints)
    append, together = writelog.append_first, threading.Barrier(2, timeout=20)

    def meet(*args: Any) -> StoredAudit | None:
        together.wait()
        return append(*args)

    monkeypatch.setattr(writelog, "append_first", meet)
    unknown = [item("clean", tag=letter * 42 + "A") for letter in "BC"]  # links nobody made: no row lock in common
    with ThreadPoolExecutor(max_workers=2) as pool:
        found = list(pool.map(lambda one: report(checkpoints, one)[0], unknown))
    assert found == [200, 200]
    counted = sum(count for _first, count in repeats(checkpoints))
    [(written,)] = checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.audit WHERE action = 'request.write' AND detail->>'route' = %s", TARGET
    )
    assert written + counted == 2
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert verify_chain(connection).ok


def test_a_report_that_is_rolled_back_leaves_neither_row_nor_window(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene(checkpoints)
    append = writelog.append_first

    def broken(*args: Any) -> StoredAudit | None:
        assert append(*args) is not None
        raise RuntimeError("the transaction fails after its last statement")

    with monkeypatch.context() as patch:
        patch.setattr(writelog, "append_first", broken)
        assert report(checkpoints, item("clean"))[0] == 503
    stored = checkpoints.outbox.desk.rows(
        "SELECT action FROM hub.audit WHERE detail->>'route' = %s ORDER BY seq", TARGET
    )
    assert stored == [("request.refused",)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.pr_link_watch") == [(0,)]
    # nothing was counted for it: the next report is the first one of its window
    assert report(checkpoints, item("clean"))[0] == 200
    assert [(row[0], row[2]) for row in rows(checkpoints)] == [("request.refused", False), ("request.write", True)]
