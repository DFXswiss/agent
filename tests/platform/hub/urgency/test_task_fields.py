"""U-HUB-urgency (ADR-1148 section 4 point 3): a change of a task's urgency through `PUT /v1/tasks/{task}/fields`
decides the access of the task's live main sessions again at once (trigger `urgency`), while the feature is on;
another change or the switch off decides nothing."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.config import HubConfig
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import MODEL_ACCESS_ORDER
from agent_hub.features import Switches
from agent_hub.models import access
from agent_hub.notifications import signals as notifications
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import lock_task
from agent_hub.stream import publish
from agent_hub.tasks import fields
from agent_hub.urgency import signals as urgency_signals
from agent_hub.urgency import task_fields
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further, _read
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.urgency.support import kept_as_computed, started
from tests.platform.hub.usage.support import window

Calls = list[tuple[list[UUID], str, Any, str | None]]


@pytest.fixture(autouse=True)
def kept_now(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass of the job `urgency.sweep` right before each decision (`kept_as_computed`)."""
    kept_as_computed(keys, monkeypatch)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    """The decisions made again, recorded in place of `access.decide_again`: `(sessions, trigger, effects,
    raised_from)`."""
    found: Calls = []

    def decide_again(
        _connection: Any,
        sessions: list[UUID],
        _now: Any,
        *,
        trigger: str,
        effects: Any,
        notices: list[Any],
        raised_from: str | None,
        after_answer: bool,
    ) -> list[UUID]:
        assert notices == []  # the caller collects the notification rows of the decisions
        assert after_answer  # the worker's decision begins and ends holds (ADR-1148 section 4 point 4)
        found.append((sessions, trigger, effects, raised_from))
        return sessions

    monkeypatch.setattr(access, "decide_again", decide_again)
    return found


def _put(keys: Keys, task: str, **body: Any) -> None:
    """The request, and then the decision it left for after its answer (`agent_hub.urgency.signals`), run to its end
    on the notification worker bound to the running hub."""
    notifications.bind(keys.hub.app.state.hub)
    try:
        response = keys.bill.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json=body)
        assert response.status_code == 200, response.text
        notifications.wait()
    finally:
        notifications.bind(None)


def test_the_step_is_registered() -> None:
    assert task_fields.after_update in fields.hooks("after")


def test_a_changed_urgency_decides_the_live_main_sessions_again(keys: Keys, calls: Calls) -> None:
    task, main = started(keys)
    # another main session of the task, a subagent, an ended session and one not placed: only the live placed mains
    other = _session(keys, main)
    _session(keys, main, depth=1, parent_session_id=main, agent_path="9.1")
    _session(keys, main, state="stopped")
    _session(keys, main, device_id=None)
    _put(keys, task, urgency="high")
    [(sessions, trigger, effects, raised_from)] = calls
    assert sessions == sorted([UUID(main), UUID(other)])
    assert trigger == "urgency"
    assert isinstance(effects, Effects)
    # a raise from `normal`: the decisions carry the urgency before it
    assert raised_from == "normal"
    # the same urgency again changes nothing; a change of another field decides nothing
    _put(keys, task, urgency="high")
    [(status,)] = keys.rows("SELECT status FROM hub.task WHERE id = %s", task)
    other_status = "todo" if status != "todo" else "inProgress"
    _put(keys, task, status=other_status)
    assert keys.rows("SELECT status FROM hub.task WHERE id = %s", task) == [(other_status,)]
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("first", "then", "raised_from"),
    [
        ("normal", "low", None),  # lowered: no raise
        ("high", "normal", None),  # lowered
        ("low", "normal", "low"),  # raised back
        ("low", "urgent", "low"),  # raised to `urgent`
    ],
)
def test_only_a_raise_carries_the_urgency_before_it(
    keys: Keys, calls: Calls, first: str, then: str, raised_from: str | None
) -> None:
    task, _main = started(keys)
    keys.execute("UPDATE hub.task SET urgency = %s WHERE id = %s", first, task)
    _put(keys, task, urgency=then)
    assert [call[3] for call in calls] == [raised_from]


