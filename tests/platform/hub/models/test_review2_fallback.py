"""ADR-1882 amendment of 2026-12-23 through the real hub: Review 2 falls back to the base's model whenever the preferred
model cannot be used for the task, and that Review 2 counts.

Each reason the hub decides (`agent_hub.agents.review2_fallback.DECIDED`) is produced with the hub's own rows (no record
of the family, a used-up mark of the subscription, a reviewer that failed before it worked, no device with the
program's runtime); the session asks for the preferred model as the coordinator's job tells it, and the registration
starts the reviewer on the base's model, keeps the fallback, names it in the device state, and every gate counts that
Review 2 for the task's pull request. Devices of the program that are closed for new sessions, offline or full are no
reason: the reviewer keeps the preferred model and waits (amendment of 2026-12-26).
`test_a_required_review_2_model_can_always_be_started_for_its_task` is the guard the task asked for: it fails as soon as
one reason leaves a pull request's task without a reviewer whose Review 2 counts.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import review2_fallback
from agent_hub.automerge.rules import policy as hub_policy
from agent_hub.automerge.rules import review as hub_review
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER
from agent_hub.http import timing
from agent_hub.models import limits
from agent_hub.operations import placement
from agent_hub.pulls import a38_reviews
from agent_hub.pulls import store as pulls_store
from agent_hub.scheduler import jobs
from agent_hub.usage import binding
from agent_runner.github import review_rule
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _obeying, _order, _record
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX,
    FABLE,
    HEAD,
    ROOM,
    _accepted,
    _closed,
    _features,
    _instructed,
    _main,
    _review,
    _second,
)
from tests.platform.hub.operations.support import CHILD_NEED
from tests.platform.hub.orgs.support import new_id

REASONS = review2_fallback.DECIDED


def _logs_read(keys: Keys, task: str, session: str) -> None:
    desk = _desk(keys)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', 'ok', 3, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now, now,
    )  # fmt: skip


def _used_up(keys: Keys) -> None:
    """A provider's wait marks the owner's own subscription of the family used up for three days."""
    desk = _desk(keys)
    now = desk.hub.clock()
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id,"
        " created_at) VALUES (%s, %s, 'exhausted', 'retry_after', %s, %s, %s, %s, %s, %s)",
        new_id(), limits.own_key(keys.bill.scene.writer.id, "openai"), now - timedelta(minutes=1),
        now + timedelta(days=3), desk.org, new_id(), desk.scene.device.id, now,
    )  # fmt: skip


def _start_failed(keys: Keys, ops: Any, task: str, session: str, why: str = "sandbox_failed", *steps: str) -> None:
    """A reviewer of the preferred model started for the task and failed before it worked, for the reason `why`, in
    `vm_assigning` or after the further `steps`."""
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    desk = _desk(keys)
    keys.bill.scene.sessions[child] = (task, desk.wg)
    desk.walk(child, "vm_assigning", *steps, device=keys.issuer)
    desk.transition(child, "failed", why, device=keys.issuer)


def _no_device(keys: Keys) -> None:
    """No device announces the program's runtime any more."""
    _obeying(keys, CAPACITY_MOVE)
    _features(keys, keys.issuer, MODEL_ACCESS_ORDER, CAPACITY_MOVE)


def _cause(keys: Keys, ops: Any, task: str, session: str, reason: str) -> None:
    """The scene in which `reason` holds for the task (module docstring); the owner holds a record of the family
    unless the reason is that nobody does."""
    if reason != review2_fallback.CREDENTIAL:
        _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    if reason == review2_fallback.QUOTA:
        _used_up(keys)
    elif reason == review2_fallback.START_FAILED:
        _start_failed(keys, ops, task, session)
    elif reason == review2_fallback.NO_DEVICE:
        _no_device(keys)


def _fallbacks(keys: Keys, task: str) -> list[tuple[str, str, str, str]]:
    return [
        (str(row[0]), str(row[1]), str(row[2]), str(row[3]))
        for row in keys.rows(
            "SELECT program, preferred, model, reason FROM hub.review2_fallback WHERE task_id = %s ORDER BY created_at",
            task,
        )
    ]


