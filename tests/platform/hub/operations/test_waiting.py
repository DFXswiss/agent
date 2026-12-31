"""U-HUB-operations-waiting (task 01a2cba7): the hub counts the operations of a device that wait for their start
(`agent_hub.operations.waiting`), in the device lists and in its textfile."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.operations import waiting
from agent_hub.storage import textfile
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.outbox.support import Outbox


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


def counted(ops: Ops, devices: list[str] | None = None) -> dict[str, waiting.Waiting]:
    with ops.hub.pool.connection() as connection:
        return waiting.by_device(connection, ops.hub.clock(), devices)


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
    assert counted(ops, [ops.device.id]) == {}
    assert counted(ops, [executor, ops.device.id]) == {executor: waiting.Waiting(1, 300)}
    assert counted(ops, []) == {}


def test_the_device_list_shows_the_waiting_operations(ops: Ops) -> None:
    ops.decide(ops.session()[1])
    ops.hub.clock.advance(150)
    rows = ops.scene.reader.browser.get(f"/v1/orgs/{ops.desk.org}/devices").json()["devices"]
    shown = {row["device_id"]: row["operations_waiting"] for row in rows}
    assert shown[ops.device.id] == {"count": 1, "oldest_seconds": 150, "limit_seconds": 120}
    assert shown[ops.scene.other_device.id] == {"count": 0, "oldest_seconds": None, "limit_seconds": 120}


def test_the_textfile_names_the_waiting_operations(ops: Ops, writer: psycopg.Connection[Any], tmp_path: Path) -> None:
    ops.decide(ops.session()[1])
    wall = (ops.hub.clock() + timedelta(seconds=200)).timestamp()
    text = textfile.write(writer, tmp_path, wall).read_text(encoding="utf-8")
    device = f'{{device="{ops.device.id}"}}'
    assert f"\nagent_hub_device_operations_waiting{device} 1\n" in text
    assert f"\nagent_hub_device_operation_wait_seconds{device} 200\n" in text


def test_the_index_of_the_waiting_operations_serves_the_read(ops: Ops) -> None:
    """However many operations ended: the plan names the partial index, not the table."""
    query = "EXPLAIN " + waiting.WAITING_SQL.format(devices="true")
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        rows = connection.execute(query, {"since": ops.hub.clock()}).fetchall()
    assert "operation_unstarted" in "\n".join(str(row[0]) for row in rows)
