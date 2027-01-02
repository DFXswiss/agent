"""U-HUB-operations (ADR-093 addendum PR-4761): `parent_rests` of a `suspended` child in the device state
(`agent_hub.operations.resting`). The child's device cannot judge a parent that runs elsewhere or has no row any more,
so the hub names the children whose parent and every ancestor rest, and none that somebody may still instruct.

The scene is `_remote_child` of `test_remote_children.py`: the parent on `device`, its child on `other_device`. Every
device state is checked against the contracts by the test clients."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest

from agent_hub.operations.resting import CUT_SECONDS
from agent_hub.sessions import job_end
from agent_hub.sessions.derive import MODEL_STOP_REASONS
from agent_hub.stream.publish import MemoryPublisher
from agent_runner.subagents import remote as runner_remote
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_remote_children import SUBAGENT, _remote_child, _route, _state
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import hints


def _set(ops: Ops, session: str, state: str, reason: str | None = None) -> None:
    ops.desk.execute("UPDATE hub.session SET state = %s, state_reason = %s WHERE id = %s", state, reason, session)


def _resting(ops: Ops) -> tuple[str, str, str]:
    """A child whose request ran, `suspended` like its parent on the other device: task, parent, child."""
    task, parent, request, child = _remote_child(ops)
    other = ops.scene.other_device
    assert [status for _seq, status, _error in _route(ops, request, child, "accepted", other)] == ["ok"]
    ops.finish(request)
    _set(ops, child, "suspended")
    _set(ops, parent, "suspended")
    return task, parent, child


def _named(ops: Ops, device: Actor | None = None) -> set[str]:
    """The children the device state names, as the runner reads it."""
    return runner_remote.parents_rest(_state(ops, device or ops.scene.other_device))


def _above(ops: Ops, parent: str, child: str, state: str) -> str:
    """A session in `state` between the main session `parent` and the child, on the parent's device."""
    middle = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, %s, created_at"
        " FROM hub.session WHERE id = %s",
        middle,
        state,
        parent,
    )
    ops.desk.execute("UPDATE hub.session SET parent_session_id = %s, depth = 2 WHERE id = %s", middle, child)
    return middle


def test_a_suspended_child_of_a_resting_parent_elsewhere_is_named(ops: Ops) -> None:
    _task, parent, child = _resting(ops)
    assert _named(ops) == {child}
    [entry] = [item for item in _state(ops, ops.scene.other_device)["sessions"] if item["session_id"] == child]
    assert entry["parent_elsewhere"] is True
    assert _named(ops, ops.device) == set()  # the parent itself is no child
    for state in ("working", "idle", "resuming"):
        _set(ops, parent, state)
        assert _named(ops) == set(), state
    _set(ops, parent, "suspended")
    _set(ops, child, "idle")  # its own idle time suspends it first
    assert _named(ops) == set()


def _keeps(ops: Ops, device: Actor | None = None) -> set[str]:
    """The children whose end keeps the jobs, as the runner reads the device state."""
    return runner_remote.ends_keeping_jobs(_state(ops, device or ops.scene.other_device))


def test_only_the_end_of_a_child_whose_job_is_done_keeps_its_jobs(ops: Ops) -> None:
    """ADR-088 amendment PR-5819 (step 3 of #5806): `end_keeps_jobs` names a `stopping` child the hub ended because its
    job is done, and no other stop - not one without that reason, not a child that only rests, not a main session, and
    none once its parent ends or ended or its task closed: those are carried out at once."""
    task, parent, child = _resting(ops)
    assert _keeps(ops) == set()
    _set(ops, child, "stopping")  # a stop of the parent or of a person
    assert _keeps(ops) == set()
    _set(ops, child, "suspended", job_end.REASON)
    assert _keeps(ops) == set()
    _set(ops, child, "stopping", job_end.REASON)
    assert _keeps(ops) == {child}
    [entry] = [item for item in _state(ops, ops.scene.other_device)["sessions"] if item["session_id"] == child]
    assert (entry["state"], entry["end_keeps_jobs"]) == ("stopping", True)
    assert _keeps(ops, ops.device) == set()
    for state in ("stopping", "stopped", "failed"):  # the parent's end ends the child at once
        _set(ops, parent, state)
        assert _keeps(ops) == set(), state
    _set(ops, parent, "stopping", job_end.REASON)  # a main session is no child
    assert _keeps(ops, ops.device) == set()
    _set(ops, parent, "suspended")
    assert _keeps(ops) == {child}
    ops.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = now(), status = 'completed' WHERE id = %s", task
    )
    assert _keeps(ops) == set()


