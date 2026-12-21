"""U-HUB-merging managers (ADR-1191, #1762): a repeat of the end of a merge manager or of its appointment changes
nothing and takes no row lock, so its transaction gets no transaction ID and its commit waits for no flush of the
write-ahead log; the appointment's repeat does not wait for the organization's lock either. Only a first end locks the
row and writes it; a second end that read the row live while the first had not committed waits for the row and then
finds it ended, and a second appointment of the same person that waited for the lock finds the first one live.

On develop 3b01b9cc an end of an ended manager took its row `FOR UPDATE` before it found nothing to change, and a
repeated appointment took the organization's lock first, so it waited for an uncommitted appointment of another
person."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

from agent_hub.merging import managers
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import manage
from tests.platform.hub.tasks.support import audit_rows

WAITING = (
    "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname = pg_catalog.current_database()"
    " AND wait_event_type IN ('Lock', 'Advisory')"
)
XID = "SELECT pg_catalog.pg_current_xact_id_if_assigned()"
HELD = "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND pid = pg_catalog.pg_backend_pid()"
"""The advisory locks the connection's own backend holds (the organization's lock of an appointment among them)."""


def _ended(checkpoints: Checkpoints, manager: str) -> tuple[dict[str, Any], Any]:
    """The end of `manager` by the admin in a transaction of its own, and that transaction's ID when it got one."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    with hub.pool.connection() as connection, connection.transaction():
        answer = managers.end(connection, UUID(scene_.admin.id), UUID(str(scene_.org)), UUID(manager), now=hub.clock())
        [(xid,)] = connection.execute(XID).fetchall()
    return answer, xid


def _appointed(checkpoints: Checkpoints, person: str) -> tuple[dict[str, Any], Any]:
    """The appointment of `person` by the admin in a transaction of its own, and that transaction's ID if any."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    with hub.pool.connection() as connection, connection.transaction():
        answer = managers.appoint(
            connection, UUID(scene_.admin.id), UUID(str(scene_.org)), person=UUID(person), now=hub.clock()
        )
        [(xid,)] = connection.execute(XID).fetchall()
    return answer, xid


def _waits(checkpoints: Checkpoints) -> None:
    """Until a backend of the test's database waits for a lock (at most 10 s)."""
    deadline = time.monotonic() + 10
    while checkpoints.outbox.desk.rows(WAITING) == [(0,)]:
        assert time.monotonic() < deadline, "no request waited for the lock"
        time.sleep(0.02)


def test_a_repeated_appointment_does_not_wait_for_the_organizations_lock(checkpoints: Checkpoints) -> None:
    """A new appointment of another person holds the organization's lock until its commit; the same live manager
    appointed again meanwhile answers at once, with the lock still held and no backend waiting for a lock (on develop it
    took the lock first and waited for that commit)."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    made = manage(checkpoints, scene_.writer.id)
    with hub.pool.connection() as connection, ThreadPoolExecutor(1) as pool, connection.transaction():
        managers.appoint(
            connection, UUID(scene_.admin.id), UUID(str(scene_.org)), person=UUID(scene_.reader.id), now=hub.clock()
        )
        answer, xid = pool.submit(_appointed, checkpoints, scene_.writer.id).result(timeout=5)
        assert checkpoints.outbox.desk.rows(WAITING) == [(0,)]
        [(held,)] = connection.execute(HELD).fetchall()
        assert held >= 1  # the organization's lock is still held by the uncommitted appointment
    assert (answer, xid) == (made, None)


def test_a_repeated_end_or_appointment_takes_no_row_lock(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    made = manage(checkpoints, scene_.writer.id)
    again, xid = _appointed(checkpoints, scene_.writer.id)
    assert (again, xid) == (made, None)
    first, xid = _ended(checkpoints, made["id"])
    assert xid is not None  # the first end writes its row and its audit row
    assert (first["ended_by"], first["ended_at"] is not None) == (scene_.admin.id, True)
    repeated, xid = _ended(checkpoints, made["id"])
    assert (repeated, xid) == (first, None)
    assert len(audit_rows(checkpoints.outbox.desk, managers.AUDIT_END)) == 1


def test_a_second_end_waits_for_the_first_and_finds_it_ended(checkpoints: Checkpoints) -> None:
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    made = manage(checkpoints, scene_.writer.id)
    with hub.pool.connection() as connection, ThreadPoolExecutor(1) as pool:
        with connection.transaction():
            first = managers.end(
                connection, UUID(scene_.admin.id), UUID(str(scene_.org)), UUID(made["id"]), now=hub.clock()
            )
            second = pool.submit(_ended, checkpoints, made["id"])
            _waits(checkpoints)
        answer, _xid = second.result(timeout=10)
    assert answer == first
    assert len(audit_rows(checkpoints.outbox.desk, managers.AUDIT_END)) == 1


def test_a_second_appointment_waits_for_the_first_and_finds_it_live(checkpoints: Checkpoints) -> None:
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    manage(checkpoints)  # the admin's own appointment, so the scene has a manager beside the timed person
    with hub.pool.connection() as connection, ThreadPoolExecutor(1) as pool:
        with connection.transaction():
            first = managers.appoint(
                connection, UUID(scene_.admin.id), UUID(str(scene_.org)), person=UUID(scene_.writer.id), now=hub.clock()
            )
            second = pool.submit(_appointed, checkpoints, scene_.writer.id)
            _waits(checkpoints)
        answer, xid = second.result(timeout=10)
    assert (answer, xid) == (first, None)
    rows = [row for row in audit_rows(checkpoints.outbox.desk, managers.AUDIT_SET) if row[2] == first["id"]]
    assert len(rows) == 1
