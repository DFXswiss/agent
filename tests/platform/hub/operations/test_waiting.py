"""U-HUB-operations-waiting (task 01a2cba7): the hub counts the operations of a device that wait for their start
(`agent_hub.operations.waiting`): a job stores the figures, the device lists show the stored ones (KONZEPT E-101), and
the textfile reports them."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.operations import jobs, waiting
from agent_hub.storage import textfile
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.outbox.support import Outbox

NONE = {"count": 0, "oldest_seconds": None, "limit_seconds": 120}


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


def counted(ops: Ops) -> dict[str, waiting.Waiting]:
    with ops.hub.pool.connection() as connection:
        return waiting.by_device(connection, ops.hub.clock())


def stored(ops: Ops) -> dict[str, Any]:
    return dict(ops.desk.rows("SELECT device_id::text, operations_waiting FROM hub.device_presence"))


def listed(ops: Ops) -> dict[str, Any]:
    rows = ops.scene.reader.browser.get(f"/v1/orgs/{ops.desk.org}/devices").json()["devices"]
    return {row["device_id"]: row["operations_waiting"] for row in rows}


def test_an_operation_counts_from_the_limit_until_its_start_is_reported(ops: Ops) -> None:
    session = ops.session()[1]
    first = ops.decide(session)[0]
    ops.hub.clock.advance(60)
    ops.decide(session)
    ops.hub.clock.advance(59)
    assert counted(ops) == {}
    ops.hub.clock.advance(1)
    assert counted(ops) == {ops.device.id: waiting.Waiting(1, 120)}
    ops.hub.clock.advance(60)
    assert counted(ops) == {ops.device.id: waiting.Waiting(2, 180)}
    assert ops.step(first, "executing") == [(1, "ok", None)]
    assert counted(ops) == {ops.device.id: waiting.Waiting(1, 120)}


def test_an_operation_counts_at_the_executor_it_was_routed_to(ops: Ops) -> None:
    operation = ops.decide(ops.session()[1])[0]
    executor = ops.scene.other_device.id
    ops.desk.execute("UPDATE hub.operation SET executor_id = %s WHERE id = %s", executor, operation)
    ops.hub.clock.advance(300)
    assert counted(ops) == {executor: waiting.Waiting(1, 300)}


def test_the_job_stores_the_backlog_and_its_end_and_writes_nothing_between(ops: Ops) -> None:
    operation = ops.decide(ops.session()[1])[0]
    device, other = ops.device.id, ops.scene.other_device.id
    assert waiting.store(ops.hub) == 0
    ops.hub.clock.advance(150)
    assert waiting.store(ops.hub) == 1
    assert stored(ops) == {device: {"count": 1, "oldest_seconds": 150, "limit_seconds": 120}, other: None}
    assert waiting.store(ops.hub) == 0  # the same figures
    ops.step(operation, "executing")
    assert waiting.store(ops.hub) == 1
    assert stored(ops) == {device: None, other: None}


def test_the_job_leaves_a_row_a_heartbeat_writes_to_its_next_pass(ops: Ops) -> None:
    ops.decide(ops.session()[1])
    ops.hub.clock.advance(150)
    with ops.hub.pool.connection() as heartbeat, heartbeat.transaction():
        heartbeat.execute(
            "UPDATE hub.device_presence SET last_heartbeat_at = %s WHERE device_id = %s",
            (ops.hub.clock(), ops.device.id),
        )
        assert waiting.store(ops.hub) == 0  # it did not wait
    assert waiting.store(ops.hub) == 1


def test_the_backlog_is_counted_by_a_job_of_its_own() -> None:
    [job] = [job for job in jobs.JOBS if job.name == "operations.waiting"]
    assert (job.run, job.interval_seconds) == (waiting.store, 30)


def test_the_device_list_shows_the_stored_figures_and_counts_nothing(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    ops.decide(ops.session()[1])
    ops.hub.clock.advance(150)
    device, other = ops.device.id, ops.scene.other_device.id
    assert listed(ops) == {device: NONE, other: NONE}  # no pass of the job yet
    waiting.store(ops.hub)

    def refused(*_args: Any) -> None:
        raise AssertionError("a request counted the operations")

    monkeypatch.setattr(waiting, "by_device", refused)
    ops.hub.clock.advance(5)
    assert listed(ops) == {device: {"count": 1, "oldest_seconds": 150, "limit_seconds": 120}, other: NONE}


def test_the_textfile_names_the_waiting_operations(ops: Ops, writer: psycopg.Connection[Any], tmp_path: Path) -> None:
    ops.decide(ops.session()[1])
    wall = (ops.hub.clock() + timedelta(seconds=200)).timestamp()
    text = textfile.write(writer, tmp_path, wall).read_text(encoding="utf-8")
    device = f'{{device="{ops.device.id}"}}'
    assert f"\nagent_hub_device_operations_waiting{device} 1\n" in text
    assert f"\nagent_hub_device_operation_wait_seconds{device} 200\n" in text


def test_the_index_of_the_waiting_operations_serves_the_read(ops: Ops) -> None:
    """However many operations ended: the plan names the partial index, not the table."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        rows = connection.execute("EXPLAIN " + waiting.WAITING_SQL, {"since": ops.hub.clock()}).fetchall()
    assert "operation_unstarted" in "\n".join(str(row[0]) for row in rows)
