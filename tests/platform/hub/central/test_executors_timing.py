"""ADR-1191 for the reads of the central executors (`agent_hub.central.store`): every single execution of `EXECUTORS`
and `EXECUTOR_FACTS`, and every single call of `executors`, stays below the maximum beside a long history of
certificates.

Both statements read every stored certificate, and the hub never deletes one (E-66), so their cost grows with that
history. `CERTIFICATES` certificates of `DEVICES` devices that are no executors stand beside the one valid executor, as
in `tests/platform/hub/images/test_images_timing.py`, whose job reads the newest certificates by a statement of its own
since #3358 and so no longer measures these two.

Each statement runs on a new connection, its first and further executions
(`tests/platform/hub/launcher/timing.py`, `statement_figures`). The seeded table is quieted before the first timed call
(`tests/platform/hub/quiet.py`). The figures are printed (`pytest -s`); those of a test VM are no measurement at the
hub. Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer.
"""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.central import store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.launcher.timing import over, statement_figures, statement_lines
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet

from .test_central import certificate, features, post, root_public

CERTIFICATES, DEVICES = 100_000, 1_000
CALLS = 20
SEED = """
INSERT INTO hub.central_certificate (device_id, seq, sig, created_at)
SELECT md5('certificate' || (n %% %(devices)s))::uuid, n / %(devices)s + 1, decode(repeat('00', 64), 'hex'),
  now() - interval '1 year' + n * interval '1 second'
FROM generate_series(0, %(certificates)s - 1) n
"""


@pytest.fixture
def seeded(desk: Desk) -> tuple[Desk, Actor]:
    """One valid executor and the history of the module docstring, as marked fixture setup: the bulk insert is the
    test's own SQL, not hub work."""
    executor = desk.fleet.platform_device()[0]
    assert post(desk, certificate(desk, executor)).json() == {"stored": True}
    features(desk, executor, store.FEATURES[store.OPERATIONS])
    with statement_budget.fixture_setup("seeded"), desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(SEED, {"certificates": CERTIFICATES, "devices": DEVICES})
    return desk, executor


@pytest.mark.timing
def test_the_reads_of_the_executors_hold_the_bound_beside_a_long_history(
    seeded: tuple[Desk, Actor], migrated_db: HubDatabase
) -> None:
    desk, executor = seeded
    quiet(migrated_db, "hub.central_certificate")

    def connect() -> psycopg.Connection[Any]:
        return psycopg.connect(migrated_db.writer_url)

    measured: dict[str, list[float]] = {}
    for name, statement in (("EXECUTORS", store.EXECUTORS), ("EXECUTOR_FACTS", store.EXECUTOR_FACTS)):
        with connect() as connection:  # the statement passes over the whole history: one row per certified device
            assert len(connection.execute(statement).fetchall()) == DEVICES + 1
        measured[name] = statement_figures(connect, statement, None)
    measured["executors()"] = []
    for _ in range(CALLS):
        with desk.hub.pool.connection() as connection, connection.transaction():
            started = time.perf_counter()
            found = store.executors(connection, root_public())
            measured["executors()"].append(time.perf_counter() - started)
        assert [str(device) for device in found] == [executor.id]
    for line in statement_lines(measured):
        print("ms statement", line)
    slow = {name: values for name, values in over(measured).items() if values}
    assert not slow, slow
