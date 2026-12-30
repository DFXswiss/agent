"""U-HUB-coordinator (timing, ADR-1191, ADR-1417 addendum "The hand-back"): the statements the hand-back adds to the
sweep's decision of a task - the task's newest main session (`store.newest_main`), the open pull requests it takes part
in (`store._INVOLVED`), the pull requests the machine drives for it (`store._DRIVEN`) and the reason of one place
(`store._WHY` narrowed) - and the whole decision (`store.step`) each stay below the maximum in every one of `CALLS`
calls, beside `INVOLVEMENT` involvement rows of another task and `LINKS` task links of other tasks in the repository, on
a real PostgreSQL."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.coordinator import machine, store, turns
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.modes import device_state
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import _now, _on, _session
from tests.platform.hub.coordinator.test_coordinator_timing import BOUND_S, CALLS, LINKS, _timed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

INVOLVEMENT = 200_000
"""Involvement rows of another task (`hub.pr_involvement`), each its own place."""
PLACES = 10
"""Places of the measured task; every second one names a read core pull request of another task (`not_tied`), the
others none (`not_named`)."""
REPO = "invented-org/invented-hand-back"
_TAG = "substr(md5(%s || n) || md5('x' || n), 1, 42) || 'A'"
"""A tag of the shape the table checks (43 characters, base64url) from the series' number."""
_SEALED = "substr(repeat(md5('s' || n), 12), 1, 378) || 'A'"


def _seed(ops: Ops, owner: psycopg.Connection[Any], task: str) -> str:
    """The volume (module docstring) and the measured task's `PLACES` places; the repository's row."""
    repo = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
        REPO,
    )
    other, _other_session = ops.session()
    others_tag, own_tag = _TAG % "'o'", _TAG % "'p'"
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        f" SELECT gen_random_uuid(), %s, 1, {others_tag}, %s, gen_random_uuid(), 'pushed', {_SEALED}, now(), now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.wg, other, INVOLVEMENT),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        f" SELECT (substr(md5('i' || n), 1, 12) || '7' || substr(md5('i' || n), 14, 3) || '8'"
        f" || substr(md5('i' || n), 18, 15))::uuid, %s, 1, {own_tag}, %s, gen_random_uuid(), 'pushed',"
        f" {_SEALED}, now() - interval '1 hour', now() - interval '1 hour' FROM generate_series(1, %s) n",
        (ops.desk.wg, task, PLACES),
    )
    # every second place names a read core pull request of another task in the clear (its row's task link)
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT i.id, %s, %s, 100 + n, %s, i.id, 'pushed', 'operation', i.at FROM generate_series(2, %s, 2) n"
        " JOIN hub.pr_involvement i ON i.id = (substr(md5('i' || n), 1, 12) || '7' || substr(md5('i' || n), 14, 3)"
        " || '8' || substr(md5('i' || n), 18, 15))::uuid",
        (ops.desk.org, repo, task, PLACES),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, 100 + n, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature',"
        " lpad(to_hex(n), 40, '0'), now(), now(), 'draft', true, false, false, now(), 'reconcile'"
        " FROM generate_series(2, %s, 2) n",
        (ops.desk.org, repo, PLACES),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, LINKS),
    )
    [(rows,)] = ops.desk.rows("SELECT count(*) FROM hub.pr_involvement")
    assert rows >= INVOLVEMENT + PLACES  # the volume is there before the measurement
    return repo


