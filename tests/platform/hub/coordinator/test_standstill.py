"""U-HUB-coordinator-standstill (ADR-1417): the led pull requests that stand still by a defect of the hub, counted from
the kept states and written into the hub's textfile (`agent_hub.coordinator.standstill`), on a real PostgreSQL."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.coordinator import machine, standstill, store
from agent_hub.db.pool import transaction
from agent_hub.storage import textfile
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import (
    _checks,
    _now,
    _on,
    _pull,
    _review,
    _session,
    _state,
    _sweep,
)
from tests.platform.hub.operations.support import Ops

NONE = {"silent": 0, "review_late": 0, "light_late": 0}


def _counts(ops: Ops) -> dict[str, int]:
    with transaction(ops.hub.pool) as connection:
        return standstill.measured(connection)


def _keep(ops: Ops, task: str, state: dict[str, Any]) -> None:
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)


def test_the_causes_are_the_words_of_the_audit() -> None:
    assert set(standstill.CAUSES) == set(NONE)
    assert standstill.lines({"review_late": 2})[1:] == [
        "# TYPE agent_hub_coordinator_standstill gauge",
        'agent_hub_coordinator_standstill{cause="silent"} 0',
        'agent_hub_coordinator_standstill{cause="review_late"} 2',
        'agent_hub_coordinator_standstill{cause="light_late"} 0',
    ]


def test_every_kept_pull_request_counts_by_its_cause_while_its_task_is_led(ops: Ops) -> None:
    """The newest pull request of a task and those kept beside it; a named wait counts nothing, and neither does a task
    without a state, one that is closed or one whose mode is off."""
    first, _ = _on(ops)
    second, _ = _on(ops)
    assert _counts(ops) == NONE  # no state yet
    silent = {"step": "observe", "wait_reason": machine.SILENT}
    named = {"step": "observe", "wait_reason": machine.MERGE_UNKNOWN}
    others = {
        "invented-org/invented-core#1": {**named, "late": machine.MERGE_UNKNOWN},
        "invented-org/invented-core#2": {"step": "review_2", "late": machine.LIGHT_MISSING},
        "invented-org/invented-core#3": named,
    }
    _keep(ops, first, {**silent, store.OTHERS: others})
    _keep(ops, second, {**silent, "late": machine.SILENT})  # silent and late: it counts for both
    assert _counts(ops) == {"silent": 2, "review_late": 2, "light_late": 1}
    ops.desk.execute("UPDATE hub.task_mode SET state = 'off' WHERE task_id = %s", second)
    assert _counts(ops) == {"silent": 1, "review_late": 1, "light_late": 1}
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", first)
    assert _counts(ops) == NONE


def test_a_late_start_reaches_the_textfile_and_leaves_it_with_its_end(ops: Ops, tmp_path: Path) -> None:
    """The whole way: the machine calls the start late, the next file says so, and the one after its end does not."""
    lead(ops.desk)
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _checks(ops, repo, "none", built=now, light_missing=True)
    _sweep(ops, now)

    def written() -> list[str]:
        with transaction(ops.hub.pool) as connection:
            text = textfile.write(connection, tmp_path, now.timestamp()).read_text(encoding="utf-8")
        return [line for line in text.splitlines() if line.startswith(standstill.NAME)]

    assert written() == standstill.lines({})[2:]
    after = now + machine.LATE_AFTER + timedelta(minutes=1)
    _checks(ops, repo, "none", built=after, light_missing=True)
    _sweep(ops, after)
    assert _state(ops, task).late == machine.LIGHT_MISSING
    assert written() == standstill.lines({"light_late": 1})[2:]
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", repo)
    _sweep(ops, after + timedelta(minutes=1))
    assert written() == standstill.lines({})[2:]
