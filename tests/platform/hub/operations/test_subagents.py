"""U-HUB-operations: `subagent.request` - limits of check H4 (depth, running, total as settings, budget; ADR-088
section 2, R-13.8) and the child session of an accepted request (R-10.6, R-13.2, R-13.5, R-13.7).

The limit tests run with the settings depth 2, 3 running, 10 per task (`settings`); 0 is no limit."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

import pytest

from agent_hub.config import SubagentLimits
from agent_hub.operations import limits, placement
from agent_hub.operations.placement import CHILD_MIB
from agent_hub.scheduler import occupancy
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import frames, hints

SUBAGENT = "subagent.request"
Settings = Callable[..., None]


@pytest.fixture(autouse=True)
def settings(ops: Ops) -> Iterator[Settings]:
    """The hub's subagent settings for the test: depth 2, 10 per task unless changed."""
    state = ops.hub.app.state
    original = state.hub

    def change(**values: int) -> None:
        chosen = {"max_depth": 2, "max_total": 10, **values}
        state.hub = replace(original, config=replace(original.config, subagent_limits=SubagentLimits(**chosen)))

    change()
    yield change
    state.hub = original


def test_a_child_bound_to_its_parents_device_never_waits_for_the_placement_lock(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A work start judged meanwhile holds the placement lock alone (`occupancy`, "Lock order"). The registration holds
    the audit lock and the task's row, and nobody chooses this child's device, so it is answered and booked there at
    once; the next placement counts it."""
    _, session = ops.session()
    monkeypatch.setattr(placement, "_bound", lambda _connection, _task: True)
    with (
        ThreadPoolExecutor(max_workers=1) as asks,
        ops.hub.pool.connection() as judged,
        judged.transaction(),
    ):
        occupancy.lock_alone(judged)
        before = occupancy.counts(judged, [ops.device.id], locked=False)[ops.device.id]
        _operation, answer = asks.submit(ops.decide, session, SUBAGENT, dedupe="sub").result(timeout=3)
        assert ops.desk.rows(
            "SELECT device_id::text, state FROM hub.session WHERE id = %s", answer["child_session_id"]
        ) == [(ops.device.id, "requested")]
    with ops.hub.pool.connection() as later, later.transaction():
        assert occupancy.counts(later, [ops.device.id])[ops.device.id] == before + 1


def _children(ops: Ops, task: str, session: str, states: list[str], depth: int = 1) -> list[str]:
    """Child sessions of `session` in the given states (as earlier accepted requests left them)."""
    created = []
    for state in states:
        child = new_id()
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())",
            child,
            task,
            ops.desk.org,
            ops.desk.wg,
            ops.scene.writer.id,
            ops.device.id,
            session,
            depth,
            state,
        )
        ops.scene.sessions[child] = (task, ops.desk.wg)
        created.append(child)
    return created


def test_accepted_request_creates_the_child_session(ops: Ops, published: MemoryPublisher) -> None:
    task, session = ops.session()
    vm = ops.desk.vm(ops.device, "running")
    ops.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    published.clear()
    operation, answer = ops.decide(session, SUBAGENT, dedupe="sub")
    child = answer["child_session_id"]
    assert answer == {"state": "accepted", "child_session_id": child}
    now = ops.hub.clock()
    assert ops.desk.rows(
        "SELECT task_id::text, org_id::text, wg_id::text, owner_id::text, device_id::text, vm_id,"
        " parent_session_id::text, origin_operation_id::text, depth, state, agent_kind, created_at FROM hub.session"
        " WHERE id = %s",
        child,
    ) == [
        (
            task,
            ops.desk.org,
            ops.desk.wg,
            ops.scene.writer.id,
            ops.device.id,
            vm,
            session,
            operation,
            1,
            "requested",
            "claude-code",
            now,
        )
    ]
    assert ops.desk.rows("SELECT seq, state, reported_by FROM hub.session_transition WHERE session_id = %s", child) == [
        (1, "requested", None)
    ]
    audit = ops.desk.rows(
        "SELECT action, actor_kind, actor_id::text, device_id::text FROM hub.audit WHERE session_id = %s"
        " AND target_kind = 'session'",
        child,
    )
    # the requesting main agent starts its subagent, reported by the device (ADR-095 section 4)
    assert audit == [("session.requested", "main_agent", session, ops.device.id)]
    assert ops.desk.rows("SELECT action FROM hub.audit ORDER BY seq DESC LIMIT 1") == [("session.requested",)]
    assert ops.audit(operation) == []  # a plain acceptance: the one audit row comes with the operation's end
    assert hints(published, ops.device, "session.start") == [{"type": "session.start", "session_id": child}]
    # the main session's own frame follows: what it does is stored with this write for the first time (ADR-4759)
    assert [frame["session"]["session_id"] for frame in frames(published, "session")] == [child, session]
    assert [frame["task_id"] for frame in frames(published, "task")] == [task]
    state = ops.fleet.client(ops.device).get("/v1/device/state")
    assert state.status_code == 200, state.text
    listed = {item["session_id"]: item for item in state.json()["sessions"]}
    assert listed[child]["parent_session_id"] == session
    assert listed[child]["depth"] == 1
    assert listed[child]["state"] == "requested"


def test_grandchild_and_depth_limit(ops: Ops) -> None:
    task, session = ops.session()
    child = ops.decide(session, SUBAGENT)[1]["child_session_id"]
    ops.scene.sessions[child] = (task, ops.desk.wg)
    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", child)
    grandchild = ops.decide(child, SUBAGENT)[1]["child_session_id"]
    assert ops.desk.rows("SELECT depth, parent_session_id::text FROM hub.session WHERE id = %s", grandchild) == [
        (2, child)
    ]
    ops.scene.sessions[grandchild] = (task, ops.desk.wg)
    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", grandchild)
    operation, answer = ops.decide(grandchild, SUBAGENT)
    assert answer == {"state": "denied", "error_code": "limit_exceeded"}
    assert ops.audit(operation)[0][:2] == ("operation.denied", "denied")
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]


def test_no_number_of_running_children(ops: Ops) -> None:
    """ADR-075 addendum 2: how many children run at once is no fixed number; the devices' free resources decide."""
    task, session = ops.session()
    _children(ops, task, session, ["working"] * 6 + ["requested", "stopping"])
    assert ops.decide(session, SUBAGENT)[1]["state"] == "accepted"
    assert ops.decide(session, SUBAGENT)[1]["state"] == "accepted"
    assert ops.decide(session, SUBAGENT)[1] == {"state": "denied", "error_code": "limit_exceeded"}  # total 10


def test_0_is_no_limit(ops: Ops, settings: Settings) -> None:
    task, session = ops.session()
    _children(ops, task, session, ["working"] * 3 + ["stopped"] * 6)
    deep = _children(ops, task, session, ["working"], depth=2)[0]
    assert ops.decide(deep, SUBAGENT)[1] == {"state": "denied", "error_code": "limit_exceeded"}
    settings(max_depth=0, max_total=0)
    grandchild = ops.decide(deep, SUBAGENT)[1]["child_session_id"]
    assert ops.desk.rows("SELECT depth FROM hub.session WHERE id = %s", grandchild) == [(3,)]
    settings(max_depth=0)
    assert ops.decide(session, SUBAGENT)[1] == {"state": "denied", "error_code": "limit_exceeded"}  # total 10
    settings(max_total=0)
    assert ops.decide(session, SUBAGENT)[1]["state"] == "accepted"


def _defaults() -> dict[str, int]:
    """The hub's own defaults of the settings the hub enforces."""
    return {name: value for name, value in vars(SubagentLimits()).items() if name != "max_runtime_seconds"}


def _room(ops: Ops, children: float) -> None:
    """The requesting device reports the free RAM of `children` children; the scene's other device has none."""
    ops.desk.set_capacity(ops.device, {**CAPACITY, "memory_free_mib": int(children * CHILD_MIB)})


def test_the_default_settings_are_generous(ops: Ops, settings: Settings) -> None:
    """The defaults of ADR-088 section 2: depth 5, no limit per task, and any number of running children while a device
    has room for the next one."""
    task, session = ops.session()
    settings(**_defaults())
    _children(ops, task, session, ["working"] * 100 + ["stopped"] * 100)
    deep = _children(ops, task, session, ["working"], depth=4)[0]
    _room(ops, children=200)
    assert ops.decide(deep, SUBAGENT)[1]["state"] == "accepted"  # depth 5, any number of running children
    assert ops.decide(session, SUBAGENT)[1]["state"] == "accepted"
    assert ops.decide(_children(ops, task, session, ["working"], depth=5)[0], SUBAGENT)[1] == {
        "state": "denied",
        "error_code": "limit_exceeded",
    }


def test_without_room_a_child_waits_only_below_the_default_of_20_live_sessions(ops: Ops, settings: Settings) -> None:
    """`AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` (ADR-088 section 2, rule E-92): 20 sessions of a task that have not ended
    while a first child waits. No device has room: with 19 the next child is accepted and waits without a device, which
    makes 20; the request after it is denied. Ended sessions never count."""
    assert SubagentLimits().max_task_live == 20
    task, session = ops.session()
    settings(**_defaults())
    _children(ops, task, session, ["working"] * 18 + ["stopped"] * 100)
    _room(ops, children=0.5)
    child = ops.decide(session, SUBAGENT)[1]
    assert child["state"] == "accepted"
    assert ops.desk.rows("SELECT device_id, state FROM hub.session WHERE id = %s", child["child_session_id"]) == [
        (None, "requested")
    ]
    assert ops.decide(session, SUBAGENT)[1] == {"state": "denied", "error_code": "limit_exceeded"}


def test_total_limit(ops: Ops) -> None:
    task, session = ops.session()
    _children(ops, task, session, ["stopped"] * 8 + ["failed"])
    assert ops.decide(session, SUBAGENT)[1]["state"] == "accepted"
    assert ops.decide(session, SUBAGENT)[1] == {"state": "denied", "error_code": "limit_exceeded"}


def test_limits_are_per_task(ops: Ops) -> None:
    task, session = ops.session()
    _children(ops, task, session, ["working"] * 3)
    _other_task, other = ops.session()
    assert ops.decide(other, SUBAGENT)[1]["state"] == "accepted"


def test_budget_hook(ops: Ops, settings: Settings) -> None:
    task, session = ops.session()
    asked: list[Any] = []

    def refuse(request: limits.BudgetRequest) -> bool:
        asked.append((str(request.org_id), str(request.session_id), request.now))
        return False

    limits.configure(refuse)
    assert ops.decide(session, SUBAGENT, dedupe="b")[1] == {"state": "denied", "error_code": "budget_exceeded"}
    assert asked == [(ops.desk.org, session, ops.hub.clock())]
    assert ops.slot_holder("b") is None
    assert ops.decide(session, "github.comment")[1] == {"state": "accepted"}
    _children(ops, task, session, ["working"] * 10)
    assert ops.decide(session, SUBAGENT)[1] == {"state": "denied", "error_code": "limit_exceeded"}
    assert len(asked) == 1
    limits.configure(lambda _request: True)
    settings(max_total=11)
    assert ops.decide(session, SUBAGENT)[1]["state"] == "accepted"


def test_h4_before_h5(ops: Ops) -> None:
    task, session = ops.session()
    holder, _answer = ops.decide(session, SUBAGENT, dedupe="same")
    _children(ops, task, session, ["working"] * 9)
    assert ops.decide(session, SUBAGENT, dedupe="same")[1] == {"state": "denied", "error_code": "limit_exceeded"}
    assert ops.slot_holder("same") == holder


def test_duplicate_subagent_request_creates_no_child(ops: Ops) -> None:
    _task, session = ops.session()
    original, first = ops.decide(session, SUBAGENT, dedupe="d")
    duplicate, answer = ops.decide(session, SUBAGENT, dedupe="d")
    assert answer == {"state": "duplicate", "duplicate_of": original, "original": {"state": "accepted"}}
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", duplicate) == [(0,)]
    assert "child_session_id" in first


def test_repeated_accepted_request_answers_the_same_child(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, SUBAGENT)
    first = ops.register(body).json()
    again = ops.register(body).json()
    assert again == {**first, "replayed": True}
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE parent_session_id = %s", session) == [(1,)]
    contracts_registry().validate("api/device-operations.response.json", again)


@pytest.mark.parametrize("state", ["stopped", "failed"])
def test_ended_child_cannot_request(ops: Ops, state: str) -> None:
    task, session = ops.session()
    (child,) = _children(ops, task, session, [state])
    assert ops.decide(child, SUBAGENT)[1] == {"state": "denied", "error_code": "rights_denied"}


@pytest.mark.parametrize("op_type", ["subagent.instruct", "subagent.stop"])
def test_follow_up_and_stop_have_no_check_of_their_own(ops: Ops, op_type: str) -> None:
    # ADR-088 section 1: the hub cannot read the target; it checks nothing beyond H1/H2 and creates no child, also
    # when every subagent limit is reached and from a child session
    task, session = ops.session()
    (child,) = _children(ops, task, session, ["working"] * 3)[:1]
    operation, answer = ops.decide(session, op_type, dedupe="k")
    assert answer == {"state": "accepted"}
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]
    assert ops.decide(child, op_type)[1] == {"state": "accepted"}
