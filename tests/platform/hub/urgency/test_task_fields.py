"""U-HUB-urgency (ADR-1148 section 4 point 3): a change of a task's urgency through `PUT /v1/tasks/{task}/fields`
decides the access of the task's live main sessions again at once (trigger `urgency`), while the feature is on;
another change or the switch off decides nothing."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.config import HubConfig
from agent_hub.crypto.ids import uuid7
from agent_hub.features import Switches
from agent_hub.models import access
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import fields
from agent_hub.urgency import task_fields
from tests.platform.hub.models.support import Keys
from tests.platform.hub.urgency.support import started

Calls = list[tuple[list[UUID], str, Any]]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    """The decisions made again, recorded in place of `access.decide_again`."""
    found: Calls = []

    def decide_again(_connection: Any, sessions: list[UUID], _now: Any, *, trigger: str, effects: Any) -> list[UUID]:
        found.append((sessions, trigger, effects))
        return sessions

    monkeypatch.setattr(access, "decide_again", decide_again)
    return found


def _put(keys: Keys, task: str, **body: Any) -> None:
    response = keys.bill.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json=body)
    assert response.status_code == 200, response.text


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
    [(sessions, trigger, effects)] = calls
    assert sessions == sorted([UUID(main), UUID(other)])
    assert trigger == "urgency"
    assert isinstance(effects, Effects)
    # the same urgency again changes nothing; a change of another field decides nothing
    _put(keys, task, urgency="high")
    [(status,)] = keys.rows("SELECT status FROM hub.task WHERE id = %s", task)
    other_status = "todo" if status != "todo" else "inProgress"
    _put(keys, task, status=other_status)
    assert keys.rows("SELECT status FROM hub.task WHERE id = %s", task) == [(other_status,)]
    assert len(calls) == 1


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


def test_the_real_decision_runs_in_the_request(keys: Keys) -> None:
    """Without a stand-in: the decision made again runs in the request's transaction and the request succeeds."""
    task, main = started(keys)
    _put(keys, task, urgency="low")
    assert keys.rows("SELECT urgency FROM hub.task WHERE id = %s", task) == [("low",)]
    assert keys.rows("SELECT count(*) FROM hub.session WHERE id = %s", main) == [(1,)]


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
