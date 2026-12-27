"""U-HUB-costs-openers (ADR-1010 section 3): the locks of the job `costs.openers` (`agent_hub.costs.openers`).

- it only tries the global audit lock: while another transaction holds it, a pass tries again a bounded number of times,
  ends, and a later pass enters what it left;
- a pass with nothing to enter never asks for that lock;
- under the lock it checks the task's row again.

That it enters the right openers, passes over a task another transaction holds and changes no answer is
`test_costs_read.test_the_openers_entered_later_change_no_answer`; that its write comes after the audit lock in the
source is `contexts/test_row_locks.py`; how long it holds the lock is
`test_lists_openers_timing.test_the_job_of_the_openers_holds_the_audit_lock_briefly`.
"""

from __future__ import annotations

import logging
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.costs import openers
from agent_hub.db.pool import transaction
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.support import Costs

RETRY, PAUSE = openers.RETRY_PAUSE_SECONDS, openers.PAUSE_SECONDS


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


@pytest.fixture
def opened(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Three tasks `reader` opened, stored without their opener; the job looks at one task per step."""
    monkeypatch.setattr(openers, "ROWS", 1)
    tasks = [costs.session()[0] for _ in range(3)]
    for task in tasks:
        costs.meta(task, costs.scene.reader.id)
    return sorted(tasks)


def _entered(costs: Costs) -> list[str]:
    return [row[0] for row in costs.rows("SELECT id::text FROM hub.task WHERE opener_id IS NOT NULL ORDER BY id")]


def test_a_held_audit_lock_ends_the_pass_and_loses_no_task(
    costs: Costs,
    opened: list[str],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The retries are those of the whole pass: the first step uses them up, the others try once."""
    monkeypatch.setattr(openers, "RETRIES", 4)
    slept: list[float] = []
    with migrated_db.admin(autocommit=False) as other, caplog.at_level(logging.INFO, logger="agent_hub.costs"):
        other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        assert openers.run(costs.hub.app.state.hub, sleep=slept.append) == 0
    assert slept == [RETRY] * 4 + [PAUSE] * 3
    assert caplog.text.count(f"metric {openers.METRIC}") == 3
    assert _entered(costs) == []
    assert openers.run(costs.hub.app.state.hub, sleep=lambda _seconds: None) == 3
    assert _entered(costs) == opened


def test_a_step_is_tried_again_once_the_audit_lock_is_free(
    costs: Costs, opened: list[str], migrated_db: HubDatabase
) -> None:
    slept: list[float] = []
    with migrated_db.admin(autocommit=False) as other:
        other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            if len(slept) == 2:
                other.rollback()

        assert openers.run(costs.hub.app.state.hub, sleep=sleep) == 3
    assert slept == [RETRY] * 2 + [PAUSE] * 3
    assert _entered(costs) == opened


def test_a_pass_with_nothing_to_enter_never_asks_for_the_audit_lock(
    costs: Costs, opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tasks that have their opener, a captured one and one without a `task.meta`."""
    assert openers.run(costs.hub.app.state.hub, sleep=lambda _seconds: None) == 3
    captured, session = costs.session()
    costs.meta(captured, costs.scene.reader.id)
    costs.captured(captured, session)
    costs.session()
    asked: list[object] = []
    monkeypatch.setattr(openers, "try_audit_lock", asked.append)
    slept: list[float] = []
    assert openers.run(costs.hub.app.state.hub, sleep=slept.append) == 0
    assert (asked, slept) == ([], [])
    assert _entered(costs) == opened


def test_the_write_checks_the_row_again(costs: Costs, opened: list[str]) -> None:
    """Between the read and the write one task got its opener and another one was captured: neither is written."""
    writer, reader = costs.scene.writer.id, costs.scene.reader.id
    kept, captured, free = opened
    costs.execute("UPDATE hub.task SET opener_id = %s WHERE id = %s", writer, kept)
    session = costs.rows("SELECT id::text FROM hub.session WHERE task_id = %s", captured)[0][0]
    costs.captured(captured, session)
    with transaction(costs.hub.pool) as connection:
        assert openers.enter(connection, {UUID(task): UUID(reader) for task in opened}) == 1
    stored = dict(costs.rows("SELECT id::text, opener_id::text FROM hub.task WHERE id = ANY(%s::uuid[])", opened))
    assert stored == {kept: writer, captured: None, free: reader}
