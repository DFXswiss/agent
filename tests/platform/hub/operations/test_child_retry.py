"""U-HUB-operations (the owner's order of 2026-12-15): a subagent a device refused for lack of capacity gets a next
attempt on another device, and its parent's device learns of it (`agent_hub.sessions.child_retry`).

The scene has two org devices assigned to the workgroup: `device` (the parent's) and `other_device`. A child starts on
its parent's device (`_child`: the parent's device has room for it, so the placement of ADR-1284 keeps it there) and
that device refuses it `capacity_exhausted`. Every device state and hint is checked against the contracts by the test
clients.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.agents.combinations import CODEX, RUNTIME_FEATURES
from agent_hub.device.features import MODEL_ACCESS_ORDER, SUBAGENT_RETRY, SUBAGENT_RETRY_REASONS
from agent_hub.operations import children, placement, remote
from agent_hub.scheduler import jobs, load, settings
from agent_hub.sessions import child_retry, recovery
from agent_hub.sessions.child_retry import RECONCILE_HINT as RECONCILE
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import item
from tests.platform.hub.tasks.support import hints

SUBAGENT = "subagent.request"
BUDGET = 65536


def _room(ops: Ops, device: Actor, children: float) -> None:
    """The device reports the free RAM of `children` children (`agent_hub.operations.placement.CHILD_MIB` each)."""
    ops.desk.set_capacity(
        device,
        {**CAPACITY, "vm_memory_budget_mib": BUDGET, "memory_free_mib": int(children * placement.CHILD_MIB)},
    )


def _announce(ops: Ops, *devices: Actor) -> None:
    for device in devices:
        ops.desk.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", SUBAGENT_RETRY, device.id
        )


def _child(ops: Ops) -> tuple[str, str, str, str]:
    """A task with a working parent on `device` and its child there: task, parent, request, child. The parent's device
    has room for the child, so the placement keeps it there (ADR-1284, `agent_hub.operations.placement.device_for`)."""
    _room(ops, ops.device, 2)
    task, parent = ops.session()
    ops.occupy(ops.scene.other_device, 2)  # the parent's device is the less occupied (ADR-1452)
    operation, answer = ops.decide(parent, SUBAGENT)
    child = str(answer["child_session_id"])
    ops.scene.sessions[child] = (task, ops.desk.wg)
    return task, parent, operation, child


def _refuse(ops: Ops, child: str, device: Actor | None = None) -> None:
    ops.desk.walk(child, "vm_assigning", device=device)
    ops.desk.transition(child, "failed", "capacity_exhausted", device=device)


def _attempts(ops: Ops, first: str) -> list[tuple[str, str, str | None, str | None, Any]]:
    """`(session, state, device, first transition reason, not_before)` of the attempts of the chain of `first`."""
    return [
        (str(row[0]), row[1], None if row[2] is None else str(row[2]), row[3], row[4])
        for row in ops.desk.rows(
            "SELECT s.id, s.state, s.device_id, (SELECT t.reason FROM hub.session_transition t"
            " WHERE t.session_id = s.id AND t.seq = 1), s.not_before FROM hub.session s WHERE s.retry_of = %s"
            " ORDER BY s.created_at, s.id",
            first,
        )
    ]


def _reconciles(published: MemoryPublisher, device: Actor | None = None) -> list[dict[str, Any]]:
    """The `reconcile` hints sent (to `device`), checked against their contract. `hints` of the tasks suites keeps only
    the hints of its `HINT_SCHEMAS` (`session.start`, `session.control`, `prompt`), never `reconcile`."""
    found = []
    for entry in published.items():
        if entry.audience.kind == "device" and entry.frame == RECONCILE:
            frame = {"type": entry.frame, **entry.data}
            contracts_registry().validate("ws/device/reconcile.json", frame)
            if device is None or str(entry.audience.id) == device.id:
                found.append(frame)
    return found


def _state(ops: Ops, device: Actor) -> dict[str, Any]:
    response = ops.fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_a_refused_child_gets_an_attempt_on_another_device(ops: Ops, published: MemoryPublisher) -> None:
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, parent, operation, child = _child(ops)
    published.clear()
    _refuse(ops, child)
    found = _attempts(ops, child)
    assert [(state, device, reason, hold) for _id, state, device, reason, hold in found] == [
        ("requested", other.id, "capacity_exhausted", None)
    ]
    attempt = found[0][0]
    assert ops.desk.rows(
        "SELECT parent_session_id::text, origin_operation_id::text, depth FROM hub.session WHERE id = %s", attempt
    ) == [(parent, operation, 1)]
    # the request is the attempt's first instruction, routed through the hub (ADR-631 section 7)
    assert ops.desk.rows("SELECT session_id::text FROM hub.child_prompt WHERE operation_id = %s", operation) == [
        (attempt,)
    ]
    assert hints(published, other, "session.start") == [{"type": "session.start", "session_id": attempt}]
    assert _reconciles(published, ops.device) != []
    # the parent's device sees the attempt with the chain and the request
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert (listed[attempt]["retry_of"], listed[attempt]["operation_id"]) == (child, operation)
    assert listed[attempt]["parent_session_id"] == parent
    assert _state(ops, ops.device)["refused_children"] == [{"session_id": child, "attempt_id": attempt}]
    # the attempt's device starts it as a child of a parent elsewhere, naming the first child of the chain
    placed = {item["session_id"]: item for item in _state(ops, other)["sessions"]}
    assert placed[attempt]["parent_elsewhere"] is True
    assert placed[attempt]["retry_of"] == child
    assert [entry["operation_id"] for entry in placed[attempt]["child_prompts"]] == [operation]
    # the refused child stays failed with its reason; the audit names the hub's attempt with its reason
    assert ops.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [
        ("failed", "capacity_exhausted")
    ]
    assert ops.desk.rows(
        "SELECT actor_kind, detail->>'reason' FROM hub.audit WHERE action = 'session.requested' AND session_id = %s",
        attempt,
    ) == [("hub", "capacity_exhausted")]


def test_a_repeated_registration_names_the_first_child_never_its_attempt(ops: Ops) -> None:
    """The repetition of the accepted `subagent.request` answers the child it created, the session its parent holds,
    although the next attempt carries the same `origin_operation_id` (`agent_hub.operations.children.child_of`,
    #2220)."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _room(ops, ops.device, 2)
    task, parent = ops.session()
    ops.occupy(other, 2)
    body = ops.request(parent, SUBAGENT)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    child = str(response.json()["child_session_id"])
    ops.scene.sessions[child] = (task, ops.desk.wg)
    _refuse(ops, child)
    operation = str(body["operation_id"])
    attempt = _attempts(ops, child)[0][0]
    assert ops.desk.rows("SELECT origin_operation_id::text FROM hub.session WHERE id = %s", attempt) == [(operation,)]
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert again.json()["child_session_id"] == child
    # independent of the rows' order: once the first child names another operation, only the attempt carries this one,
    # and `child_of` still answers no attempt (a lookup without `retry_of IS NULL` would answer it)
    elsewhere = uuid4()
    ops.desk.execute("UPDATE hub.session SET origin_operation_id = %s WHERE id = %s", elsewhere, child)
    with ops.hub.pool.connection() as connection:
        assert children.child_of(connection, UUID(operation)) is None
        assert str(children.child_of(connection, elsewhere)) == child


def test_an_older_runner_keeps_the_refusal_as_the_childs_end(ops: Ops) -> None:
    other = ops.scene.other_device
    _announce(ops, other)  # only the parent's device decides
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    assert _attempts(ops, child) == []
    found = _state(ops, ops.device)
    assert "retry_of" not in str(found["remote_children"])
    assert "refused_children" not in found  # only to a device that announced `subagent.retry`


def test_without_another_device_that_follows_the_chain_no_attempt_is_made(ops: Ops) -> None:
    """An attempt could never run when no other device of the workgroup announced `subagent.retry` (here the only other
    one runs an older runner): the child ends `failed` with its reason, and its parent's device learns that no attempt
    follows (`refused_children` without `attempt_id`)."""
    other = ops.scene.other_device
    _announce(ops, ops.device)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    assert _attempts(ops, child) == []
    assert ops.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [
        ("failed", "capacity_exhausted")
    ]
    assert _state(ops, ops.device)["refused_children"] == [{"session_id": child}]


def test_a_device_that_reads_its_state_only_after_hours_still_gets_the_decision(ops: Ops) -> None:
    """Review 2 of #1310: the hub lists its decision as long as the parent has not ended, whenever the parent's device
    reads its state, with no time window, so a device that was away never leaves its child undecided; once the
    parent ended the entry is gone."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, parent, _operation, child = _child(ops)
    _refuse(ops, child)
    (attempt,) = [found[0] for found in _attempts(ops, child)]
    ops.hub.clock.advance(3 * 3600)  # the device read no state for three hours
    assert _state(ops, ops.device)["refused_children"] == [{"session_id": child, "attempt_id": attempt}]
    ops.desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", ops.hub.clock(), parent)
    assert _state(ops, ops.device)["refused_children"] == []


def test_the_decision_names_the_attempt_of_each_refusal_whatever_the_clock_of_the_childs_creation(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The attempt of a refused child is found by the time of its refusal, which the refusal's transaction also gives
    the attempt (`agent_hub.operations.remote.REFUSED_SQL`), never by the child's own creation: a child created by a
    hub process whose clock ran ahead still names its attempt, and each refusal of a chain names its own next
    attempt."""
    monkeypatch.setattr(settings, "capacity_refusals", lambda: 5)
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    (first_attempt,) = [found[0] for found in _attempts(ops, child)]
    # the child's creation as a hub process saw it whose clock ran a minute ahead of the one that stored the refusal
    ops.desk.execute("UPDATE hub.session SET created_at = created_at + interval '1 minute' WHERE id = %s", child)
    assert _state(ops, ops.device)["refused_children"] == [{"session_id": child, "attempt_id": first_attempt}]
    # the attempt is refused in turn: the child keeps its attempt, the attempt names the next one
    ops.scene.sessions[first_attempt] = ops.scene.sessions[child]
    ops.hub.clock.advance(1)
    _refuse(ops, first_attempt, device=other)
    second_attempt = _attempts(ops, child)[1][0]
    assert _state(ops, ops.device)["refused_children"] == [
        {"session_id": child, "attempt_id": first_attempt},
        {"session_id": first_attempt, "attempt_id": second_attempt},
    ]


def test_no_attempt_for_a_closed_task_or_an_ending_parent(ops: Ops) -> None:
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    task, parent, _operation, child = _child(ops)
    ops.desk.walk(parent, "stopping")  # the parent begins to end
    _refuse(ops, child)
    assert _attempts(ops, child) == []
    # the parent's device refused a child: it counts as full until its next heartbeat (`agent_hub.scheduler.load`), so
    # the second child starts on it again only after one
    ops.hub.clock.advance(1)
    ops.desk.online(ops.device, CAPACITY)
    task2, _parent2, _operation2, child2 = _child(ops)
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child2) == [(ops.device.id,)]
    # closed as the store closes a task: `closed_at` with the state (the check `task_check` of hub.task, 0001_hub.sql)
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task2)
    _refuse(ops, child2)
    assert _attempts(ops, child2) == []
    assert task != task2


