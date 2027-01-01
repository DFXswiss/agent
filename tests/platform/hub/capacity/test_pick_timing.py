"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 1, 3 and 6; ML-15 of ADR-2020): `room.pick`, the pick of a
move's target under the audit lock (`agent_hub.capacity.rebalance`, `agent_hub.sessions.prompts.moved_to`), while many
moves book its candidates: every single statement within the maximum, and a number of statements per pick that does not
grow with the number of candidates or of the moves booking them.

The estate is the one of `test_work_start_timing.py` (`_seeded`: 300 devices online with a fresh load score, 100,000
tasks, 520,000 sessions, a million closed tickets, the waiting ones, the recent grants, the VM history), with the switch
`central_images` off and on (`central_images`, ML-05). The moved task is the one of the first idle main session on the
scene's device; its plan (`room.plan`, made before the measurement as the job makes it before the lock) names every
other device of the estate. `MOVES_PER_DEVICE` stopped sessions of other tasks per candidate hold an open release mark
whose target is that candidate (`_BOOKED_SPREAD`), each booking `MOVE_NEED_MIB`: together they leave no candidate room,
so every pick weighs every candidate and answers None.

The pick runs on the served hub's pools (`hub_pool`, `open_served_pool`, as `agent_hub.app` opens them) after the
preparation the served hub makes at its start (`agent_hub.device.rehearsal.prepare`), as
`tests/platform/hub/sessions/test_device_state_timing.py` does; a job borrows from the general lane. Two scenes, `TRIES`
picks each, every pick in its own transaction under the audit lock and owned by the job as the job runner owns it
(`timing.attributed`, the hub's own statement figures, `agent_hub.http.timing`):

- `few`: the plan cut to its first `FEW` candidates, booked by `FEW * MOVES_PER_DEVICE` moves;
- `many`: the whole plan, booked by every mark of the scene.

Asserted: no statement of the job over the maximum; every pick ran the same number of statements in both scenes; the
bookings were read once per pick for every ranked candidate in one batch (`room.booked_many`) and never device by
device (`room.booked_mib`); every pick answered None. Printed: every figure, the statements of each scene and the time
of each pick. Before #2651 the pick read `room.booked_mib` per candidate, one round of `need_mib` statements per moving
task booked there; the runner host inventory names this scene as an open to-do of #2651 (ML-15).
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Iterator
from typing import Any

import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import room
from agent_hub.db.pool import HubPool, open_served_pool, transaction
from agent_hub.device import rehearsal
from agent_hub.http import maximum, timing
from agent_hub.sessions.taskstate import TaskRow
from tests.platform.hub.capacity.test_work_start_timing import _counted_bookings, _seeded
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every statement within the maximum, each single one."""
TRIES = 20
FEW = 3
"""The candidates of the plan of the scene `few`."""
MANY = 100
"""At least this many candidates in the plan of the scene `many` (the estate's devices but the scene's)."""
MOVES_PER_DEVICE = 5
MOVE_NEED_MIB = 250_000
"""The need each mark books (`release_need_mib`): `MOVES_PER_DEVICE` of them, 1,250,000 MiB, exceed the 1,000,000 MiB
every device of the estate has free (`test_work_start_timing.ROOMY`)."""
JOB = "capacity.rebalance"
OWNER = f"job {JOB}"
TASK_ROW = "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"
_BOOKED_SPREAD = """
UPDATE hub.session s SET release_target = d.a[1 + b.r %% cardinality(d.a)], release_requested_at = %(now)s,
  release_closed_at = NULL, release_need_mib = %(need)s, release_cut = false
FROM (SELECT x.id, row_number() OVER (ORDER BY x.id) AS r FROM hub.session x
    WHERE x.state = 'stopped' AND x.device_id <> %(caller)s
      AND NOT EXISTS (SELECT 1 FROM hub.session m WHERE m.task_id = x.task_id AND m.device_id = %(caller)s)
    ORDER BY x.id LIMIT %(count)s) b,
  (SELECT array_agg(id ORDER BY id) AS a FROM hub.device WHERE id <> %(caller)s) d
WHERE s.id = b.id
"""
"""`MOVES_PER_DEVICE` open release marks on every device but the scene's, of tasks without a session there (a mark on
the moved task would book its own need, which the pick leaves out)."""


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[HubPool]:
    """The served hub's pools as `agent_hub.app` opens them (`open_served_pool`), not the smaller pool of the other hub
    tests: the job borrows from the general lane, all of its connections open and warmed."""
    pool = open_served_pool(parse_connection_string(migrated_db.writer_url))
    try:
        yield pool
    finally:
        pool.close()


def _ran() -> dict[str, tuple[int, int, float]]:
    """Per statement shape of the job: how many ran, how many over the maximum and the slowest, from the hub's own
    timing."""
    return {
        f"{item.shape.digest} {item.shape.text}": (item.count, item.over, item.largest)
        for item in timing.TIMINGS.snapshot().statements
        if item.owner == OWNER
    }


def _since(before: dict[str, tuple[int, int, float]]) -> dict[str, tuple[int, int, float]]:
    """The statements of the job since `before` (`_ran`): their runs and runs over the maximum since then, the
    slowest."""
    found = {}
    for shape, (count, over, largest) in _ran().items():
        earlier = before.get(shape, (0, 0, 0.0))
        found[shape] = (count - earlier[0], over - earlier[1], largest)
    return found


def _total() -> int:
    return sum(count for count, _, _ in _ran().values())


def _plan(desk: Desk, pool: HubPool, session: str) -> room.Plan:
    """The move plan of the session's task off the scene's device, made before the lock (`room.plan`)."""
    now = desk.hub.clock()
    with pool.connection() as connection:
        task = desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0]
        found = connection.execute(TASK_ROW, (task,)).fetchone()
        assert found is not None
        source = room.device(connection, desk.scene.device.id, now)
        return room.plan(connection, TaskRow(*found), source, now, desk.hub.config.device_online_seconds)


def _picks(desk: Desk, pool: HubPool, plan: room.Plan) -> tuple[list[int], list[float], list[Any]]:
    """`TRIES` picks of `plan`, each in its own transaction under the audit lock, owned by the job: the statements
    and the seconds of each pick, and its answers."""
    counts, seconds, answers = [], [], []
    for _ in range(TRIES):
        with timing.attributed(JOB), transaction(pool) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            before = _total()
            begun = time.perf_counter()
            answers.append(room.pick(connection, plan, desk.hub.clock()))
            seconds.append(time.perf_counter() - begun)
            counts.append(_total() - before)
    return counts, seconds, answers


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_a_pick_weighs_many_booked_candidates_in_statements_that_do_not_grow_and_each_within_the_maximum(
    world: World,
    migrated_db: HubDatabase,
    hub_pool: HubPool,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    mains = _seeded(desk, migrated_db)
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    central_images.seed(migrated_db)  # ML-05: switched on, the pick reads the live image builds' RAM again
    values = {
        "now": hub.clock(),
        "caller": desk.scene.device.id,
        "need": MOVE_NEED_MIB,
        "count": MOVES_PER_DEVICE * (desk.rows("SELECT count(*) FROM hub.device")[0][0] - 1),
    }
    with seeding(hub.pool) as connection:  # the test's own unmeasured step, off the hub's timed pool
        marked = connection.execute(_BOOKED_SPREAD, values).rowcount
        connection.execute("ANALYZE hub.session")
    assert marked == values["count"], marked
    whole = _plan(desk, hub_pool, mains[0])
    assert len(whole.candidates) >= MANY, len(whole.candidates)
    plans = {
        "few": dataclasses.replace(whole, candidates=whole.candidates[:FEW], judged=whole.judged[:FEW]),
        "many": whole,
    }
    prepared = rehearsal.prepare(hub_pool, hub.config, hub.clock)  # the start of the served hub (module docstring)
    reads = _counted_bookings(monkeypatch)
    lines = [f"the start: {prepared}", f"{marked} open release marks, {MOVES_PER_DEVICE} on every candidate"]
    figures: dict[str, tuple[list[int], list[float], list[Any]]] = {}
    for name, plan in plans.items():
        before = _ran()
        figures[name] = _picks(desk, hub_pool, plan)
        counts, seconds, _answers = figures[name]
        ran = _since(before)
        lines.append(
            f"{name}: {len(plan.candidates)} candidates, statements per pick {sorted(set(counts))}, slowest pick"
            f" {max(seconds) * 1000:.1f} ms, every pick ms {[round(value * 1000, 1) for value in seconds]}"
        )
        lines.extend(
            f"{name} statement: {count} runs, {over} over the maximum, slowest {largest * 1000:.1f} ms: {shape[:160]}"
            for shape, (count, over, largest) in sorted(ran.items(), key=lambda item: -item[1][2])
            if count
        )
    statements = [item for item in found.snapshot().statements if item.owner == OWNER]
    over = sum(item.over for item in statements)
    slowest = max(item.largest for item in statements)
    lines.append(f"the job: {over} statements over the maximum, slowest {slowest * 1000:.1f} ms")
    print("\n".join(lines))
    # the bookings of every ranked candidate in one batch per pick, never device by device
    assert reads == [FEW] * TRIES + [len(whole.candidates)] * TRIES, lines
    assert all(answer is None for _counts, _seconds, answers in figures.values() for answer in answers), lines
    # the statements of a pick do not grow with its candidates or with the moves booking them
    assert set(figures["few"][0]) == set(figures["many"][0]), lines
    assert len(set(figures["many"][0])) == 1, lines
    assert over == 0, lines
    assert slowest <= BOUND, lines
    central_images.check()  # switch on: one `IMAGE_BUILDS` and one `IMAGE_MEMORY_SQL` per pick; off: none
