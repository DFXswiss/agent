"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2 and 6) for ADR-1836: a `metrics` item of `SAMPLES` work VM
samples, each naming its purpose, pushed with `POST /v1/device/outbox` against `OTHER_TEST_VMS` rows of `hub.test_vm`;
the whole request and the new statement (the insert into `hub.test_vm`) are measured at the hub, the slowest of `CALLS`
pushes each (`Timer` around the app's whole ASGI stack, ADR-1191 section 2), and printed (`pytest -s`). This route is
open in ADR-1191 section 5 for the size of its body; held to the bound here is what this change adds, the insert.
The whole request is printed for the record beside the same item without a purpose (the request from before).

The same way the session of a work VM sample (ADR-1776, ML-18): the test marked `timing` measures its statements beside
`ATTEMPTS` rows of each placement table; the test of every run holds their answers beside `FEW` and judges no time."""

from __future__ import annotations

import gc
import time
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from agent_hub.http import maximum
from agent_hub.outbox import handlers_metrics
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

SAMPLES, CALLS = 1_000, 10
WORKVMS = 250
"""The work VMs of one item: at most 256 (WORKVM-CAP), so the item's 1,000 samples are 4 rounds of 250 work VMs."""
OTHER_TEST_VMS = 200_000
BOUND_SECONDS = maximum.of_seconds("POST /v1/device/outbox")
UUID = "(substr(md5({0}), 1, 12) || '7' || substr(md5({0}), 14, 3) || '8' || substr(md5({0}), 18, 15))::uuid"
SEED = f"""
INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at, recorded_at)
SELECT 'wvm-' || lpad(to_hex(v), 8, '0'), {UUID.format("'test-' || v")},
  CASE WHEN v %% 2 = 0 THEN 'test_run' ELSE 'ci' END, %(device)s, 8, now(), now()
FROM generate_series(1, %(count)s) v
"""
PURPOSES = ("work", "test_run", "ci")


@pytest.fixture
def seeded(outbox: Outbox, migrated_db: HubDatabase) -> Outbox:
    """`OTHER_TEST_VMS` rows of `hub.test_vm`, quieted; its bulk insert is the test's own SQL, reported with the test
    (`tests/platform/hub/statement_budget.py`)."""
    with statement_budget.fixture_setup("seeded"):
        with outbox.hub.pool.connection() as connection, connection.transaction():
            connection.execute(SEED, {"device": outbox.device.id, "count": OTHER_TEST_VMS})
        quiet(migrated_db, "hub.test_vm", "hub.metric_sample")
    return outbox


@pytest.mark.timing
def test_a_metrics_push_with_purposes_holds_the_bound(seeded: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    outbox = seeded
    _task, session = outbox.session()
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    inserts: list[float] = []
    executemany = psycopg.Cursor.executemany

    def measured(self: psycopg.Cursor[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        begun = time.perf_counter()
        try:
            return executemany(self, query, *args, **kwargs)
        finally:
            if query == handlers_metrics.TEST_VM:
                inserts.append(time.perf_counter() - begun)

    monkeypatch.setattr(psycopg.Cursor, "executemany", measured)
    seq = 0

    def push(named: bool, round_: int) -> None:
        nonlocal seq
        seq += 1
        samples = [
            sample(
                "workvm",
                f"wvm-a{round_:03x}{index % WORKVMS:04x}",
                outbox.now(-(index // WORKVMS)),
                session_id=session,
                cpus=4,
                **({"purpose": PURPOSES[index % WORKVMS % 3]} if named else {}),
            )
            for index in range(SAMPLES)
        ]
        assert outbox.statuses(item(seq, "metrics", {"samples": samples})) == [(seq, "ok", None)]

    figures: dict[str, float] = {}
    for named, name in ((True, "with purposes"), (False, "without purposes (for the record)")):
        push(named, 0 if named else 1)  # warm
        gc.collect()
        timer.seen.clear()
        for round_ in range(CALLS):
            push(named, 2 + round_ + (0 if named else CALLS))
        figures[f"POST /v1/device/outbox {SAMPLES} samples {name}"] = max(timer.seen)
    figures["insert into hub.test_vm"] = max(inserts)
    shown = "; ".join(f"{name}: slowest {seconds * 1000:.1f} ms" for name, seconds in figures.items())
    print(f"ADR-1836 at the hub (test_vm {OTHER_TEST_VMS}): {shown}")
    job_summary(f"`outbox/test_test_vm_timing.py`: {shown}")
    assert figures["insert into hub.test_vm"] < BOUND_SECONDS, figures
    assert outbox.desk.rows("SELECT count(*) FROM hub.test_vm")[0][0] > OTHER_TEST_VMS


ATTEMPTS = 200_000
"""Attempts of placed test runs (`hub.run_placement`, ADR-1776) seeded beside the measured session."""
FEW = 100
"""The attempts of the test of every run: more than one, so a hit that named its session once per row would show."""
SESSION_BEFORE = (
    "SELECT wg_id, device_id, EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.session_id = s.id)"
    " FROM hub.session s WHERE s.id = %s"
)
"""`handlers_metrics.session_of_workvm`'s statement before ADR-1776 gave it the placed runs."""
ATTEMPT_SEED = """
WITH t AS (
  INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at, expires_at,
    retry_at, operation_id, closed_at)
  SELECT %(session)s, lpad(to_hex(v), 16, '0'), %(device)s, 'run', 1, 2048, 15360, now(), now(), now(),
    {op}, now()
  FROM generate_series(1, %(count)s) v RETURNING seq, operation_id
)
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, outcome, created_at, expires_at, accepted_at, started_at, start_nonce, ended_at)
SELECT gen_random_uuid(), t.seq, t.operation_id, %(session)s, %(task)s, %(device)s, %(device)s, 1, 2048, 15360,
  'ended', 'passed', now(), now(), now(), now(), repeat('a', 32), now()
FROM t
""".format(op=UUID.format("'op-' || v"))
PLACEMENT_SEED = """
WITH t AS (
  INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at, expires_at,
    retry_at, closed_at)
  SELECT %(session)s, 'f' || lpad(to_hex(v), 15, '0'), %(device)s, 'work', 1, 2048, 15360, now(), now(), now(), now()
  FROM generate_series(1, %(count)s) v RETURNING seq
)
INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,
  created_at, expires_at, accepted_at, started_at, ended_at)
SELECT gen_random_uuid(), t.seq, %(session)s, %(task)s, %(device)s, %(device)s, 1, 2048, 15360, 'ended', now(), now(),
  now(), now(), now()
FROM t
"""
"""As many ended placements of the session's work VMs (`hub.work_placement`, ML-18)."""


@pytest.fixture
def attempts(outbox: Outbox, migrated_db: HubDatabase) -> str:
    """`ATTEMPTS` ended attempts of one session and as many ended placements of its work VMs, all on the other device,
    quieted; the bulk inserts are the test's own SQL, reported with the test
    (`tests/platform/hub/statement_budget.py`). Answers that session: the probe of a sample this device pushes for it
    finds none in either table, the probe of one the other device pushes finds all of them."""
    other = outbox.scene.other_device
    task, crowd = outbox.session(other)
    with statement_budget.fixture_setup("attempts"):
        with outbox.hub.pool.connection() as connection, connection.transaction():
            for seed in (ATTEMPT_SEED, PLACEMENT_SEED):
                connection.execute(seed, {"session": crowd, "task": task, "device": other.id, "count": ATTEMPTS})
        quiet(migrated_db, "hub.work_start", "hub.run_placement", "hub.work_placement")
    return crowd


@pytest.fixture
def few_attempts(outbox: Outbox) -> tuple[str, str, str]:
    """Two sessions, each in one placement table alone and on a device of its own: `FEW` ended attempts of the first on
    the other device, `FEW` ended placements of the second's work VMs on this one. So each hit needs its own lookup.
    The third has `FEW` rows in both tables on this device: both lookups hit, and it is still one session."""
    here, there = outbox.device, outbox.scene.other_device
    (ran_task, ran), (placed_task, placed) = outbox.session(there), outbox.session(here)
    both_task, both = outbox.session(here)
    both_attempts = ATTEMPT_SEED.replace("'op-'", "'both-op-'")  # an operation starts one run: IDs of its own
    with (
        statement_budget.fixture_setup("few_attempts"),
        outbox.hub.pool.connection() as connection,
        connection.transaction(),
    ):
        for seed, session, task, device in (
            (ATTEMPT_SEED, ran, ran_task, there),
            (PLACEMENT_SEED, placed, placed_task, here),
            (both_attempts, both, both_task, here),
            (PLACEMENT_SEED, both, both_task, here),
        ):
            connection.execute(seed, {"session": session, "task": task, "device": device.id, "count": FEW})
    return ran, placed, both


def _answers(outbox: Outbox, measured: str, times: int) -> dict[str, float]:
    """ADR-1776 and ML-18: a work VM sample's session may be one whose test run or work VM the hub placed on the pushing
    device (`handlers_metrics.session_of_workvm`). Its common path keeps the statement from before, unchanged; only a
    sample that statement would refuse reads `hub.run_placement` and `hub.work_placement` as well (`PLACED_ON`; for a
    whole item `PLACED_MANY`, here with the 1000 sessions a metrics item may name at most). All are measured in turn,
    `times` times each, for the session `measured` with ended rows of each table on the other device (`attempts`): a
    miss as this device asks, a hit as the other one asks. Each answers right, a hit its session once; the slowest call
    of each in seconds."""
    here, there = outbox.device.id, outbox.scene.other_device.id
    # the common path keeps develop's one statement; a sample it would refuse also reads the placements (PLACED_ON)
    assert handlers_metrics.SESSION_OF_WORKVM == SESSION_BEFORE
    many = [measured, *(str(uuid4()) for _ in range(999))]
    one, item_wide = handlers_metrics.PLACED_ON, handlers_metrics.PLACED_MANY
    calls: tuple[tuple[str, str, Any, list[tuple[Any, ...]] | None], ...] = (
        ("before (the common path, unchanged)", SESSION_BEFORE, (measured,), None),
        ("the probe of placements, a miss", one, {"session": measured, "device": here}, []),
        ("the probe of placements, a hit", one, {"session": measured, "device": there}, [(1,)]),
        ("the probe of an item's 1000 sessions, a miss", item_wide, {"sessions": many, "device": here}, []),
        ("the probe of an item's 1000 sessions, a hit", item_wide, {"sessions": many, "device": there}, [(measured,)]),
    )
    slowest = {name: 0.0 for name, *_ in calls}
    with outbox.hub.pool.connection() as connection:
        for _ in range(times):
            for name, query, params, expected in calls:
                begun = time.perf_counter()
                rows = connection.execute(query, params).fetchall()
                slowest[name] = max(slowest[name], time.perf_counter() - begun)
                if expected is not None:
                    assert [(str(row[0]) if query == item_wide else row[0],) for row in rows] == expected, name
            connection.rollback()
    return slowest


def test_the_session_of_a_work_vm_sample_is_found_by_its_placements(
    outbox: Outbox, few_attempts: tuple[str, str, str]
) -> None:
    """Each device finds, each once, the sessions placed on it and not the other's: the one of the test runs alone on
    the other device; on this one that of the work VMs alone and the one placed both ways. Of 1,000 unknown sessions it
    finds none."""
    ran, placed, both = few_attempts
    here, there = outbox.device.id, outbox.scene.other_device.id
    assert handlers_metrics.SESSION_OF_WORKVM == SESSION_BEFORE
    many = [ran, placed, both, *(str(uuid4()) for _ in range(997))]
    unknown = [str(uuid4()) for _ in range(1000)]
    with outbox.hub.pool.connection() as connection:

        def on(session: str, device: str) -> list[tuple[Any, ...]]:
            asked = {"session": session, "device": device}
            rows: list[tuple[Any, ...]] = connection.execute(handlers_metrics.PLACED_ON, asked).fetchall()
            return rows

        def of(sessions: list[str], device: str) -> list[str]:
            asked = {"sessions": sessions, "device": device}
            return sorted(str(row[0]) for row in connection.execute(handlers_metrics.PLACED_MANY, asked).fetchall())

        for device, found, missed in ((there, [ran], [placed, both]), (here, [placed, both], [ran])):
            assert all(on(session, device) == [(1,)] for session in found), found
            assert not any(on(session, device) for session in missed), missed
            assert of(many, device) == sorted(found)
            assert of(unknown, device) == []
            # from the lowest device on, the next entry of the index is the session's own row on another device: a miss
            lowest = "00000000-0000-0000-0000-000000000000"
            assert not any(on(session, lowest) for session in found), found


@pytest.mark.timing
def test_the_session_of_a_work_vm_sample_holds_the_bound_with_placed_runs(outbox: Outbox, attempts: str) -> None:
    slowest = _answers(outbox, attempts, CALLS * 20)
    shown = "; ".join(f"{name} slowest {seconds * 1000:.2f} ms" for name, seconds in slowest.items())
    print(f"ADR-1776 session_of_workvm (run_placement {ATTEMPTS}): {shown}")
    job_summary(f"`outbox/test_test_vm_timing.py` session_of_workvm: {shown}")
    assert all(seconds < BOUND_SECONDS for seconds in slowest.values()), slowest