SWITCH = pytest.mark.parametrize("anywhere", [True, False], ids=["switch_on", "switch_off"])
"""A waiting-attempt scene of the sweep in both states of the hub switch `child_anywhere`, set once the attempt waits
(Review 2 of #2046, defect 3): on, the sweep reads the attempt through `child_retry.waiting_candidates`; off, through
`child_retry.candidates` with the lookups of before the switch (`_switched`)."""


def _switched(monkeypatch: pytest.MonkeyPatch, anywhere: bool) -> list[str]:
    """The switch `child_anywhere` as `anywhere` from now on; the names of the candidate lookups of a waiting child the
    sweep makes from now on, in their order."""
    monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
    used: list[str] = []
    for name in ("candidates", "waiting_candidates"):
        monkeypatch.setattr(child_retry, name, _spied(getattr(child_retry, name), name, used))
    return used


def _spied(real: Callable[..., Any], name: str, used: list[str]) -> Callable[..., Any]:
    """`real`, writing `name` down in `used` at each call."""

    def spied(*args: Any, **kwargs: Any) -> Any:
        used.append(name)
        return real(*args, **kwargs)

    return spied


def _lookup(anywhere: bool) -> set[str]:
    """The candidate lookup of a waiting attempt the sweep makes with the switch `anywhere`."""
    return {"waiting_candidates" if anywhere else "candidates"}