@pytest.mark.parametrize("reason", REASONS)
def test_review_2_falls_back_to_the_base_model_for_every_reason(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _cause(keys, ops, task, session, reason)
    # the session asks for the preferred model, as the coordinator's job tells it
    model, profile = _instructed()
    assert (model, profile) == (ASTRA, "review")
    operation, answer = _review(ops, session, model, profile)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    # the reviewer runs the base's model with the task's own pin: no own combination of the second program
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(FABLE,)]
    assert keys.rows("SELECT 1 FROM hub.session_combination WHERE session_id = %s", child) == []
    # the hub kept why, once, with the request it decided
    assert _fallbacks(keys, task)[-1] == (CODEX, ASTRA, FABLE, reason)
    assert keys.rows(
        "SELECT operation_id::text FROM hub.review2_fallback WHERE task_id = %s ORDER BY created_at DESC LIMIT 1", task
    ) == [(operation,)]
    # the device state names it for the task
    found = keys.state(keys.device)["review2_fallbacks"]
    assert found[task]["reason"] == reason
    assert (found[task]["model"], found[task]["preferred"]) == (FABLE, ASTRA)


def test_without_a_reason_the_preferred_model_runs_and_nothing_is_kept(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preferred model stays preferred: with a usable record, quota and device the reviewer runs it."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT model_id FROM hub.session_combination WHERE session_id = %s", child) == [(ASTRA,)]
    assert _fallbacks(keys, task) == []
    assert keys.state(keys.device)["review2_fallbacks"] == {}


