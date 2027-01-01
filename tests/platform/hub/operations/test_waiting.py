"""U-HUB-operations-waiting (task 01a2cba7): the hub counts the operations of a device that wait for their start
(`agent_hub.operations.waiting`): a job stores the figures, the device lists show the stored ones (KONZEPT E-101), each
change goes to the open pages (KONZEPT E-105), and the textfile reports them."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit import chain
from agent_hub.crypto.encoding import format_time
from agent_hub.failover import sweep
from agent_hub.operations import jobs, waiting
from agent_hub.outbox import handlers_operation
from agent_hub.sessions.effects import Effects
from agent_hub.storage import textfile
from agent_hub.stream import publish
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.outbox.support import Outbox

NONE = {"count": 0, "oldest_seconds": None, "limit_seconds": 120}


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


@pytest.fixture
def begun(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The seconds until each pass that was set (`waiting._begin_in`)."""
    found: list[float] = []
    monkeypatch.setattr(waiting, "_begin_in", found.append)
    return found


def counted(ops: Ops) -> dict[str, waiting.Waiting]:
    with ops.hub.pool.connection() as connection:
        return waiting.by_device(connection, ops.hub.clock())


def stored(ops: Ops) -> dict[str, Any]:
    return dict(ops.desk.rows("SELECT device_id::text, operations_waiting FROM hub.device_presence"))


def listed(ops: Ops) -> dict[str, Any]:
    rows = ops.scene.reader.browser.get(f"/v1/orgs/{ops.desk.org}/devices").json()["devices"]
    return {row["device_id"]: row["operations_waiting"] for row in rows}


def late(ops: Ops, count: int, oldest: int) -> dict[str, Any]:
    """The stored value of a pass that runs now."""
    return {"count": count, "oldest_seconds": oldest, "limit_seconds": 120, "at": format_time(ops.hub.clock())}


def test_an_operation_counts_beyond_the_limit_until_its_start_is_reported(ops: Ops) -> None:
    session = ops.session()[1]
    first = ops.decide(session)[0]
    ops.hub.clock.advance(60)
    ops.decide(session)
    ops.hub.clock.advance(60)
    assert counted(ops) == {}, "exactly the limit is not more than the limit"
    ops.hub.clock.advance(0.001)
    assert counted(ops) == {ops.device.id: waiting.Waiting(1, 120)}
    ops.hub.clock.advance(60)
    assert counted(ops) == {ops.device.id: waiting.Waiting(2, 180)}
    assert ops.step(first, "executing") == [(1, "ok", None)]
    assert counted(ops) == {ops.device.id: waiting.Waiting(1, 120)}


def test_a_device_whose_clock_runs_ahead_hides_no_operation(ops: Ops) -> None:
    """The time of the request is the device's, up to 120 s ahead of the hub's: only the hub's decision counts, in the
    device lists and in the textfile."""
    session = ops.session()[1]
    body = ops.request(session)
    body["requested_at"] = format_time(ops.hub.clock() + timedelta(seconds=110))
    assert ops.register(body).json() == {"state": "accepted"}
    ops.hub.clock.advance(121)
    assert counted(ops) == {ops.device.id: waiting.Waiting(1, 121)}
    waiting.store(ops.hub)
    assert listed(ops)[ops.device.id] == late(ops, 1, 120)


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
    begun = late(ops, 1, 120)
    assert waiting.store(ops.hub) == 1
    ops.hub.clock.advance(20)
    assert waiting.store(ops.hub) == 0  # the same whole minutes
    assert stored(ops) == {device: begun, other: None}
    ops.step(operation, "executing")
    assert waiting.store(ops.hub) == 1
    assert stored(ops) == {device: {**NONE, "at": format_time(ops.hub.clock())}, other: None}
    assert waiting.store(ops.hub) == 0


