"""U-HUB-operations (timing, ADR-1191 sections 2 and 6): the repetition of a registration answers within the maximum
each at a volume like production's (#2220, #2307).

A repeated registration answers its original decision (`agent_hub.operations.register._replay`); for an accepted
`subagent.request` it names the child the registration created (`agent_hub.operations.children.child_of`). Without an
index on the operation of a session every repetition read every row of `hub.session` (119.7 ms beside 300 000
sessions). Now a refused repetition asks for no child at all, and an accepted one reads the partial index
`session_origin_first` of first children (hub migration `20261223174512_session_origin_first`, which replaced
`20261223114939_session_origin_operation`). The volume is
`test_review_child_timing`'s (`estate`: 300 000 sessions among others), an estimate of production's: no production row
was read. Each single call is timed (`_timed`), `statement_budget` fails the test for any statement beyond its budget,
and the plan of the child's lookup is printed (`EXPLAIN ANALYZE`).

The bound is judged only by a measuring run (ADR-3753). That the lookup reads the index of first children is judged in
every test run as well (`test_the_repetition_of_a_registration_finds_its_child_by_the_index_of_first_children`)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.device.features import CAPACITY_MOVE
from agent_hub.operations import children
from tests.platform.hub import statement_budget
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _obeying, _pooled
from tests.platform.hub.models.test_review_child_timing import (  # noqa: F401 - the fixtures of the volume
    BOUND,
    ROOM,
    TRIES,
    bound,
    estate,
)

SUBAGENT = "subagent.request"


def _timed(call: Callable[[], object]) -> list[float]:
    found = []
    for _ in range(TRIES):
        with contracts_after():
            started = time.perf_counter()
            call()
            found.append(time.perf_counter() - started)
    return found


class _Explaining:
    """A connection for `children.child_of` that explains the hub's own statement right before it runs (`plan`)."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.plan = ""

    def execute(self, query: str, params: Any) -> Any:
        rows = self.connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {query}", params).fetchall()
        self.plan = "\n".join(str(row[0]) for row in rows)
        return self.connection.execute(query, params)


def _by_key(plan: str) -> None:
    """The plan probes the index of first children with the operation as its key: an index read whole, with the
    operation in a filter alone, names the same index."""
    assert "session_origin_first" in plan, plan
    assert "Index Cond: (origin_operation_id = " in plan, plan


def _working(keys: Keys) -> tuple[str, str]:
    """A working main session of a task on the scene's device; its task and session."""
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE)
    # room for every child the test registers: without it the later ones wait for a device, and a task with as many
    # live sessions as `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` allows gets no further waiting child
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    return task, session


@pytest.fixture
def scene(request: pytest.FixtureRequest, keys: Keys) -> tuple[str, str]:
    """`_working` beside the volume of `test_review_child_timing`, set up as the fixture's own test data
    (`statement_budget.fixture_setup`; a request of the hub inside stays measured)."""
    request.getfixturevalue("estate")
    with statement_budget.fixture_setup("scene"):
        return _working(keys)


@pytest.mark.timing
def test_the_repetition_of_a_registration_answers_within_the_maximum_at_production_volume(
    keys: Keys, scene: tuple[str, str]
) -> None:
    _task, session = scene
    ops = keys.bill.meter.ops
    figures: dict[str, list[float]] = {}
    refused: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []

    def register(kept: list[dict[str, Any]], **extra: Any) -> None:
        body = {**ops.request(session, SUBAGENT), **extra}
        response = ops.register(body)
        assert response.status_code == 200, response.text
        kept.append(body)
        child = response.json().get("child_session_id")
        if child is not None:
            # the child ends as a finished subagent does (the test's own step, unmeasured): the task keeps fewer
            # sessions that have not ended than the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` (20 by default,
            # #2046), which refuses a child that has to wait for a device beyond it; the repetition names the child
            # all the same (`children.child_of` reads its operation, not its state)
            ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", child)

    for _ in range(TRIES):
        register(refused, child_model="vendor/unknown-model")  # outside the task's pin: refused
        register(accepted)  # an ordinary child of the task
    assert {ops.operation(str(body["operation_id"]))[0] for body in refused} == {"rejected"}
    assert {ops.operation(str(body["operation_id"]))[0] for body in accepted} == {"accepted"}

    def again(bodies: list[dict[str, Any]]) -> Callable[[], None]:
        kept = iter(list(bodies))

        def call() -> None:
            response = ops.register(next(kept))
            assert response.json()["replayed"] is True

        return call

    figures["POST /v1/device/operations repetition of a refused subagent.request"] = _timed(again(refused))
    figures["POST /v1/device/operations repetition of an accepted subagent.request"] = _timed(again(accepted))
    with keys.hub.pool.connection() as connection:
        explaining = _Explaining(connection)
        children.child_of(cast(Any, explaining), UUID(str(accepted[-1]["operation_id"])))
    plan = explaining.plan
    print(
        "".join(
            f"\nADR-1191 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(v * 1000, 1) for v in found]}"
            for name, found in figures.items()
        )
    )
    print(f"\nADR-1191 plan children.child_of:\n{plan}")
    _by_key(plan)
    assert all(max(found) < BOUND for found in figures.values()), figures


def test_the_repetition_of_a_registration_finds_its_child_by_the_index_of_first_children(keys: Keys) -> None:
    """The repetition of an accepted registration names the child the first one created, and its lookup probes the index
    of first children by the operation (`_by_key`), with sequential scans priced out."""
    _task, session = _working(keys)
    ops = keys.bill.meter.ops
    body = ops.request(session, SUBAGENT)
    first = ops.register(body)
    assert first.status_code == 200, first.text
    child = first.json()["child_session_id"]
    assert child is not None
    again = ops.register(body)
    assert again.json()["replayed"] is True
    assert again.json()["child_session_id"] == child
    with keys.hub.pool.connection() as connection:
        connection.execute("SET LOCAL enable_seqscan = off")  # the table of this test is small
        explaining = _Explaining(connection)
        assert children.child_of(cast(Any, explaining), UUID(str(body["operation_id"]))) == UUID(child)
    _by_key(explaining.plan)


def test_a_refused_repetition_reads_no_child(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only an accepted operation has a child: the repetition of a refused registration never asks for one."""
    task, session = _desk(keys).started()
    keys.bill.scene.sessions[session] = (task, _desk(keys).wg)
    ops = keys.bill.meter.ops
    body = {**ops.request(session, SUBAGENT), "child_model": "vendor/unknown-model"}
    assert ops.register(body).status_code == 200
    asked: list[object] = []
    real = children.child_of

    def counted(connection: psycopg.Connection[Any], operation: Any) -> Any:
        asked.append(operation)
        return real(connection, operation)

    monkeypatch.setattr(children, "child_of", counted)
    again = ops.register(body)
    assert again.json()["replayed"] is True
    assert again.json()["state"] != "accepted"
    assert asked == []
