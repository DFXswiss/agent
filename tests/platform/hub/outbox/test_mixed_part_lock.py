"""ADR-1191: a part of a push with events, measurements and reports takes the audit lock before its first item that
may need it (`agent_hub.outbox.process`, rule 2a, `PushContext.before_report`).

The lock is one for the whole hub. Taken before the first item of the part, it was held while every measurement of the
part ran - a part of a busy device holds a dozen `job_memory` items -, although those write rows of the pushing device
alone. The order of the locks stays: the audit lock before the rows of the reports and before the scope heads."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.audit.chain import WAIT_AUDIT_LOCK
from agent_hub.http import timing
from agent_hub.outbox import handlers_job_memory
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.outbox.test_job_memory import job

ROUTE = "/v1/device/outbox"
LOCK, MEMORY, AUDIT, HEADS = "lock", "job_memory", "audit", "heads"


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The audit lock, the `job_memory` rows, the appends to the audit chain and the scope heads of the pushes, in the
    order of their statements."""
    found: list[str] = []
    done = timing.statement_done
    named = {timing.shape_of(WAIT_AUDIT_LOCK).digest: LOCK, timing.shape_of(handlers_job_memory.INSERT).digest: MEMORY}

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


def test_the_measurements_ahead_of_the_first_report_run_before_the_audit_lock(outbox: Outbox, order: list[str]) -> None:
    _task, session = outbox.session()
    assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]  # the device's stream row
    order.clear()
    items = [outbox.output(2, session), *[memory(seq, session) for seq in (3, 4, 5)], alert(outbox, 6)]
    items += [memory(7, session), outbox.output(8, session)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 7
    kept = [name for name in order if name != HEADS]
    # one part: the three measurements, then the lock for the report, its row, and what follows the report behind it
    assert kept[:4] == [MEMORY, MEMORY, MEMORY, LOCK], order
    assert kept.index(AUDIT) > kept.index(LOCK)
    assert kept.count(MEMORY) == 4
    assert outbox.position() == 8
    assert outbox.desk.rows("SELECT count(*) FROM hub.job_memory") == [(4,)]


def test_a_report_ahead_of_the_measurements_still_takes_the_lock_first(outbox: Outbox, order: list[str]) -> None:
    _task, session = outbox.session()
    assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]
    order.clear()
    items = [outbox.output(2, session), alert(outbox, 3), memory(4, session), outbox.output(5, session)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 4
    kept = [name for name in order if name != HEADS]
    assert kept[0] == LOCK, order
    assert kept.index(MEMORY) > kept.index(AUDIT)
