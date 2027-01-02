"""ADR-1191: a part of a push with events, measurements and reports takes the audit lock before its first item that
may need it (`agent_hub.outbox.process`, rule 2a, `PushContext.before_report`), and runs its measurements ahead of it
(`_measure_first`).

The lock is one for the whole hub. Taken before the first item of the part, it was held while every measurement of the
part ran - a part of a busy device holds a dozen `job_memory` items -, although those write rows of the pushing device
alone. The order of the locks stays: the audit lock before the rows of the reports and before the scope heads."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.audit.chain import WAIT_AUDIT_LOCK
from agent_hub.http import timing
from agent_hub.outbox import handlers_job_memory
from agent_hub.outbox.base import SESSION_FACTS
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.outbox.test_job_memory import job

ROUTE = "/v1/device/outbox"
LOCK, MEMORY, FACTS, AUDIT, HEADS = "lock", "job_memory", "session", "audit", "heads"


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The audit lock, the `job_memory` rows, the sessions the measurements read, the appends to the audit chain and
    the scope heads of the pushes, in the order of their statements."""
    found: list[str] = []
    done = timing.statement_done
    named = {
        timing.shape_of(WAIT_AUDIT_LOCK).digest: LOCK,
        timing.shape_of(handlers_job_memory.INSERT).digest: MEMORY,
        timing.shape_of(SESSION_FACTS).digest: FACTS,
    }

    def measured(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is None or owner.route != ROUTE or options.get("fixed") is not None or options.get("command"):
            return
        shape = timing.shape_of(query)
        if shape.digest in named:
            found.append(named[shape.digest])
        elif shape.text.upper().startswith("INSERT INTO HUB.AUDIT"):
            found.append(AUDIT)
        elif "hub.scope_head" in shape.text and "FOR UPDATE" in shape.text.upper():
            found.append(HEADS)

    monkeypatch.setattr(timing, "statement_done", measured)
    return found


def memory(origin_seq: int, session: str) -> Any:
    return item(origin_seq, "job_memory", job(session, job_id=f"j-{origin_seq:012x}"))


def alert(outbox: Outbox, origin_seq: int) -> Any:
    return outbox.audit(origin_seq, "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device")


def test_the_measurements_of_a_part_run_before_the_audit_lock(outbox: Outbox, order: list[str]) -> None:
    _task, session = outbox.session()
    assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]  # the device's stream row
    order.clear()
    items = [outbox.output(2, session), *[memory(seq, session) for seq in (3, 4, 5)], alert(outbox, 6)]
    items += [memory(7, session), outbox.output(8, session)]
    assert outbox.statuses(*items) == [(seq, "ok", None) for seq in range(2, 9)]
    kept = [name for name in order if name not in (HEADS, FACTS)]
    # one part: every measurement, also the one behind the report, then the lock for the report and its row
    assert kept[:5] == [MEMORY, MEMORY, MEMORY, MEMORY, LOCK], order
    assert kept.index(AUDIT) > kept.index(LOCK)
    assert kept.count(MEMORY) == 4
    assert outbox.position() == 8
    assert outbox.desk.rows("SELECT count(*) FROM hub.job_memory") == [(4,)]


def test_the_usage_behind_a_report_is_handled_before_the_audit_lock(outbox: Outbox, order: list[str]) -> None:
    """Its handlers run ahead of the lock; the counters of the part are written together at its end."""
    _task, session = outbox.session()
    assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]
    order.clear()
    items = [outbox.output(2, session), alert(outbox, 3), outbox.usage(4, session), outbox.usage(5, session)]
    assert outbox.statuses(*items, outbox.output(6, session)) == [(seq, "ok", None) for seq in range(2, 7)]
    assert [name for name in order if name != HEADS][:4] == [FACTS, FACTS, LOCK, AUDIT], order
    rows = "SELECT requests FROM hub.usage_counter WHERE session_id = %s"
    assert outbox.desk.rows(rows, session) == [(3,)]


def test_a_measurement_behind_a_transition_of_its_session_keeps_its_place(outbox: Outbox, order: list[str]) -> None:
    """The transition may change the row the measurement reads (`session_facts`); one of another session passes it."""
    (_task, session), (_other_task, other) = outbox.session(), outbox.session()
    assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]
    order.clear()
    items = [outbox.output(2, session), outbox.transition(3, session, "idle"), memory(4, session)]
    items += [memory(5, other), outbox.output(6, session)]
    assert outbox.statuses(*items) == [(seq, "ok", None) for seq in range(2, 7)]
    kept = [name for name in order if name in (MEMORY, LOCK)]
    assert kept[:2] == [MEMORY, LOCK], order
    assert kept.count(MEMORY) == 2
    assert outbox.desk.rows("SELECT session_id::text FROM hub.job_memory ORDER BY 1") == [
        (one,) for one in sorted([session, other])
    ]


def test_usage_behind_a_transition_is_booked_to_the_model_the_transition_reported(outbox: Outbox) -> None:
    _task, session = outbox.session()
    assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]
    rested = outbox.transition(3, session, "idle", model_access="platform", model_id="deepseek-v4-pro")
    items = [outbox.output(2, session), rested, outbox.usage(4, session), outbox.output(5, session)]
    assert outbox.statuses(*items) == [(seq, "ok", None) for seq in range(2, 6)]
    rows = "SELECT model_id, requests FROM hub.usage_model_counter WHERE session_id = %s"
    assert outbox.desk.rows(rows, session) == [("deepseek-v4-pro", 1)]


def test_a_refused_measurement_behind_a_report_is_rejected_alone_in_its_place(outbox: Outbox) -> None:
    """Run ahead of the lock it ends the run of the part, and the next one takes the items in their order."""
    _task, session = outbox.session()
    assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]
    unknown = new_id()
    items = [outbox.output(2, session), alert(outbox, 3), outbox.usage(4, unknown), outbox.usage(5, session)]
    assert outbox.statuses(*items) == [
        (2, "ok", None),
        (3, "ok", None),
        (4, "rejected", "not_found"),
        (5, "ok", None),
    ]
    assert outbox.position() == 5
    rows = "SELECT requests FROM hub.usage_counter WHERE session_id = %s"
    assert outbox.desk.rows(rows, session) == [(2,)]