@SWITCH
def test_without_another_device_the_attempt_waits_and_an_older_parents_device_takes_none(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """The refusing device counts as full until its next heartbeat; the parent's device takes no attempt while its
    runner has not announced `subagent.beside` (it starts only children it requested in that moment): the attempt
    waits, listed to the parent's device with the reason, and the sweep places it only on another device - with the
    switch on or off."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    ops.desk.offline(other)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    found = _attempts(ops, child)
    assert [(state, device, reason) for _id, state, device, reason, _hold in found] == [
        ("requested", None, "capacity_exhausted")
    ]
    attempt = found[0][0]
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert (listed[attempt]["state"], listed[attempt]["reason"]) == ("requested", "capacity_exhausted")
    used = _switched(monkeypatch, anywhere)
    ops.hub.clock.advance(1)
    ops.desk.online(ops.device, CAPACITY)  # its next heartbeat: free again, but the parent's device
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", attempt) == [(None,)]
    ops.desk.online(other, CAPACITY)  # another device comes back, without room for a child yet
    _room(ops, other, 0.5)
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", attempt) == [(None,)]
    _room(ops, other, 3)  # now with room: the sweep places the attempt there
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(other.id,)]
    assert set(used) == _lookup(anywhere), used


@SWITCH
def test_the_sweep_places_a_setting_child_only_on_a_device_that_runs_the_setting(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """The sweep filters as the creation does (`child_retry.fitting`): a child that took its owner's setting for
    subagents goes only to a device that announced `model.access_order` - with the switch on or off."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    ops.desk.offline(other)
    _task, _parent, _operation, child = _child(ops)
    ops.desk.execute("UPDATE hub.session SET subagent_setting_model = 'claude-sonnet-5-5' WHERE id = %s", child)
    _refuse(ops, child)
    attempt = _attempts(ops, child)[0][0]
    used = _switched(monkeypatch, anywhere)
    ops.desk.online(other, CAPACITY)
    _room(ops, other, 3)
    ops.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", MODEL_ACCESS_ORDER, other.id
    )
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", attempt) == [(None,)]
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", MODEL_ACCESS_ORDER, other.id
    )
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(other.id,)]
    assert set(used) == _lookup(anywhere), used