@pytest.mark.timing
def test_the_hand_back_decision_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Each statement of the hand-back and the whole decision, written (the state cleared outside the timer before
    each call: every place is decided afresh, one hand-back is kept, `_one_job`) and a later pass in which that job
    waits and every other place is decided again without a write."""
    task, session = _on(ops)
    _session(ops, session, "idle")
    repo = _seed(ops, owner, task)
    tables = ("pr_involvement", "core_pull_task", "core_repo", "core_pull", "task_mode", "pr_link")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    pool, task_id, repo_id, now = ops.hub.pool, UUID(task), UUID(repo), _now(ops)

    def newest() -> None:
        with transaction(pool) as connection:
            assert store.newest_main(connection, task_id) is not None

    def places() -> None:
        with transaction(pool) as connection:
            assert len(store.involved(connection, task_id)) == PLACES

    def driven() -> None:
        with transaction(pool) as connection:
            assert connection.execute(store._DRIVEN, (task_id,)).fetchall() == []

    def reason() -> None:
        with transaction(pool) as connection:
            assert store.start_reason_of(connection, task_id, (repo_id, 102))[0] == "not_tied"

    def decision() -> None:
        with transaction(pool) as connection:
            assert store.step(connection, task_id, now, None) is not None

    def later() -> None:
        with transaction(pool) as connection:
            assert store.step(connection, task_id, now, None) is None  # the kept job waits: nothing new is written

    def cleared() -> None:
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = NULL WHERE task_id = %s", task)

    def kept() -> None:
        return None

    _timed(
        (
            ("newest_main", newest, kept),
            ("involved (_INVOLVED)", places, kept),
            ("_DRIVEN", driven, kept),
            ("start_reason_of (one place, _WHY narrowed)", reason, kept),
            (f"step ({PLACES} places, hand-backs written)", decision, cleared),
        )
    )
    [(value,)] = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)
    assert len(value[store.OTHERS]) == 1  # one job of the task at a time: the other places wait
    _timed(((f"step ({PLACES} places, a later pass)", later, kept),))


@pytest.mark.timing
def test_the_hand_back_ordered_again_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """While the hub leads (ADR-3398): the pull requests whose hand-back ends (`store._DRIVABLE`), and the decision that
    orders a hand-back again for a place whose link the hub keeps, written in every one of `CALLS` calls."""
    task, session = _on(ops)
    _session(ops, session, "idle")
    _seed(ops, owner, task)
    # the links of the places no row names: the hub learns their end, so their hand-backs come again
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) SELECT i.wg_id, i.epoch, i.tag,"
        " i.task_id, i.session_id, i.at FROM hub.pr_involvement i WHERE i.task_id = %s"
        " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.id = i.id)",
        (task,),
    )
    tables = ("pr_involvement", "core_pull_task", "core_repo", "core_pull", "task_mode", "pr_link", "operation")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    # past the wait of a job nobody works on, but below `machine.CHECKS_WAIT`, so the reads of the task's work run too
    lead(ops.desk)  # the hub leads the pull requests of the workgroup: the hand-backs it orders again
    pool, task_id, before = ops.hub.pool, UUID(task), _now(ops)
    now, on = before + timedelta(hours=3), feature_switches.without()
    with transaction(pool) as connection:
        open_places = [place for place in store.involved(connection, task_id) if place.watched and not place.core]
    assert len(open_places) == PLACES // 2
    others: dict[str, Any] = {}
    for place in open_places:
        order = machine.Order(
            id=UUID(uuid7()),
            kind=machine.HAND_BACK,
            head="",
            at=before,
            reason=store.NOT_NAMED,
            involved=place.rows,
            leads=True,
            delivered_at=before,
        )
        state = machine.State(step=machine.HANDED_BACK, since=before, order=order, start_reason=store.NOT_NAMED)
        others[place.key] = state.json(before)

    def drivable() -> None:
        with transaction(pool) as connection:
            assert connection.execute(store._DRIVABLE, (task_id,)).fetchall() == []

    def again() -> None:
        with transaction(pool) as connection:
            assert store.step(connection, task_id, now, on) is not None

    def restored() -> None:
        ops.desk.execute(
            "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb({store.OTHERS: others}), task
        )

    def kept() -> None:
        return None

    named = f"step ({len(others)} hand-backs due again)"
    _timed((("_DRIVABLE", drivable, kept), (named, again, restored)))
    [(value,)] = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)
    given = [machine.State.of(item) for item in value[store.OTHERS].values()]
    assert sum(state.waiting for state in given) == 1  # one job of the task at a time


TASKS = 100
"""Tasks in the mode with a session on the measured device (the turn rules' timing test): each keeps a hand-back, and
every second one has an open pull request the machine drives."""


@pytest.mark.timing
def test_the_turn_rules_of_the_device_state_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 5 of #2144: the statement of the section `task_modes` of `GET /v1/device/state` (`device_state.MODES`),
    which now reads for each task in the mode whether it gets the turn rules of a task without the mode
    (`store.normal_turns`), and the whole route, each below the maximum in every one of `CALLS` calls, with `TASKS`
    tasks in the mode on the device beside the volume of `_seed` (`INVOLVEMENT` involvement rows, `LINKS` links)."""
    measured, session = _on(ops)
    _session(ops, session, "idle")
    repo = _seed(ops, owner, measured)
    tasks = [measured] + [_on(ops)[0] for _ in range(TASKS - 1)]
    driven = tasks[::2]
    for index, task in enumerate(tasks):
        handed = {store.OTHERS: {store.hand_key(1, f"{index:042d}A"): {"step": "handed_back"}}}
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(handed), task)
    for number, task in enumerate(driven, start=5000):
        owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
            " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s,"
            " %s, %s, %s, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(), 'draft',"
            " true, false, false, now(), 'reconcile')",
            (str(uuid7()), ops.desk.org, repo, number, f"{number:040x}"),
        )
        owner.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
            " VALUES (%s, %s, %s, %s, %s, 'title', now())",
            (str(uuid7()), ops.desk.org, repo, number, task),
        )
    tables = ("pr_involvement", "core_pull_task", "core_repo", "core_pull", "task_mode", "session")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    pool, device, client = ops.hub.pool, ops.device.id, ops.fleet.client(ops.device)
    expected = {task: task not in driven for task in tasks}

    def statement() -> None:
        with transaction(pool) as connection:
            rows = connection.execute(device_state.MODES, (turns.MODE, device, [ops.desk.wg])).fetchall()
        assert {str(row[0]): row[7] for row in rows if row[1] == turns.MODE} == expected

    def route() -> None:
        response = client.get("/v1/device/state")
        assert response.status_code == 200
        found = response.json()["task_modes"]["tasks"]
        assert sum(entry[0]["turns"] is None for entry in found.values()) == TASKS - len(driven)

    def kept() -> None:
        return None

    _timed((("device_state.MODES (turn rules)", statement, kept),))
    # the route at the hub (ADR-1191 section 2, `HubTime`): from the request handed to the application to the last byte
    # of its answer, every one of `CALLS` calls, the first, cold one included; the test client's check of the answer
    # against its contract runs after the hub sent it, on the first call as before, outside the measure (release
    # suites run 51277376431: measured in the client, the first call took 190.0 ms, about 70 ms of it that check)
    stack = ops.hub.app.middleware_stack
    assert stack is not None  # built by the requests of the scene
    hub_time = HubTime(stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", hub_time)
    for _ in range(CALLS):
        route()
    spent = sorted(hub_time.seconds)
    assert len(spent) == CALLS
    print(f"\nGET /v1/device/state at the hub: median {spent[CALLS // 2] * 1000:.1f} ms, max {spent[-1] * 1000:.1f} ms,"
          f" cold {hub_time.seconds[0] * 1000:.1f} ms over {CALLS} calls")  # fmt: skip
    assert spent[-1] < BOUND_S, f"GET /v1/device/state took {spent[-1] * 1000:.1f} ms at the hub"
