"""U-HUB-modes: a session never switches the coordinator off while its task has an open pull request (`403
mode_stays_on`), by neither way - the route of its agent and the operation `task.mode` through the device; a person
does, and so does a session once no pull request is open (ADR-1417 addendum "A session leaves the mode on"). The timing
test measures both routes at the hub (ADR-1191)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import NUMBER, _on, _pull, _set
from tests.platform.hub.modes.test_routes import _delete, _device_put, _put, _register, _session_agent
from tests.platform.hub.monitorops.test_notices_timing import _measure
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import audit_rows

MODE = "coordinator"
OTHERS = 200_000
"""Open pull requests of other links in the hub's state, beside the measured tasks' own."""
CLOSED = 2_000
"""Closed pull requests of the measured task without an open one: the read looks at every one of them."""
_PULLS = (
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT gen_random_uuid(), %s,"
    " %s, n, 'Invented change', 'dev-one', true, %s, 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
    " false, now(), 'reconcile' FROM generate_series(%s::int, %s::int) n"
)
_LINKS = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
    " SELECT gen_random_uuid(), %s, %s, n, coalesce(%s::uuid, gen_random_uuid()), 'title', now()"
    " FROM generate_series(%s::int, %s::int) n"
)
"""The links of the task given, or of a task of its own each."""
_EACH_ROW = (
    ("core_pull", "core_pull_claimed"),
    ("core_pull_task", "core_pull_task_claims"),
    ("core_pull_task", "core_pull_task_link_pull"),
)
"""The triggers that read other tables once per row: off while the crowd is seeded, as in
`tests/platform/hub/automerge/test_opt_out_timing.py` (its 200,000 rows took longer than the test may)."""


def _state(ops: Ops, task: str) -> str:
    [(state,)] = ops.desk.rows("SELECT state FROM hub.task_mode WHERE task_id = %s AND mode = %s", task, MODE)
    return str(state)


def _refused(answer: Any) -> None:
    assert (answer.status_code, answer.json()["error"]) == (403, "mode_stays_on"), answer.text


def test_no_session_switches_the_coordinator_off_with_an_open_pull_request(ops: Ops) -> None:
    task, session = _on(ops)
    repo = _pull(ops, task)
    agent = _session_agent(ops, session).client(ops.hub)
    operation = _register(ops, session, ops.scene.writer.id)
    _refused(_delete(ops, task, MODE, client=agent))
    _refused(_device_put(ops, task, operation, on=False, mode=MODE))
    assert (_state(ops, task), audit_rows(ops.desk, "task.mode_off")) == ("on", [])  # nothing changed
    # the operation is still open: once the pull request is merged, the same one switches the mode off
    _set(ops, repo, state="merged")
    assert _device_put(ops, task, operation, on=False, mode=MODE).json() == {"mode": None}
    assert audit_rows(ops.desk, "task.mode_off")[0][3]["reason"] == "session"
    # off already: a repetition stays an unchanged answer, also with an open pull request
    _set(ops, repo, state="open")
    assert _device_put(ops, task, operation, on=False, mode=MODE).status_code == 200
    assert _delete(ops, task, MODE, client=agent).status_code == 200
    assert len(audit_rows(ops.desk, "task.mode_off")) == 1


@pytest.mark.parametrize("agent", [False, True], ids=["browser", "agent"])
def test_a_person_still_switches_it_off(ops: Ops, agent: bool) -> None:
    task, _session = _on(ops)
    _pull(ops, task)
    client = stored_agent(ops.hub, uuid.UUID(ops.scene.writer.id)).client(ops.hub) if agent else None
    assert _delete(ops, task, MODE, client=client).status_code == 200
    assert _state(ops, task) == "off"
    assert audit_rows(ops.desk, "task.mode_off")[0][3]["reason"] == "person"


def test_only_the_coordinator_and_only_the_tasks_own_open_pull_requests_count(ops: Ops) -> None:
    task, session = _on(ops)
    agent = _session_agent(ops, session).client(ops.hub)
    # another mode of the same task
    repo = _pull(ops, task)
    assert _put(ops, task).status_code == 200
    assert _delete(ops, task, client=agent).status_code == 200
    # a repository the mode does not drive
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    assert _delete(ops, task, MODE, client=agent).status_code == 200
    # the pull request of another task
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", repo)
    other, _other_session = _on(ops)
    assert _delete(ops, other, MODE, client=agent).status_code == 200


@pytest.mark.timing
def test_switching_off_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both routes refused, and the session's switch-off of a task whose `CLOSED` pull requests are all merged, beside
    `OTHERS` open ones of other tasks."""
    task, session = _on(ops)
    repo = _pull(ops, task)
    finished, finished_session = _on(ops)
    first, crowd = NUMBER + 1, NUMBER + 1 + CLOSED
    owner.execute(_PULLS, (ops.desk.org, repo, "merged", "d" * 40, first, crowd - 1))
    owner.execute(_LINKS, (ops.desk.org, repo, finished, first, crowd - 1))
    for table, trigger in _EACH_ROW:
        owner.execute(f"ALTER TABLE hub.{table} DISABLE TRIGGER {trigger}")
    owner.execute(_PULLS, (ops.desk.org, repo, "open", "d" * 40, crowd, crowd + OTHERS - 1))
    owner.execute(_LINKS, (ops.desk.org, repo, None, crowd, crowd + OTHERS - 1))
    for table, trigger in _EACH_ROW:
        owner.execute(f"ALTER TABLE hub.{table} ENABLE TRIGGER {trigger}")
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_task")
    agent = _session_agent(ops, session).client(ops.hub)
    operation = _register(ops, session, ops.scene.writer.id)
    closing = _register(ops, finished_session, ops.scene.writer.id)

    def off() -> None:
        assert _device_put(ops, finished, closing, on=False, mode=MODE).status_code == 200

    def on() -> None:
        assert _put(ops, finished, MODE).status_code == 200

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "DELETE /v1/tasks/{task}/modes/{mode} (refused)": (
            lambda: _refused(_delete(ops, task, MODE, client=agent)),
            lambda: None,
        ),
        "PUT /v1/device/tasks/{task}/modes/{mode} (refused)": (
            lambda: _refused(_device_put(ops, task, operation, on=False, mode=MODE)),
            lambda: None,
        ),
        "PUT /v1/device/tasks/{task}/modes/{mode} (off)": (off, on),
    }
    _measure(ops, monkeypatch, routes)