@SWITCH
def test_the_sweep_places_an_attempt_of_its_own_program_only_on_a_device_that_runs_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """The sweep filters as the creation does (`child_retry.device_for`, ADR-1882): a waiting attempt with its own
    program (its `hub.session_combination`, as a review child of the second program has one) goes only to a device
    that announced that program's runtime - with the switch on or off."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    ops.desk.offline(other)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    attempt = _attempts(ops, child)[0][0]
    ops.desk.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, %s, 'openai', 'subscription', 'gpt-6.3-astra', now())",
        attempt,
        CODEX,
    )
    used = _switched(monkeypatch, anywhere)
    ops.desk.online(other, CAPACITY)
    _room(ops, other, 3)
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", attempt) == [(None,)]
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", RUNTIME_FEATURES[CODEX], other.id
    )
    jobs.sweep(ops.hub.app.state.hub)
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(other.id,)]
    assert set(used) == _lookup(anywhere), used


def test_the_moved_request_reaches_the_attempt_after_its_operation_finished(ops: Ops) -> None:
    """A child refused on its parent's own device: the parent's runner completed the `subagent.request` when the start
    ran (`succeeded` with the child's ID). The request moved to the attempt is still listed to the attempt's device
    until that device accepts it."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, operation, child = _child(ops)
    ops.finish(operation, "succeeded")
    assert ops.state(operation) == "succeeded"
    _refuse(ops, child)
    attempt = _attempts(ops, child)[0][0]
    placed = {item["session_id"]: item for item in _state(ops, other)["sessions"]}
    assert [entry["operation_id"] for entry in placed[attempt]["child_prompts"]] == [operation]
    # the attempt's device accepts it: no longer listed
    _accept(ops, operation, attempt, other)
    placed = {item["session_id"]: item for item in _state(ops, other)["sessions"]}
    assert "child_prompts" not in placed[attempt]


def test_a_waiting_attempt_takes_instructions_and_ends_with_its_parent(ops: Ops, published: MemoryPublisher) -> None:
    """An attempt without a device: an instruction routed to it is kept (no hint to a device it does not have), and
    when its parent ends the hub stops it itself (no device would)."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    ops.desk.offline(other)
    _task, parent, _operation, child = _child(ops)
    _refuse(ops, child)
    attempt = _attempts(ops, child)[0][0]
    instruct = ops.decide(parent, "subagent.instruct")[0]
    published.clear()
    seq = ops.outbox.position() + 1
    body = {"operation_id": instruct, "session_id": attempt, "step": "routed", "at": ops.outbox.now(-0.01)}
    assert [status for _seq, status, _error in ops.outbox.statuses(item(seq, "child_prompt", body))] == ["ok"]
    assert ops.desk.rows("SELECT session_id::text FROM hub.child_prompt WHERE operation_id = %s", instruct) == [
        (attempt,)
    ]
    assert _reconciles(published) == []
    ops.desk.walk(parent, "stopping", "stopped")
    assert ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", attempt) == [("stopped",)]


def _accept(ops: Ops, operation: str, child: str, device: Actor) -> None:
    seq = ops.outbox.position(device) + 1
    body = {"operation_id": operation, "session_id": child, "step": "accepted", "at": ops.outbox.now(-0.01)}
    statuses = ops.outbox.statuses(item(seq, "child_prompt", body), device=device)
    assert all(status == "ok" for _seq, status, _error in statuses), statuses


def test_attempts_at_the_limit_wait_for_the_hold(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never endlessly fast: from `AGENT_HUB_CAPACITY_REFUSALS` attempts of one chain on, the next attempt waits for
    `AGENT_HUB_REFUSAL_HOLD_SECONDS`, as for a main session."""
    monkeypatch.setattr(settings, "capacity_refusals", lambda: 2)
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _refuse(ops, child)
    first_attempt = _attempts(ops, child)[0][0]
    ops.scene.sessions[first_attempt] = ops.scene.sessions[child]
    ops.hub.clock.advance(1)
    _refuse(ops, first_attempt, device=other)
    found = _attempts(ops, child)
    assert len(found) == 2
    _id, state, device, reason, hold = found[1]
    assert (state, device, reason) == ("requested", None, "capacity_exhausted")
    assert hold is not None
    # the parent's device sees the refused attempt with its failure reason and the waiting one with its reason
    listed = {item["session_id"]: item for item in _state(ops, ops.device)["remote_children"]}
    assert (listed[first_attempt]["state"], listed[first_attempt]["reason"]) == ("failed", "capacity_exhausted")
    assert (listed[found[1][0]]["state"], listed[found[1][0]]["reason"]) == ("requested", "capacity_exhausted")


def test_a_child_that_worked_gets_no_attempt(ops: Ops) -> None:
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    ops.desk.walk(child, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "working")
    ops.desk.transition(child, "failed", "capacity_exhausted")
    assert _attempts(ops, child) == []


# --- a start a restart of the runner cut off (`device_shutdown`) ---------------------------------------------------


def _names(ops: Ops, *devices: Actor) -> None:
    """The devices run a runner that takes the reasons the hub decides about from the device state
    (`subagent.retry_reasons`)."""
    for device in devices:
        ops.desk.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s",
            SUBAGENT_RETRY_REASONS,
            device.id,
        )