def test_a_child_beside_its_resting_parent_is_named_as_well(ops: Ops) -> None:
    _task, parent = ops.session()
    request, answer = ops.decide(parent, SUBAGENT)
    child = str(answer["child_session_id"])
    assert "child_elsewhere" not in answer
    ops.finish(request)
    _set(ops, child, "suspended")
    assert _named(ops, ops.device) == set()
    _set(ops, parent, "suspended")
    assert _named(ops, ops.device) == {child}


@pytest.mark.parametrize("state", ["stopping", "stopped", "failed", "missing"])
def test_a_child_whose_parent_ends_ended_or_is_unknown_to_the_hub_is_named(ops: Ops, state: str) -> None:
    _task, parent, child = _resting(ops)
    if state == "missing":
        ops.desk.execute("UPDATE hub.session SET parent_session_id = %s WHERE id = %s", new_id(), child)
    else:
        _set(ops, parent, state)
    assert _named(ops) == {child}


@pytest.mark.parametrize(
    ("middle", "main", "rests"),
    [
        ("suspended", "suspended", True),
        ("suspended", "working", False),
        ("suspended", "idle", False),
        ("working", "suspended", False),
        ("suspended", "stopped", True),
        ("stopped", "working", True),  # above an ancestor that ended nothing is asked: it instructs nobody any more
    ],
)
def test_every_ancestor_must_rest(ops: Ops, middle: str, main: str, rests: bool) -> None:
    _task, parent, child = _resting(ops)
    _above(ops, parent, child, middle)
    _set(ops, parent, main)
    assert _named(ops) == ({child} if rests else set())


def _prompted(ops: Ops, task: str, _parent: str, _child: str) -> None:
    response = ops.desk.prompt(ops.scene.writer, task)
    assert response.status_code == 200, response.text


def _retrying(ops: Ops, _task: str, parent: str, _child: str) -> None:
    ops.desk.execute(
        "UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", ops.hub.clock() + timedelta(minutes=5), parent
    )


def _interrupted(ops: Ops, _task: str, parent: str, _child: str) -> None:
    ops.desk.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", ops.hub.clock(), parent)


def _instructs(ops: Ops, _task: str, parent: str, _child: str) -> None:
    """The parent's instruction is accepted, before its device routed it."""
    _set(ops, parent, "working")
    ops.decide(parent, "subagent.instruct")
    _set(ops, parent, "suspended")


def _routed(ops: Ops, _task: str, parent: str, child: str) -> None:
    """An instruction of the parent is on its way to the child, whose device has not taken it."""
    _set(ops, parent, "working")
    operation, _answer = ops.decide(parent, "subagent.instruct")
    assert [status for _seq, status, _error in _route(ops, operation, child)] == ["ok"]
    _set(ops, parent, "stopped")  # so the open prompt of the child alone decides


def _child_retrying(ops: Ops, task: str, _parent: str, child: str) -> None:
    """The child's own turn is continued later: a parent that rests, or that the hub does not know, changes nothing."""
    _retrying(ops, task, child, child)
    ops.desk.execute("UPDATE hub.session SET parent_session_id = %s WHERE id = %s", new_id(), child)


def _child_interrupted(ops: Ops, task: str, _parent: str, child: str) -> None:
    _interrupted(ops, task, child, child)