def _away(keys: Keys, state: str) -> None:
    """The one device that could take the reviewer (`keys.issuer`; never its parent's) cannot take it now: `closed` for
    new sessions as during a runner rollout, `offline` as during its update, or `full`."""
    if state == "closed":
        _closed(keys, keys.issuer)
    elif state == "offline":
        _desk(keys).offline(keys.issuer)
    else:
        _desk(keys).set_capacity(keys.issuer, {**ROOM, "memory_free_mib": CHILD_NEED // 2})


@pytest.mark.parametrize(
    ("state", "waits_for"),
    [("closed", "device_offline"), ("offline", "device_offline"), ("full", "capacity_exhausted")],
)
def test_a_reviewer_keeps_the_preferred_model_and_waits_while_its_devices_cannot_take_it_now(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, state: str, waits_for: str
) -> None:
    """Amendment of 2026-12-26: a device that runs the program exists but is closed, offline or full - the reviewer
    waits without a device on the preferred model, as any child, no fallback is kept, and the sweep places it there
    with its own access and program once the device can take it."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _away(keys, state)
    operation, answer = _review(ops, session, *_instructed())
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert answer.get("child_elsewhere") is True
    child = str(answer["child_session_id"])
    placed = "SELECT device_id::text, state, requested_model FROM hub.session WHERE id = %s"
    combination = "SELECT agent_program, model_id FROM hub.session_combination WHERE session_id = %s"
    assert keys.rows(placed, child) == [(None, "requested", ASTRA)]
    assert keys.rows(combination, child) == [(CODEX, ASTRA)]
    assert keys.rows("SELECT reason FROM hub.session_transition WHERE session_id = %s", child) == [(waits_for,)]
    assert _fallbacks(keys, task) == []
    jobs.sweep(keys.hub.app.state.hub)
    assert keys.rows(placed, child) == [(None, "requested", ASTRA)]  # still waiting, never on another model
    _closed(keys, keys.issuer, closed=False)
    _desk(keys).online(keys.issuer, ROOM)
    _desk(keys).set_capacity(keys.issuer, ROOM)
    jobs.sweep(keys.hub.app.state.hub)
    [(device, _state, model)] = keys.rows(placed, child)
    assert (device, model) == (keys.issuer.id, ASTRA)
    assert _order(keys, child)[:2] == ("subscription", "own")
    entries = {item["session_id"]: item for item in keys.state(keys.issuer)["sessions"]}
    assert entries[child]["agent_program"] == CODEX
    assert entries[child]["program"]["model_id"] == ASTRA
    assert _fallbacks(keys, task) == []


def test_a_closed_device_without_the_program_is_no_device_to_wait_for(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No device but the parent's announces the program's runtime: whatever the state of the others, the reviewer falls
    back with `no_device` at once."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _features(keys, keys.issuer, MODEL_ACCESS_ORDER, CAPACITY_MOVE)
    _away(keys, "closed")
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[1] is None
    assert _fallbacks(keys, task) == [(CODEX, ASTRA, FABLE, review2_fallback.NO_DEVICE)]


def test_a_reviewer_at_the_bound_of_waiting_children_is_denied_and_does_not_fall_back(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's bounds on waiting children hold for a reviewer as for any child (`placement.Waits.full`): the request
    is denied `limit_exceeded`, no child exists and no fallback is kept."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _away(keys, "closed")
    monkeypatch.setattr(binding, "task_live_max", lambda: 1)
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("denied", "limit_exceeded")
    assert keys.rows("SELECT count(*) FROM hub.session WHERE origin_operation_id = %s", operation) == [(0,)]
    assert _fallbacks(keys, task) == []


def test_a_reviewer_refused_for_lack_of_room_is_no_failed_start(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """`START_FAILED_SQL`: a reviewer a device had no room for says nothing about the model, so the task's next one
    keeps the preferred model; any other failure before it worked falls back (`start_failed`)."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _start_failed(keys, ops, task, session, "capacity_exhausted")
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT model_id FROM hub.session_combination WHERE session_id = %s", child) == [(ASTRA,)]
    assert _fallbacks(keys, task) == []


@pytest.mark.parametrize(("steps", "reasons"), [((), []), (("vm_ready",), [review2_fallback.START_FAILED])])
def test_a_reviewer_whose_device_gave_it_no_vm_is_no_failed_start(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, steps: tuple[str, ...], reasons: list[str]
) -> None:
    """`START_FAILED_SQL` (ADR-2928): a start the hub ended `stalled` before its VM was ready says something about the
    device alone, so the task's next reviewer keeps the preferred model; one that stalled in its ready VM falls back."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _start_failed(keys, ops, task, session, "stalled", *steps)
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    kept = keys.rows("SELECT model_id FROM hub.session_combination WHERE session_id = %s", child)
    assert kept == ([] if reasons else [(ASTRA,)])
    assert [row[3] for row in _fallbacks(keys, task)] == reasons


def test_the_preferred_model_is_tried_again_once_the_reason_has_passed(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fallback decides one request: once the subscription is usable again, the next reviewer runs the preferred
    model, and the earlier fallback still lets the base's Review 2 count."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _used_up(keys)
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert _fallbacks(keys, task) == [(CODEX, ASTRA, FABLE, review2_fallback.QUOTA)]
    keys.execute("UPDATE hub.access_limit SET ended_at = until - interval '3 days'")
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT model_id FROM hub.session_combination WHERE session_id = %s", child) == [(ASTRA,)]
    assert len(_fallbacks(keys, task)) == 1


def test_a_parent_device_without_model_access_order_is_refused_as_before(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent's runner that does not take the hub's `child_model` would start a kept child on the requested model:
    the hub refuses instead of falling back there, and keeps no fallback."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [CAPACITY_MOVE], keys.device.id)
    operation, _answer = _review(ops, session, ASTRA)  # no record of the family: a fallback by `credential`
    assert ops.operation(operation)[:2] == ("rejected", "combination_unavailable")
    assert _fallbacks(keys, task) == []


# -- the gates ------------------------------------------------------------------------------------------------------


def _linked(keys: Keys, task: str) -> UUID:
    """A core pull request of DFXswiss/agent into `develop` (number 7) linked to `task`; its repository's ID."""
    desk = _desk(keys)
    now = desk.hub.clock()
    repo = UUID(new_id())
    keys.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues)"
        " VALUES (%s, %s, 'dfxswiss/agent', %s, %s, 0)",
        repo, desk.org, now, now,
    )  # fmt: skip
    keys.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, 7, %s, 'title', %s)",
        new_id(), desk.org, repo, task, now,
    )  # fmt: skip
    return repo


def _counts(models: tuple[str, ...], fallback: str | None) -> dict[str, str]:
    """The word of both review rules - the hub's (merge executor, auto-merge, Ready) and the device's (merge
    obligations) - for a Review 2 of `models` while the hub decided the preferred model."""
    words = {
        hub_review.review2_of("clear", _second(*models), ASTRA, head=HEAD, fallback=fallback),
        review_rule.review2_of("clear", _second(*models), ASTRA, head=HEAD, fallback=fallback),
    }
    assert len(words) == 1, words
    return {"word": words.pop()}