def _cut_off(ops: Ops, child: str, *before: str) -> None:
    """The child's device comes back from a restart of its runner and reports the start it finds without a start task
    `failed` with `device_shutdown`; `before`: the states the child went through after `vm_assigning`."""
    ops.desk.walk(child, "vm_assigning", *before)
    ops.desk.transition(child, "failed", "device_shutdown")


def test_a_child_whose_start_a_restart_cut_off_gets_an_attempt(ops: Ops, published: MemoryPublisher) -> None:
    """The chain, the request, the reason of the first transition and of the audit, and the parent's device state are
    those of an attempt after a refusal; the restarted device is alive, and the attempt goes to the other one while
    that has room."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _names(ops, ops.device)
    _room(ops, other, 3)
    _task, parent, operation, child = _child(ops)
    published.clear()
    _cut_off(ops, child)
    found = _attempts(ops, child)
    assert [(state, device, reason, hold) for _id, state, device, reason, hold in found] == [
        ("requested", other.id, "device_shutdown", None)
    ]
    attempt = found[0][0]
    assert ops.desk.rows(
        "SELECT parent_session_id::text, origin_operation_id::text, depth FROM hub.session WHERE id = %s", attempt
    ) == [(parent, operation, 1)]
    assert ops.desk.rows("SELECT session_id::text FROM hub.child_prompt WHERE operation_id = %s", operation) == [
        (attempt,)
    ]
    assert hints(published, other, "session.start") == [{"type": "session.start", "session_id": attempt}]
    assert _reconciles(published, ops.device) != []
    state = _state(ops, ops.device)
    assert state["refused_children"] == [{"session_id": child, "attempt_id": attempt}]
    assert state["retry_reasons"] == ["capacity_exhausted", "stalled", "device_shutdown"]
    assert remote.RETRY_REASONS == (child_retry.REASON, recovery.STALLED, child_retry.SHUTDOWN)
    listed = {item["session_id"]: item for item in state["remote_children"]}
    assert (listed[attempt]["retry_of"], listed[attempt]["operation_id"]) == (child, operation)
    assert ops.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [
        ("failed", "device_shutdown")
    ]
    assert ops.desk.rows(
        "SELECT actor_kind, detail->>'reason' FROM hub.audit WHERE action = 'session.requested' AND session_id = %s",
        attempt,
    ) == [("hub", "device_shutdown")]


def test_an_older_parents_runner_keeps_the_cut_off_start_as_the_childs_end(ops: Ops) -> None:
    """Mixed versions: a runner without `subagent.retry_reasons` pings the parent with such an end at once, so the hub
    plans no attempt the parent no longer expects. The runner follows the attempts after a refusal as before; the
    decision is listed without an attempt, and the list of reasons is not sent to it."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _names(ops, other)  # only the parent's device decides
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _cut_off(ops, child)
    assert _attempts(ops, child) == []
    found = _state(ops, ops.device)
    assert found["refused_children"] == [{"session_id": child}]
    assert "retry_reasons" not in found
    assert ops.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [
        ("failed", "device_shutdown")
    ]