@pytest.mark.parametrize(
    "keep", [_prompted, _retrying, _interrupted, _instructs, _routed, _child_retrying, _child_interrupted]
)
def test_a_child_somebody_may_still_instruct_is_not_named(ops: Ops, keep: Callable[[Ops, str, str, str], None]) -> None:
    task, parent, child = _resting(ops)
    assert _named(ops) == {child}
    keep(ops, task, parent, child)
    assert _named(ops) == set()


def test_a_child_with_a_job_running_in_its_work_vm_is_not_named(ops: Ops) -> None:
    """Review 2 of #4761: the end of the child tears its work VM down, and a job running there with it. The device
    reports the job with the child's state (`jobs`, ADR-631 section 5); the child is named again once it reports the
    end, and a run that ended earlier keeps nothing."""
    _task, _parent, child = _resting(ops)
    other = ops.scene.other_device

    def report(jobs: bool) -> None:
        seq = ops.outbox.position(other) + 1
        assert ops.outbox.statuses(ops.outbox.transition(seq, child, "suspended", jobs=jobs), device=other) == [
            (seq, "ok", None)
        ]

    assert _named(ops) == {child}
    report(True)
    assert _named(ops) == set()
    report(True)  # the same report again: still one open run
    assert ops.desk.rows("SELECT count(*) FROM hub.child_jobs WHERE session_id = %s AND ended_at IS NULL", child) == [
        (1,)
    ]
    assert _named(ops) == set()
    report(False)
    assert ops.desk.rows("SELECT count(*) FROM hub.child_jobs WHERE session_id = %s", child) == [(1,)]
    assert _named(ops) == {child}  # the ended run stays stored (E-66) and keeps nothing


def _beneath(ops: Ops, above: str, device: Actor) -> str:
    """A `suspended` child of `above` on `device`."""
    found = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, %s, id, depth + 1, 'suspended', created_at"
        " FROM hub.session WHERE id = %s",
        found,
        device.id,
        above,
    )
    return found


def _busy(ops: Ops, device: Actor) -> set[str]:
    """The children the device state names with a job below them, as the runner reads it."""
    return runner_remote.jobs_below(_state(ops, device))


def _jobs(ops: Ops, device: Actor, session: str, running: bool, state: str = "suspended") -> None:
    seq = ops.outbox.position(device) + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, state, jobs=running), device=device) == [
        (seq, "ok", None)
    ]


def test_a_job_below_a_child_on_any_device_is_named_with_every_session_above_it(ops: Ops) -> None:
    """ADR-093 addendum PR-5503: the end of the child ends the sessions below it on every device. The child runs on the
    other device with its own child, whose child runs on the first device with a job."""
    _task, _parent, child = _resting(ops)
    other = ops.scene.other_device
    middle = _beneath(ops, child, other)
    bottom = _beneath(ops, middle, ops.device)
    assert _busy(ops, other) == _busy(ops, ops.device) == set()
    assert _named(ops) == {child, middle}

    _jobs(ops, ops.device, bottom, True)
    assert _busy(ops, other) == {child, middle}
    assert _named(ops) == set()  # so a runner that does not know the field keeps both as well
    # a job of the session itself is none below it, and the main session is no child
    assert _busy(ops, ops.device) == set()

    _jobs(ops, ops.device, bottom, False)
    assert _busy(ops, other) == set()
    assert _named(ops) == {child, middle}


