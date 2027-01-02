"""The reads a runner reports through its outbox go through the read windows of ADR-063 section 3
(`agent_hub.outbox.handlers_audit`, `agent_hub.http.readlog`): one row per read key and window, repeats counted in
`audit.repeat` after the push's commit, nothing counted for a push that is rolled back."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.outbox.bodies import RawItem
from agent_hub.outbox.process import process
from tests.platform.hub.outbox.support import Outbox

GET_OPERATION = "read.session.get_operation"
COUNT = {"result_count": 1}


def _rows(outbox: Outbox) -> list[tuple[Any, ...]]:
    return outbox.desk.rows(
        "SELECT seq, action, session_id::text, detail FROM hub.audit WHERE action LIKE 'read.session.%%'"
        " OR (action = 'audit.repeat' AND detail->>'action' LIKE 'read.session.%%') ORDER BY seq"
    )
    # (the device's pushes themselves are `request.write` rows with their own repeats, `agent_hub.http.writelog`)


def _read(outbox: Outbox, seq: int, session: str, action: str = GET_OPERATION) -> Any:
    return outbox.audit(seq, action, COUNT, session_id=session, target_kind="operation", target_id="op-1")


def test_identical_reads_in_one_window_leave_one_row_and_a_count(outbox: Outbox) -> None:
    _task, session = outbox.session()
    for seq in range(1, 11):  # a session that polls one operation: ten pushes within the hour
        assert outbox.statuses(_read(outbox, seq, session)) == [(seq, "ok", None)]
    assert [row[1] for row in _rows(outbox)] == [GET_OPERATION]
    # a different read is its own key: its own row at once
    assert outbox.statuses(_read(outbox, 11, session, "read.session.get_task")) == [(11, "ok", None)]
    outbox.hub.flush_read_log()
    rows = _rows(outbox)
    assert [row[1] for row in rows] == [GET_OPERATION, "read.session.get_task", "audit.repeat"]
    first, _other, repeat = rows
    assert repeat[2] == session
    assert repeat[3] == {"action": GET_OPERATION, "repeats": 9, "first_seq": first[0], "window_s": 3600}


def test_identical_reads_in_one_push_are_counted_too(outbox: Outbox) -> None:
    _task, session = outbox.session()
    items = [_read(outbox, seq, session) for seq in range(1, 4)]
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    outbox.hub.flush_read_log()
    rows = _rows(outbox)
    assert [row[1] for row in rows] == [GET_OPERATION, "audit.repeat"]
    assert rows[1][3]["repeats"] == 2


def test_identical_reads_in_two_parts_of_a_push_are_counted_too(outbox: Outbox) -> None:
    """An event between them ends the part of the first read (`agent_hub.outbox.process`, rule 2)."""
    _task, session = outbox.session()
    items = [_read(outbox, 1, session), outbox.output(2, session), _read(outbox, 3, session)]
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "ok", None), (3, "ok", None)]
    outbox.hub.flush_read_log()
    rows = _rows(outbox)
    assert [row[1] for row in rows] == [GET_OPERATION, "audit.repeat"]
    assert rows[1][3]["repeats"] == 1


def test_a_rolled_back_push_counts_nothing(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, session = outbox.session()
    assert outbox.statuses(_read(outbox, 1, session)) == [(1, "ok", None)]

    def broken(*_args: Any) -> None:
        raise RuntimeError("database gone")

    with monkeypatch.context() as patch:  # the push fails after its handlers ran: it is rolled back
        patch.setattr("agent_hub.outbox.process._audit_rejected", broken)
        assert outbox.push(_read(outbox, 2, session)).status_code >= 500
    assert outbox.position() == 1
    assert [row[1] for row in _rows(outbox)] == [GET_OPERATION]
    # the retry is counted, the rolled-back attempt is not
    assert outbox.statuses(_read(outbox, 2, session)) == [(2, "ok", None)]
    outbox.hub.flush_read_log()
    rows = _rows(outbox)
    assert [row[1] for row in rows] == [GET_OPERATION, "audit.repeat"]
    assert rows[1][3]["repeats"] == 1


def test_without_the_read_log_every_read_is_appended(outbox: Outbox) -> None:
    _task, session = outbox.session()
    hub = outbox.hub
    items = [RawItem.model_validate(_read(outbox, seq, session)) for seq in (1, 2)]
    with hub.pool.connection() as connection, connection.transaction():
        outcome = process(
            connection, UUID(outbox.device.id), items, now=hub.clock(), root_key=hub.config.platform_root_key
        )
    assert outcome.later == []
    assert [row[1] for row in _rows(outbox)] == [GET_OPERATION, GET_OPERATION]
