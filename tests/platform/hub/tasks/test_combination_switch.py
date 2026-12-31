"""U-HUB-tasks (ADR-1027): the feature `multi_agent` switched off - everything as before.

While the feature is off (`agent_hub.features.MULTI_AGENT`, the test hub's `switched_off`) `PUT
/v1/workgroups/{wg}/agent-default` does not exist (`404 not_found` like any path no route serves), `GET
/v1/workgroups/{wg}` names neither `agent_default` nor `agent_combinations`, `POST /v1/tasks` refuses a combination
of another program with `409 combination_unavailable` (`feature_off`) and the combination fields otherwise at their
pointers, and a new task is stored and answered without a combination: it runs as every task ran
before. While it is on (the test hub's own state) the same requests take the combination.

Either way the row of every task names its agent program (`agent_program`, contracts/changes/TASK-AGENT-PROGRAM.md):
the one of its combination, else the one the hub's placement derives for a task without one. The hub stores it with
the task (`hub.task.agent_program`) and reads it from there.
"""

from __future__ import annotations

from typing import Any

from agent_hub.scheduler import sessionvms
from agent_hub.sessions import rows
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.seeding import storing
from tests.platform.hub.tasks.support import Desk

NO_CONTRACT = {"extensions": {"contract": False}}
CODEX = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key"}
CLAUDE = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "api_key"}


def _create(desk: Desk, **extra: Any) -> Any:
    writer, task = desk.scene.writer, new_id()
    body = {"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), **extra}
    return writer.browser.post("/v1/tasks", json=body, **NO_CONTRACT)


def _programs(desk: Desk, task: str) -> list[Any]:
    """`agent_program` of the task wherever its row is answered (contracts/changes/TASK-AGENT-PROGRAM.md): the task
    itself, the list of its workgroup and the row every frame of the task carries (`rows.task_json`)."""
    reader = desk.scene.reader.browser
    one = reader.get(f"/v1/tasks/{task}")
    listed = reader.get(f"/v1/workgroups/{desk.wg}/tasks", params={"limit": "200"})
    assert (one.status_code, listed.status_code) == (200, 200), (one.text, listed.text)
    [row] = [row for row in listed.json()["tasks"] if row["task_id"] == task]
    with storing(desk.hub.pool) as connection:
        frame = rows.task_json(connection, task)
    assert frame is not None
    return [one.json()["task"]["agent_program"], row["agent_program"], frame["agent_program"]]


@switched_off
def test_off_nothing_of_the_combinations_exists(desk: Desk) -> None:
    admin = desk.scene.admin
    put = admin.browser.put(f"/v1/workgroups/{desk.wg}/agent-default", json=CODEX, **NO_CONTRACT)
    assert (put.status_code, put.json()) == (404, {"error": "not_found"})
    found = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}").json()
    assert "agent_default" not in found
    assert "agent_combinations" not in found
    assert "agent_program_choice" not in found
    # another program: never silently changed to the first one (ADR-1027 section 8)
    refused = _create(desk, **CODEX)
    assert (refused.status_code, refused.json()) == (
        409,
        {"error": "combination_unavailable", "detail": {"reason": "feature_off"}},
    )
    # the first program, or a value that is no program: the fields do not exist
    for extra in (CLAUDE, {"agent_program": "other"}, {"access_kind": "api_key"}):
        unknown = _create(desk, **extra)
        assert unknown.status_code == 400, extra
        assert unknown.json()["detail"]["pointers"] == [f"/{name}" for name in extra]
    desk.online(desk.scene.device)
    created = _create(desk)
    assert created.status_code == 200, created.text
    assert "combination" not in created.json()["task"]
    assert desk.rows("SELECT count(*) FROM hub.task_combination") == [(0,)]
    assert desk.rows("SELECT count(*) FROM hub.wg_agent_default") == [(0,)]
    # the task without a combination still names its program: the one the placement of its sessions derives
    task = created.json()["task"]["task_id"]
    with storing(desk.hub.pool) as connection:
        placed = sessionvms.program_of(connection, task)
    assert _programs(desk, task) == [placed] * 3
    # and it is stored with the task, which got no combination for it (migration 20261231053644_task_agent_program)
    assert desk.rows("SELECT agent_program FROM hub.task WHERE id = %s", task) == [(placed,)]
    assert desk.rows("SELECT count(*) FROM hub.task_combination") == [(0,)]


def test_on_the_same_requests_take_the_combination(desk: Desk) -> None:
    found = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}").json()
    assert found["agent_default"]["agent_program"] == "auto"
    assert len(found["agent_combinations"]) == 7
    put = desk.scene.admin.browser.put(f"/v1/workgroups/{desk.wg}/agent-default", json=CODEX)
    assert put.status_code == 200, put.text
    created = _create(desk)
    assert created.status_code == 200, created.text
    assert created.json()["task"]["combination"] == {**CODEX, "model_id": None}
    # every answer with the task's row names the program of its combination
    task = created.json()["task"]["task_id"]
    assert _programs(desk, task) == [CODEX["agent_program"]] * 3
    assert desk.rows("SELECT agent_program FROM hub.task WHERE id = %s", task) == [(CODEX["agent_program"],)]