def test_a_device_without_the_chain_gets_no_list_of_reasons(ops: Ops) -> None:
    """`retry_reasons` goes with `refused_children`: a device that announced only the newer feature gets neither."""
    _names(ops, ops.device)
    found = _state(ops, ops.device)
    assert "refused_children" not in found
    assert "retry_reasons" not in found


def test_a_child_the_hub_wanted_stopped_gets_no_attempt_after_a_restart(ops: Ops) -> None:
    """The hub had set the child `stopping` when its device restarted: the end the device reports is the wanted one,
    and no attempt follows (the condition of the watchdog for `stalled`)."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _names(ops, ops.device)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _cut_off(ops, child, "stopping")
    assert _attempts(ops, child) == []
    assert _state(ops, ops.device)["refused_children"] == [{"session_id": child}]


def test_a_cut_off_child_of_an_ending_parent_or_a_closed_task_gets_no_attempt(ops: Ops) -> None:
    """The conditions of every attempt (`child_retry.planned`) hold for this reason too."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _names(ops, ops.device)
    _room(ops, other, 3)
    task, parent, _operation, child = _child(ops)
    ops.desk.walk(parent, "stopping")  # the parent begins to end
    _cut_off(ops, child)
    assert _attempts(ops, child) == []
    ops.hub.clock.advance(1)
    ops.desk.online(ops.device, CAPACITY)
    task2, _parent2, _operation2, child2 = _child(ops)
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task2)
    _cut_off(ops, child2)
    assert _attempts(ops, child2) == []
    assert task != task2