def test_a_change_reaches_the_pages_that_show_the_device_and_nobody_else(
    ops: Ops, published: publish.MemoryPublisher
) -> None:
    """KONZEPT E-105: the stored value goes out with its commit, to the organizations of the device and to the people
    who read the platform overview."""
    admin, other = ops.scene.stranger.id, ops.scene.reader.id
    for user, role, revoked in ((admin, "operator", None), (other, "operator", 3)):
        ops.desk.execute(
            "INSERT INTO hub.platform_role (user_id, role, granted_seq, revoked_seq) VALUES (%s, %s, 2, %s)",
            user,
            role,
            revoked,
        )
    operation = ops.decide(ops.session()[1])[0]
    ops.hub.clock.advance(150)
    published.clear()

    def sent() -> list[tuple[str, str, Any]]:
        found = [item for item in published.items() if item.frame == waiting.FRAME]
        published.clear()
        return [(item.audience.kind, str(item.audience.id), dict(item.data)) for item in found]

    waiting.store(ops.hub)
    frame = {"device_id": ops.device.id, "operations_waiting": late(ops, 1, 120)}
    assert sent() == [("org", str(ops.desk.org), frame), ("user", admin, frame)]
    waiting.store(ops.hub)
    assert sent() == []  # nothing changed
    ops.step(operation, "executing")
    published.clear()
    waiting.store(ops.hub)
    ended = {"device_id": ops.device.id, "operations_waiting": {**NONE, "at": format_time(ops.hub.clock())}}
    assert sent() == [("org", str(ops.desk.org), ended), ("user", admin, ended)]


def test_a_reported_start_counts_again_soon_only_when_the_operation_counted(ops: Ops, begun: list[float]) -> None:
    session = ops.session()[1]
    early, over = ops.decide(session)[0], ops.decide(session)[0]
    ops.hub.clock.advance(60)
    ops.step(early, "executing")
    assert begun == []
    ops.hub.clock.advance(100)
    ops.step(over, "executing")
    assert begun == [waiting.GATHER_SECONDS]
    assert ops.step(over, "expired", error_code="timeout") == [(3, "ok", None)]
    assert begun == [waiting.GATHER_SECONDS]