def test_the_end_of_a_job_below_a_kept_end_reaches_the_device_that_waits_for_it_at_once(
    ops: Ops, published: MemoryPublisher
) -> None:
    """ADR-088 amendment PR-5819: a child whose end keeps the jobs is listed with the job of a session below it on
    another device, also while that session's own end waits for the job. Once the job ended, or the session, the child's
    device is told to read its state; a repeated report and a job below a child that only rests tell nobody."""
    _task, _parent, child = _resting(ops)
    other = ops.scene.other_device
    bottom = _beneath(ops, child, ops.device)
    _jobs(ops, ops.device, bottom, True)
    published.clear()
    _jobs(ops, ops.device, bottom, False)  # the child only rests: nothing waits for the job
    assert hints(published, other, "reconcile") == []

    _jobs(ops, ops.device, bottom, True)
    _set(ops, child, "stopping", job_end.REASON)
    assert _busy(ops, other) == {child}
    _set(ops, child, "stopping")  # a stop that is carried out at once waits for nothing
    assert _busy(ops, other) == set()
    _set(ops, child, "stopping", job_end.REASON)
    _jobs(ops, ops.device, bottom, False)
    assert hints(published, other, "reconcile") == [{"type": "reconcile"}]
    assert _busy(ops, other) == set()
    _jobs(ops, ops.device, bottom, False)
    assert len(hints(published, other, "reconcile")) == 1

    _jobs(ops, ops.device, bottom, True)
    _set(ops, bottom, "stopping", job_end.REASON)  # its own end waits for the job as well
    assert _busy(ops, other) == {child}
    seq = ops.outbox.position(ops.device) + 1
    ended = ops.outbox.transition(seq, bottom, "stopped")
    assert ops.outbox.statuses(ended, device=ops.device) == [(seq, "ok", None)]
    assert len(hints(published, other, "reconcile")) == 2
    assert _busy(ops, other) == set()


@pytest.mark.parametrize("state", ["stopping", "stopped", "failed"])
@pytest.mark.parametrize("ends", ["middle", "bottom"])
def test_a_job_below_a_session_that_ends_keeps_nothing_above_it(ops: Ops, ends: str, state: str) -> None:
    """It ends with the session below the child, whatever becomes of the child."""
    _task, _parent, child = _resting(ops)
    other = ops.scene.other_device
    middle = _beneath(ops, child, other)
    bottom = _beneath(ops, middle, ops.device)
    _jobs(ops, ops.device, bottom, True)
    assert _busy(ops, other) == {child, middle}
    _set(ops, middle if ends == "middle" else bottom, state)
    assert child not in _busy(ops, other)
    assert child in _named(ops)


def test_an_interruption_and_an_instruction_that_ended_keep_nothing(ops: Ops) -> None:
    _task, parent, child = _resting(ops)
    now = ops.hub.clock()
    ops.desk.execute(
        "UPDATE hub.session SET interrupted_at = %s, interruption_ended_at = %s WHERE id = %s",
        now - timedelta(minutes=5),
        now,
        parent,
    )
    _set(ops, parent, "working")
    operation, _answer = ops.decide(parent, "subagent.instruct")
    _set(ops, parent, "suspended")
    assert _named(ops) == set()
    ops.finish(operation, "failed")
    assert _named(ops) == {child}


@pytest.mark.parametrize(
    ("before", "seconds", "rests"),
    [
        (("working", None), 1, False),  # cut within its turn: the device continues it after the pause
        (("idle", min(MODEL_STOP_REASONS)), 600, False),  # a model error ended the turn, continued after the pause
        (("idle", None), CUT_SECONDS - 1, False),  # reported idle between the interrupt and the pause
        (("idle", None), CUT_SECONDS + 1, True),  # it rested before the pause: only a prompt wakes it
    ],
)
@pytest.mark.parametrize(
    "paused_by",
    [("credit_exhausted", "parent"), ("model_quota_exhausted", "parent"), ("credit_exhausted", "child")],
)
def test_a_pause_keeps_the_child_only_when_it_cut_a_turn(
    ops: Ops, paused_by: tuple[str, str], before: tuple[str, str | None], seconds: int, rests: bool
) -> None:
    pause, whose = paused_by
    _task, parent, child = _resting(ops)
    paused = parent if whose == "parent" else child
    [(newest,)] = ops.desk.rows(
        "SELECT coalesce(max(seq), 0) FROM hub.session_transition WHERE session_id = %s", paused
    )
    now = ops.hub.clock()
    for step, (state, why, at) in enumerate(
        [(*before, now - timedelta(seconds=seconds)), ("suspended", pause, now)], start=int(newest) + 1
    ):
        ops.desk.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            paused,
            step,
            state,
            why,
            at,
            at,
        )
    _set(ops, paused, "suspended", pause)
    assert _named(ops) == ({child} if rests else set())
