"""U-HUB-attention (timing, ADR-1191 section 6): what the wait of an agent on an open step runs (ADR-2911 decision 5)
answers within the maximum in every single run at a volume like production's - the refresh that writes the `need` of the
record (`store.refresh`, with its write `store._WRITE_ALL`), the notice of the wait and of the step itself
(`rules.attention_rule`, once as it writes the notice and once as it finds it), and the look whether the record holds
back `task.idle` (`rules._needs_attention`) - beside `OTHERS` attention records and `NOTICES` unread notices of the
same person about other tasks."""

from __future__ import annotations

import time
from collections.abc import Callable
from uuid import UUID

import pytest

from agent_hub.attention.derive import ASSIGNED, OCCASIONS, PROMPT_WAITS
from agent_hub.http import maximum
from agent_hub.notifications import rules
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.attention.test_steps import _RECORDS, _TASKS
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import open_step
from tests.platform.hub.operations.test_person_request import _worker
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
OTHERS = 200_000
"""The attention records of other tasks."""
NOTICES = 100_000
"""The unread `task.attention` notices of the measured person about other tasks: far beyond what one person has."""
NEED = "credit_empty"
_NOTICES = (
    "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
    " SELECT gen_random_uuid(), %(person)s, 'task.attention', %(org)s, %(wg)s, gen_random_uuid(),"
    " 'needs_decision:' || (ARRAY['assigned', 'credit_empty', 'question'])[1 + n %% 3] || ':' || n %% 9,"
    " %(now)s - make_interval(secs => n) FROM generate_series(1, %(rows)s) AS n"
)


@pytest.fixture
def step(situation: Situation, migrated_db: HubDatabase) -> tuple[str, str]:
    """An open step of the task owner and the session of the agent on it that waits for credit, beside the volume
    (written without triggers, as `test_inputs_timing.py` writes its rows)."""
    ops, owner = situation.ops, situation.scene.writer.id
    _asking, session = ops.session()
    task = open_step(ops, session, owner)
    worker = _worker(ops, task)
    for state, reason in (("working", None), ("idle", "budget_exceeded")):
        situation.step(worker, state, reason)
    now = situation.hub.clock()
    records = {"org": new_id(), "wg": new_id(), "owner": new_id(), "other": new_id(), "now": now, "rows": OTHERS}
    notices = {"person": owner, "org": situation.desk.org, "wg": situation.desk.wg, "now": now, "rows": NOTICES}
    with statement_budget.fixture_setup("step"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(_TASKS, records)
        admin.execute(_RECORDS, {**records, "steps": 0})
        admin.execute(_NOTICES, notices)
    quiet(migrated_db, "hub.task", "hub.task_attention", "hub.notification")
    return task, worker


def _slowest(call: Callable[[], object], before: Callable[[], object] | None = None) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile);
    `before` runs ahead of each call, outside the measure."""
    slowest = 0.0
    for _ in range(TRIES):
        if before is not None:
            before()
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


@pytest.mark.timing
def test_the_wait_of_an_agent_on_a_step_is_written_and_told_within_the_bound(
    situation: Situation, step: tuple[str, str]
) -> None:
    task, _worker_session = step
    desk = situation.desk
    record = "SELECT reason, need, seq FROM hub.task_attention WHERE task_id = %s"
    figures: dict[str, float] = {}

    def forget() -> None:
        desk.execute("UPDATE hub.task_attention SET need = NULL WHERE task_id = %s", task)

    def refresh() -> None:
        assert situation.refresh(task, flush=False)

    figures["refresh (writes the need)"] = _slowest(refresh, forget)
    [(reason, need, seq)] = desk.rows(record, task)
    assert (reason, need) == (ASSIGNED[1], NEED)
    clock = situation.hub.clock
    with situation.hub.pool.connection() as connection:
        for told in (NEED, ASSIGNED[1]):
            occasion = rules.Occasion(UUID(task), ASSIGNED[0], told, seq, "idle")

            def write(occasion: rules.Occasion = occasion) -> None:
                with connection.transaction(force_rollback=True):
                    assert len(rules.attention_rule(connection, occasion, clock)) == 1

            def find(occasion: rules.Occasion = occasion) -> None:
                assert rules.attention_rule(connection, occasion, clock) == []

            figures[f"attention_rule {told} (writes the notice)"] = _slowest(write)
            with connection.transaction(force_rollback=True):
                assert len(rules.attention_rule(connection, occasion, clock)) == 1
                figures[f"attention_rule {told} (finds the notice)"] = _slowest(find)
        figures["_needs_attention"] = _slowest(
            lambda: rules._needs_attention(connection, UUID(task), OCCASIONS, {ASSIGNED[1]}, PROMPT_WAITS)
        )
    print("\n".join(f"ADR-1191 {name}: {seconds * 1000:.2f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