def test_the_gates_count_the_base_models_review_2_only_for_a_task_that_fell_back(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    repo = _linked(keys, task)
    # the owner holds a record of the family, so the task can start the preferred model (the second amendment of
    # 2026-12-23 decides the base's model for a task that cannot): before any fallback only the preferred model counts
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    with keys.hub.pool.connection() as connection:
        assert review2_fallback.for_pulls(connection, [(repo, 7)]) == frozenset()
    fallback = hub_policy.load().review2_fallback("DFXswiss/agent", "develop")
    assert fallback == FABLE
    assert _counts((FABLE,), None) == {"word": "model"}
    # the subscription is used up: the reviewer falls back, and the pull request with it
    _used_up(keys)
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    with keys.hub.pool.connection() as connection:
        assert review2_fallback.for_pulls(connection, [(repo, 7), (repo, 8)]) == frozenset({(repo, 7)})
    assert _counts((FABLE,), fallback) == {"word": "clean"}
    assert _counts((ASTRA,), fallback) == {"word": "clean"}  # the preferred model still counts
    assert _counts((ASTRA, FABLE), fallback) == {"word": "model"}  # mixed lanes never count
    assert _counts(("claude-opus-5-5",), fallback) == {"word": "model"}  # nor a third model
    # the hub's pull request rows count it as well (`pulls.store.counted_review`)
    review = a38_reviews.Review(run=2, head=HEAD, result="no_defect", defects=0, model=FABLE)
    assert not pulls_store.counted_review(review, ASTRA)
    assert pulls_store.counted_review(review, ASTRA, FABLE)


def test_the_newest_fallback_of_a_task_with_a_long_history(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2218: the device state and the merge obligations read the newest fallback of a task
    (`review2_fallback.of_tasks`) and of a pull request's tasks (`models_of_pulls`) by one probe per task that stops at
    the newest row, whatever the length of the task's history."""
    _accepted(monkeypatch, accepted=True)
    task, _session, _ops = _main(keys)
    repo = _linked(keys, task)
    now = _desk(keys).hub.clock()
    keys.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
        " SELECT gen_random_uuid(), %s, 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2',"
        " CASE WHEN n = 500 THEN 'no_device' ELSE 'quota' END, %s - (500 - n) * interval '1 second'"
        " FROM generate_series(1, 500) n",
        task,
        now,
    )
    with keys.hub.pool.connection() as connection:
        found = review2_fallback.of_tasks(connection, [task, UUID(new_id())])
        assert list(found) == [task]
        assert found[task]["reason"] == "no_device"
        assert review2_fallback.models_of_pulls(connection, [(repo, 7), (repo, 8)]) == {(repo, 7): FABLE}
    # one probe per task that stops at the newest row: a LIMIT per task, never a sort of the task's history
    assert "LIMIT 1" in review2_fallback.OF_TASKS
    assert "DISTINCT ON" not in review2_fallback.OF_TASKS


def test_a_task_that_cannot_start_the_preferred_model_has_the_base_model_decided_before_any_reviewer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 second amendment of 2026-12-23 (the owner's decision: "den Hub auf Fable zurückfallen lassen, wenn das
    Modell fehlt"): neither the organization nor the owner holds a record of the family, so before any reviewer is
    asked for, every gate counts the base's model for the task's pull request, the device state names it for the task,
    the coordinator's job names it, and nothing is recorded. Once a record arrives, the preferred model applies again
    without a change of code - the owner's own record as well as the organization's."""
    from agent_hub.coordinator import store as coordinator_store  # noqa: PLC0415
    from tests.platform.hub.models.test_review_child_org import _org_record  # noqa: PLC0415

    _accepted(monkeypatch, accepted=True)
    task, _session, _ops = _main(keys)
    repo = _linked(keys, task)

    def decided() -> tuple[Any, ...]:
        with keys.hub.pool.connection() as connection:
            return (
                review2_fallback.models_of_pulls(connection, [(repo, 7), (repo, 8)]),
                review2_fallback.task_models(connection, [task]),
                review2_fallback.models_of_tasks(connection, [task]),
                coordinator_store.unstartable_model(connection, "DFXswiss/agent", "develop", repo, 7),
                keys.state(keys.device)["review2_task_models"],
            )

    assert decided() == ({(repo, 7): FABLE}, {task: {ASTRA: FABLE}}, {task: FABLE}, FABLE, {task: {ASTRA: FABLE}})
    assert _counts((FABLE,), hub_policy.load().review2_fallback("DFXswiss/agent", "develop")) == {"word": "clean"}
    assert _fallbacks(keys, task) == []  # decided live, kept nowhere
    # the owner's own record: the preferred model applies again
    _record(keys, keys.bill.scene.writer.id, "openai_api_key")
    assert decided() == ({}, {}, {}, None, {})
    keys.execute(
        "DELETE FROM hub.credential WHERE owner_id = %s AND kind = 'openai_api_key'", keys.bill.scene.writer.id
    )
    assert decided()[0] == {(repo, 7): FABLE}
    # the organization's record of the family's subscription: the same
    _org_record(keys)
    assert decided() == ({}, {}, {}, None, {})


def test_the_device_state_names_the_base_model_inside_the_statement_of_the_fallbacks(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live read of the tasks that cannot start the preferred model costs the device state no statement of its own
    (`review2_fallback.OF_TASKS_LIVE` in place of `NO_ACCESS_OF_TASKS`, ADR-1191)."""
    _accepted(monkeypatch, accepted=True)
    task, _session, _ops = _main(keys)
    ran = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", ran)
    assert keys.state(keys.device)["review2_task_models"] == {task: {ASTRA: FABLE}}
    statements = ran.snapshot().statements  # one record per shape and owner, however often it ran
    live = review2_fallback.OF_TASKS_LIVE.format(flags=", CASE", joins="")  # with the column of the preferred model
    assert sum(item.count for item in statements if item.shape.text == timing.shape_of(live).text) == 1
    assert timing.shape_of(review2_fallback.NO_ACCESS_OF_TASKS).text not in [item.shape.text for item in statements]


def test_without_the_preferred_model_in_effect_no_task_is_named(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the release does not accept the program, the base's model is every pull request's decision anyway: the
    live read names no task and runs no statement."""
    _accepted(monkeypatch, accepted=False)
    task, _session, _ops = _main(keys)
    repo = _linked(keys, task)
    with keys.hub.pool.connection() as connection:
        assert review2_fallback.task_models(connection, [task]) == {}
        assert review2_fallback.unstartable_pulls(connection, [(repo, 7)]) == {}
    assert keys.state(keys.device)["review2_task_models"] == {}


def test_a_base_without_a_decided_preferred_model_has_no_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """`policy.fallback_of`: only while the preferred model is decided does a fallback widen what counts."""
    _accepted(monkeypatch, accepted=False)
    loaded = hub_policy.load()
    assert loaded.review2_model("DFXswiss/agent", "develop") == FABLE
    assert loaded.review2_fallback("DFXswiss/agent", "develop") is None
    assert loaded.review2_fallback("DFXswiss/agent", "staging") is None


def test_a_production_log_read_is_no_reason_and_an_old_logs_read_row_still_reads(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3 as amended on 2026-12-23 (the two programs are treated alike):
    a task that read production logs gets the preferred model's reviewer of the second program, and no fallback is
    kept. A row of the reason `logs_read` kept before the amendment is still read and named in the device state, so an
    older runner meets no unknown value (`review2_fallback.REASONS`)."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _logs_read(keys, task, session)
    operation, answer = _review(ops, session, *_instructed())
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(ASTRA,)]
    assert keys.rows("SELECT agent_program FROM hub.session_combination WHERE session_id = %s", child) == [(CODEX,)]
    assert _fallbacks(keys, task) == []
    assert review2_fallback.LOGS in review2_fallback.REASONS
    assert review2_fallback.LOGS not in review2_fallback.DECIDED
    with keys.hub.pool.connection() as connection, connection.transaction():
        old = review2_fallback.Fallback(model=FABLE, preferred=ASTRA, program=CODEX, reason=review2_fallback.LOGS)
        review2_fallback.record(connection, UUID(task), old, _desk(keys).hub.clock())
    assert keys.state(keys.device)["review2_fallbacks"][task]["reason"] == review2_fallback.LOGS


# -- the guard the task asked for -----------------------------------------------------------------------------------


@pytest.mark.parametrize("reason", REASONS)
def test_a_required_review_2_model_can_always_be_started_for_its_task(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """Whatever keeps the preferred model from a task, the task gets a reviewer, and the Review 2 of the model it runs
    counts for the task's pull request: a hub that requires a model it cannot start a reviewer with fails here (the
    defect of 2026-12-23: `combination_unavailable`, and no Review 2 that counts)."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    repo = _linked(keys, task)
    _cause(keys, ops, task, session, reason)
    operation, answer = _review(ops, session, *_instructed())
    state, code = ops.operation(operation)[:2]
    assert (state, code) == ("accepted", None), f"{reason}: the reviewer was {state} {code}"
    child = str(answer["child_session_id"])
    [(requested,)] = keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child)
    with keys.hub.pool.connection() as connection:
        fell_back = (repo, 7) in review2_fallback.for_pulls(connection, [(repo, 7)])
    fallback = hub_policy.load().review2_fallback("DFXswiss/agent", "develop") if fell_back else None
    assert _counts((str(requested),), fallback) == {"word": "clean"}, reason