def test_a_start_is_judged_by_the_time_its_push_was_stored(
    ops: Ops, begun: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4842: while the push waits for its turn and its locks the operation passes the limit and a pass
    counts it; judged by the receive time, its start began no pass and the figure stayed too high."""
    operation = ops.decide(ops.session()[1])[0]
    real = chain.append_audit

    def waited(*args: Any, **named: Any) -> Any:
        ops.hub.clock.advance(10)
        return real(*args, **named)

    monkeypatch.setattr(handlers_operation, "append_audit", waited)
    ops.hub.clock.advance(115)
    assert ops.step(operation, "executing") == [(1, "ok", None)]
    assert begun == [waiting.GATHER_SECONDS]


@pytest.mark.parametrize("started", [False, True])
def test_the_end_of_a_failed_devices_operations_counts_again_soon(ops: Ops, begun: list[float], started: bool) -> None:
    """Review 1 of #4842: the hub ends the operations of sessions on a failed device itself, and no report follows."""
    session = ops.session()[1]
    operation = ops.decide(session)[0]
    if started:
        ops.step(operation, "executing")
    ops.hub.clock.advance(150)
    effects = Effects()
    with ops.hub.pool.connection() as connection, connection.transaction():
        sweep.end_operations(connection, [UUID(session)], ops.hub.clock(), effects)
    assert begun == []  # never before the commit
    effects.flush()
    assert begun == ([] if started else [waiting.GATHER_SECONDS])
    assert counted(ops) == {}


def test_an_expiry_counts_again_soon(ops: Ops, begun: list[float]) -> None:
    ops.decide(ops.session()[1])
    ops.hub.clock.advance(jobs.ACCEPTED_LIMIT.total_seconds())
    assert jobs.expire(ops.hub) == 1
    assert begun == [waiting.GATHER_SECONDS]


def test_a_pass_sets_the_moment_the_next_figure_changes(ops: Ops, begun: list[float]) -> None:
    session, margin = ops.session()[1], waiting.MARGIN.total_seconds()
    waiting.store(ops.hub)
    assert begun == []  # nothing waits
    ops.decide(session)
    ops.hub.clock.advance(30)
    waiting.store(ops.hub)
    ops.hub.clock.advance(60)
    ops.decide(session)
    ops.hub.clock.advance(50)  # the first waits 140 s: its next minute is 40 s away, the second counts in 70 s
    waiting.store(ops.hub)
    ops.hub.clock.advance(65)  # the first waits 205 s, the second 115 s
    waiting.store(ops.hub)
    assert begun == pytest.approx([90 + margin, 40 + margin, 5 + margin])


def test_the_passes_set_never_add_up(monkeypatch: pytest.MonkeyPatch) -> None:
    now, running, woken = [100.0], [True], list[float]()

    def wake(name: str, after: float = 0.0) -> bool:
        assert name == waiting.JOB
        woken.append(after)
        return running[0]

    monkeypatch.setattr(waiting, "wake", wake)
    monkeypatch.setattr(waiting, "_set_for", [])
    monkeypatch.setattr(waiting, "_monotonic", lambda: now[0])
    waiting._begin_in(40)
    waiting._begin_in(60)  # a pass comes before
    assert woken == [40]
    for _ in range(50):
        waiting.left()
    assert woken == [40, 0.5]
    now[0] += 0.5
    waiting.left()  # that pass has begun: a report behind it needs the next one
    assert woken == [40, 0.5, 0.5]
    now[0], running[0] = 200.0, False
    waiting.left()
    waiting.left()  # no loop of the job runs here, so none was set
    assert woken == [40, 0.5, 0.5, 0.5, 0.5]


def test_the_job_makes_at_most_two_passes_a_second_whatever_wakes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #4842: operations accepted 50 ms apart pass the limit 50 ms apart, and each set a pass of its own.
    Here every moment wakes the job, also one that an earlier one replaced, as the loop of the jobs does it."""
    now, woken, passes = [0], list[int](), list[int]()
    moments = list(range(1_000, 6_000, 50))  # milliseconds: 100 operations in five seconds

    def wake(_name: str, after: float = 0.0) -> bool:
        woken.append(now[0] + round(after * 1_000))
        return True

    def store(_context: Any) -> int:
        passes.append(now[0])
        coming = [moment for moment in moments if moment > now[0]]
        if coming:
            waiting._begin_in((coming[0] - now[0]) / 1_000)
        return 1

    monkeypatch.setattr(waiting, "wake", wake)
    monkeypatch.setattr(waiting, "store", store)
    monkeypatch.setattr(waiting, "_set_for", [])
    monkeypatch.setattr(waiting, "_began", [])
    monkeypatch.setattr(waiting, "_monotonic", lambda: now[0] / 1_000)
    waiting.run(None)
    while woken:
        now[0] = min(woken)
        woken[:] = [moment for moment in woken if moment > now[0]]
        waiting.run(None)
    assert passes == [0, *range(1_000, 6_001, 500)]  # the last operation is counted too


def test_the_job_leaves_a_row_a_heartbeat_writes_to_a_pass_soon(ops: Ops, begun: list[float]) -> None:
    ops.decide(ops.session()[1])
    ops.hub.clock.advance(150)
    with ops.hub.pool.connection() as heartbeat, heartbeat.transaction():
        heartbeat.execute(
            "UPDATE hub.device_presence SET last_heartbeat_at = %s WHERE device_id = %s",
            (ops.hub.clock(), ops.device.id),
        )
        assert waiting.store(ops.hub) == 0  # it did not wait
    assert begun == [waiting.GATHER_SECONDS]
    assert waiting.store(ops.hub) == 1


def test_the_backlog_is_counted_by_a_job_of_its_own_that_events_wake() -> None:
    [job] = [job for job in jobs.JOBS if job.name == "operations.waiting"]
    assert (job.run, job.interval_seconds, job.wakeable) == (waiting.run, 30, True)
    # a pass sets the moment an operation counts, so one comes between its acceptance and that moment
    assert job.interval_seconds < waiting.WAITING_LIMIT.total_seconds()


def test_the_device_list_shows_the_stored_figures_and_counts_nothing(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    ops.decide(ops.session()[1])
    ops.hub.clock.advance(150)
    device, other = ops.device.id, ops.scene.other_device.id
    assert listed(ops) == {device: NONE, other: NONE}  # no pass of the job yet
    waiting.store(ops.hub)
    wanted = late(ops, 1, 120)

    def refused(*_args: Any) -> None:
        raise AssertionError("a request counted the operations")

    monkeypatch.setattr(waiting, "_rows", refused)
    ops.hub.clock.advance(5)
    assert listed(ops) == {device: wanted, other: NONE}


def test_the_textfile_names_the_waiting_operations(ops: Ops, writer: psycopg.Connection[Any], tmp_path: Path) -> None:
    operation = ops.decide(ops.session()[1])[0]
    decided = ops.desk.rows("SELECT decided_at FROM hub.operation WHERE id = %s", UUID(operation))[0][0]
    device = f'{{device="{ops.device.id}"}}'

    def text(seconds: float) -> str:
        wall = (decided + timedelta(seconds=seconds)).timestamp()
        return textfile.write(writer, tmp_path, wall).read_text(encoding="utf-8")

    assert f"agent_hub_device_operations_waiting{device}" not in text(119)
    found = text(200)
    assert f"\nagent_hub_device_operations_waiting{device} 1\n" in found
    assert f"\nagent_hub_device_operation_wait_seconds{device} 200\n" in found
    ops.step(operation, "executing")
    assert f"agent_hub_device_operations_waiting{device}" not in text(201)