def test_a_child_that_worked_gets_no_attempt_after_a_restart_and_is_listed_without_one(ops: Ops) -> None:
    """A child that worked keeps its end. The hub lists the decision all the same - a device whose store was wiped
    ends a child `device_shutdown` without knowing whether it ever started, and its runner holds the parent's ping
    until the decision is listed (`agent_hub.operations.remote.REFUSED_SQL`)."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _names(ops, ops.device)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _cut_off(ops, child, "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "working")
    assert _attempts(ops, child) == []
    assert _state(ops, ops.device)["refused_children"] == [{"session_id": child}]


def test_a_refused_child_that_worked_is_still_not_listed(ops: Ops) -> None:
    """The listing of the two earlier reasons is unchanged: only a child that never worked is one the hub decided
    about."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _names(ops, ops.device)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    ops.desk.walk(child, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "working")
    ops.desk.transition(child, "failed", "capacity_exhausted")
    assert _state(ops, ops.device)["refused_children"] == []


def test_without_a_device_that_follows_the_chain_a_cut_off_child_gets_no_attempt(ops: Ops) -> None:
    """`child_retry.other_device` for this reason: the only other device runs a runner that takes no attempt, and the
    parent's own one starts no child the hub places there."""
    _announce(ops, ops.device)
    _names(ops, ops.device)
    _room(ops, ops.scene.other_device, 3)
    _task, _parent, _operation, child = _child(ops)
    _cut_off(ops, child)
    assert _attempts(ops, child) == []
    assert _state(ops, ops.device)["refused_children"] == [{"session_id": child}]


def test_the_attempts_of_cut_off_starts_count_in_the_chain_and_wait_at_the_limit(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chain bounds are those of every attempt: the attempt of an attempt names the first child, and from the
    limit on it waits for the hold and is placed nowhere."""
    monkeypatch.setattr(settings, "capacity_refusals", lambda: 2)
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _names(ops, ops.device)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _cut_off(ops, child)
    first_attempt = _attempts(ops, child)[0][0]
    ops.scene.sessions[first_attempt] = ops.scene.sessions[child]
    ops.hub.clock.advance(1)
    ops.desk.walk(first_attempt, "vm_assigning", device=other)
    ops.desk.transition(first_attempt, "failed", "device_shutdown", device=other)
    found = _attempts(ops, child)
    assert len(found) == 2
    _id, state, device, reason, hold = found[1]
    assert (state, device, reason) == ("requested", None, "device_shutdown")
    assert hold is not None
    assert _state(ops, ops.device)["refused_children"] == [
        {"session_id": child, "attempt_id": first_attempt},
        {"session_id": first_attempt, "attempt_id": found[1][0]},
    ]


def test_the_reason_asked_for_follows_the_end_and_the_state_before_it() -> None:
    """`transitions._child_reason`: only a `failed`; a refusal for capacity whatever the state before it, as before;
    a cut-off start unless the hub wanted the session stopped; no other reason."""
    from agent_hub.sessions import transitions  # noqa: PLC0415 - only this test reads the private rule

    def row(state: str) -> transitions.SessionRow:
        return transitions.SessionRow(id=uuid4(), task_id=uuid4(), device_id=uuid4(), state=state)

    assert transitions._child_reason(row("vm_assigning"), "failed", "device_shutdown") == "device_shutdown"
    assert transitions._child_reason(row("requested"), "failed", "device_shutdown") == "device_shutdown"
    assert transitions._child_reason(row("stopping"), "failed", "device_shutdown") is None
    assert transitions._child_reason(row("stopping"), "failed", "capacity_exhausted") == "capacity_exhausted"
    assert transitions._child_reason(row("vm_assigning"), "failed", "capacity_exhausted") == "capacity_exhausted"
    assert transitions._child_reason(row("vm_assigning"), "stopped", "device_shutdown") is None
    assert transitions._child_reason(row("vm_assigning"), "failed", "guest_unreachable") is None
    assert transitions._child_reason(row("vm_assigning"), "failed", None) is None