def test_the_step_hears_the_values_before_the_request(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The extension point names the stored value of each changed field before the request (`previous`)."""
    heard: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def step(*_args: Any, **named: Any) -> None:
        heard.append((dict(_args[2]), dict(named["previous"])))

    task, _main = started(keys)
    monkeypatch.setattr(fields, "hooks", lambda name: [step] if name == "after" else [])
    _put(keys, task, urgency="low")
    assert heard == [({"urgency": "low"}, {"urgency": "normal"})]


def test_a_task_without_a_live_main_session_decides_nothing(keys: Keys, calls: Calls) -> None:
    task, main = started(keys)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", main)
    _put(keys, task, urgency="low")
    assert calls == []


def test_switched_off_nothing_is_decided(keys: Keys, calls: Calls) -> None:
    config: HubConfig = keys.hub.config
    settings.bind(replace(config, features=Switches("stg")))
    task, _main = started(keys)
    _put(keys, task, urgency="urgent")
    assert calls == []
    # the step records no signal at all
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        held = lock_task(connection, task)
        assert held is not None
        actor: Any = None
        task_fields.after_update(
            connection, held, {"urgency": "high"}, keys.hub.clock(), actor, effects, previous={"urgency": "low"}
        )
    assert effects.signals == []


def test_the_request_only_records_the_signal(keys: Keys, calls: Calls) -> None:
    """ADR-1191 section 4 (accept and return): the step decides nothing in the request; it records the signal of the
    change, which the route sends after its commit - without a bound notification worker nothing is decided."""
    task, main = started(keys)
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        held = lock_task(connection, task)
        assert held is not None
        actor: Any = None
        for changed, before in (("high", "low"), ("low", "high")):
            task_fields.after_update(
                connection, held, {"urgency": changed}, keys.hub.clock(), actor, effects, previous={"urgency": before}
            )
    assert effects.signals == [
        (urgency_signals.CHANGED, {"task_id": held.id, "raised_from": "low"}),
        (urgency_signals.CHANGED, {"task_id": held.id, "raised_from": "none"}),
    ]
    response = keys.bill.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": "low"})
    assert response.status_code == 200, response.text
    assert calls == []
    assert keys.rows("SELECT count(*) FROM hub.session WHERE id = %s", main) == [(1,)]


def test_the_real_decision_runs_after_the_answer(keys: Keys) -> None:
    """Without a stand-in: the decision made again runs on the worker after the request, in a transaction of its own -
    it records the decision with the trigger `urgency`, and a raise whose threshold the figure reaches ends the hold at
    once (cause `urgency`)."""
    _further(keys, keys.bill.scene.writer.id, 95.0)  # 5 percent: below `normal` (6), at `high` (3) or above
    task, main = started(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER],
        main,
    )
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert lock_task(connection, task) is not None
        # the placement as a decision after the answer, which begins the hold (a request leaves it to the worker)
        access.decide_placed(connection, main, keys.hub.clock(), trigger=access.START, after_answer=True)
    assert keys.rows("SELECT release_cause FROM hub.urgency_hold WHERE session_id = %s", main) == [(None,)]
    keys.hub.clock.advance(60)
    _put(keys, task, urgency="high")
    assert keys.rows("SELECT urgency FROM hub.task WHERE id = %s", task) == [("high",)]
    assert keys.rows("SELECT trigger FROM hub.access_decision WHERE session_id = %s ORDER BY seq", main) == [
        (access.START,),
        ("urgency",),
    ]
    assert keys.rows("SELECT release_cause FROM hub.urgency_hold WHERE session_id = %s", main) == [("urgency",)]


def test_switched_off_before_the_worker_ran_nothing_is_decided(keys: Keys, calls: Calls) -> None:
    """The worker checks the switch again: off between the request and the decision, nothing is decided."""
    task, _main = started(keys)
    config: HubConfig = keys.hub.config
    settings.bind(replace(config, features=Switches("stg")))
    notifications.bind(keys.hub.app.state.hub)
    try:
        urgency_signals.on_changed(urgency_signals.CHANGED, {"task_id": task, "raised_from": "none"})
        notifications.wait()
    finally:
        notifications.bind(None)
    assert calls == []


@pytest.fixture
def worker(keys: Keys) -> Iterator[None]:
    """The notification subscribers work with the running hub's context (unbound again afterwards)."""
    notifications.bind(keys.hub.app.state.hub)
    yield
    notifications.wait()
    notifications.bind(None)


def test_a_move_by_a_changed_urgency_notifies_the_owner_after_the_commit(
    keys: Keys, worker: None, published: publish.MemoryPublisher
) -> None:
    """The urgency change decides again, and the session moves from the used-up further subscription to the owner's
    new API key: the audit `session.model_switched` and the row `model.switched` are written in the decision's
    transaction after the answer, and the row's frame reaches the owner after its commit (`agent_hub.urgency.signals`),
    as on every other path of a decision made again."""
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20.0)
    task, session = started(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER],
        session,
    )
    with keys.hub.pool.connection() as connection, connection.transaction():
        placed = access.decide_placed(connection, session, keys.hub.clock(), trigger=access.START)
    assert placed == access.Order("subscription", access.SHARED, record)
    _record(keys, writer, "anthropic_api_key")
    resets = format_time(keys.hub.clock() + timedelta(hours=3))
    _read(keys, record, writer, [window("five_hour", 100.0, resets)], keys.hub.clock())
    published.clear()
    _put(keys, task, urgency="high")
    notifications.wait()
    assert keys.rows("SELECT kind, source FROM hub.session_access WHERE session_id = %s", session) == [
        ("api_key", "own")
    ]
    [(switched,)] = keys.rows(
        "SELECT detail FROM hub.audit WHERE session_id = %s AND action = 'session.model_switched'", session
    )
    assert (switched["from_access"], switched["to_access"]) == ("operator", "api_key")
    [(row_id,)] = keys.rows(
        "SELECT id::text FROM hub.notification WHERE task_id = %s AND kind = 'model.switched' AND recipient_id = %s",
        task,
        writer,
    )
    # the decision's hint reaches the device after its commit, from the worker
    assert keys.device.id in [str(item.audience.id) for item in published.items() if item.frame == "reconcile"]
    frames = [item for item in published.items() if item.frame == "notification"]
    assert [(item.audience.id, item.data["kind"], item.data["notification_id"]) for item in frames] == [
        (UUID(writer), "model.switched", row_id)
    ]


def _session(keys: Keys, like: str, **columns: Any) -> str:
    """Another session of the task of `like`, with other columns of its row."""
    session = str(uuid7())
    keys.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, 'working', created_at FROM hub.session"
        " WHERE id = %s",
        session,
        like,
    )
    if columns:
        changes = ", ".join(f"{name} = %s" for name in columns)
        keys.execute(f"UPDATE hub.session SET {changes} WHERE id = %s", *columns.values(), session)
    return session
