"""The scene of the shared vectors `contracts/vectors/query/evaluate.json` in the real hub (ADR-906 section 6; work
package WM-10).

The vector file holds task rows as the hub answers them, with the sealed values a client opens beside each, and for
every case the rows a condition selects. The clients evaluate the cases over the rows of the file; the hub must
select the same rows from its tables. `build` therefore creates the rows of the file in the test hub - the tasks by
their IDs, in their order, so that their numbers are those of the file; their fields through the hub's own route;
their links; and their times, which no route sets, directly in the table, with microseconds beyond the milliseconds
of the file, as the hub's clock stores them - and answers the hub's rows, which the test compares with the file's.

The file names the people and the workgroup by placeholders (`WG`, `U1`, `U2`): `real` puts the IDs of the test
scene in their place.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.tasks.support import Desk

VECTORS = CONTRACTS / "vectors" / "query"
WG, U1, U2 = (
    "0193a000-0000-7000-8000-0000000000a1",
    "0193a000-0000-7000-8000-0000000000b1",
    "0193a000-0000-7000-8000-0000000000b2",
)
ROW_KEYS = (
    "task_id",
    "number",
    "wg_id",
    "topic_id",
    "status",
    "urgency",
    "assignee_id",
    "owner_id",
    "created_at",
    "last_activity_at",
    "closed_at",
    "state",
    # the three columns of workflows (ADR-906 section 1, WM-02), answered while the hub serves work management
    "status_id",
    "resolution_id",
    "status_at",
    # the type, the parent, the colour, the epic and the key of a task (ADR-906 section 2, WM-03), likewise
    "issue_type",
    "type_id",
    "parent_id",
    "color",
    "epic_id",
    "key",
    # the two estimates and the time spent of a task (ADR-906 section 9, WM-16b), likewise
    "time",
    # the start and the due date of a task (ADR-906 section 5, WM-09), likewise
    "start_date",
    "due_date",
    # the sprint and the story points of a task (ADR-906 section 4, WM-07), likewise
    "sprint_id",
    "points",
)
ATTENTION_KEYS = ("overview", "situation")


def load(name: str) -> Any:
    """A vector file of `contracts/vectors/query/`."""
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


def real(desk: Desk, value: Any) -> Any:
    """`value` of the vector file with the IDs of the test scene instead of the placeholders."""
    text = json.dumps(value)
    for placeholder, found in ((WG, desk.wg), (U1, desk.scene.writer.id), (U2, desk.scene.reader.id)):
        text = text.replace(placeholder, found)
    return json.loads(text)


def placeholders(desk: Desk, value: Any) -> Any:
    """`value` of the hub with the placeholders of the vector file instead of the IDs of the test scene."""
    text = json.dumps(value)
    for placeholder, found in ((WG, desk.wg), (U1, desk.scene.writer.id), (U2, desk.scene.reader.id)):
        text = text.replace(found, placeholder)
    return json.loads(text)


def carried(row: dict[str, Any]) -> dict[str, Any]:
    """What a task row of the hub carries of the query fields (`QueryField.row`), in the form of the vector file."""
    attention = row["attention"]
    return {
        **{key: row[key] for key in ROW_KEYS},
        "attention": None if attention is None else {key: attention[key] for key in ATTENTION_KEYS},
    }


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def _workflows(desk: Desk, scene: dict[str, Any]) -> None:
    """The workflows of the scene with the topics that use them, and its resolutions, through the hub's routes by an
    admin (ADR-906 section 1)."""
    admin, org = desk.scene.admin, desk.org
    for workflow in scene.get("workflows", []):
        body = {"expected_version": 0, "statuses": workflow["statuses"], "transitions": workflow["transitions"]}
        _ok(admin.browser.put(f"/v1/orgs/{org}/workflows/{workflow['workflow_id']}", json=body))
        for topic in workflow["topics"]:
            put = {"workflow_id": workflow["workflow_id"], "mapping": {}}
            _ok(admin.browser.put(f"/v1/orgs/{org}/topics/{topic}/workflow", json=put))
    for position, resolution in enumerate(scene.get("resolutions", [])):
        _ok(admin.browser.put(f"/v1/orgs/{org}/resolutions/{resolution}", json={"position": position}))
    # the own issue types of the scene (ADR-906 section 2)
    for kind in scene.get("issue_types", []):
        body = {"level": kind["level"], "icon": kind["icon"]}
        _ok(admin.browser.put(f"/v1/orgs/{org}/issue-types/{kind['type_id']}", json=body))


def _sprints(desk: Desk, scene: dict[str, Any]) -> None:
    """The Scrum boards of the scene by an admin and their sprints by a member, a sprint with days started (ADR-906
    section 4, WM-07), before the tasks are planned into them."""
    found = scene.get("sprints", {"boards": [], "sprints": []})
    admin, writer, org = desk.scene.admin, desk.scene.writer, desk.org
    for board in found["boards"]:
        columns = [
            {"column_id": column, "statuses": [status]}
            for column, status in zip(board["columns"], ("todo", "inProgress", "completed"), strict=True)
        ]
        body = {"expected_version": 0, "topic_id": board["topic_id"], "mode": "scrum", "swimlane": "none"}
        _ok(admin.browser.put(f"/v1/orgs/{org}/boards/{board['board_id']}", json={**body, "columns": columns}))
    for sprint in found["sprints"]:
        _ok(writer.browser.put(f"/v1/orgs/{org}/sprints/{sprint['sprint_id']}", json={"board_id": sprint["board_id"]}))
        if "start" in sprint:
            days = {"start_date": sprint["start"][0], "end_date": sprint["start"][1]}
            _ok(writer.browser.post(f"/v1/orgs/{org}/sprints/{sprint['sprint_id']}/start", json=days))


def build(desk: Desk, scene: dict[str, Any]) -> list[dict[str, Any]]:
    """Create the scene - `{topics, workflows?, resolutions?, tasks: [{task_id, set, times: [created, updated],
    closed?, micros?, status_at?, status_micros?}], links, worklogs?: [{task_id, seconds, voided?}]}` - in the test
    hub and answer the hub's rows of the workgroup, oldest first."""
    writer = desk.scene.writer
    for topic in scene["topics"]:
        _ok(
            writer.browser.post(
                "/v1/events", json={"events": [{"event": desk.scene.org_event(writer, "topic.profile", ref=topic)}]}
            )
        )
    _workflows(desk, scene)
    _sprints(desk, scene)
    for item in scene["tasks"]:
        task = item["task_id"]
        events = [desk.scene.wg_event(writer, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
        _ok(writer.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events}))
    for item in scene["tasks"]:
        task = item["task_id"]
        # one write per task; a row of the scene that names no person names none (an empty body is refused)
        fields = {"assignee_id": None, **real(desk, item["set"])}
        status = fields.pop("status", None)
        # an own status and a resolution are written after the category they belong to
        own = {key: fields.pop(key) for key in ("status_id", "resolution_id") if key in fields}
        _ok(writer.browser.put(f"/v1/tasks/{task}/fields", json=fields))
        if status is not None:
            _ok(writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": status}))
        if own:
            _ok(writer.browser.put(f"/v1/tasks/{task}/fields", json=own))
    for index, (source, target, kind) in enumerate(scene["links"]):
        link = f"0193a000-0000-7000-8000-0000000002{index:02d}"
        body = {"link_id": link, "to_task_id": target, "kind": kind}
        _ok(writer.browser.post(f"/v1/tasks/{source}/links", json=body))
    for index, item in enumerate(scene.get("worklogs", [])):
        # the work logs of the scene (ADR-906 section 9), the remaining estimate left as the scene sets it; a voided
        # one counts nowhere
        worklog = f"0193a000-0000-7000-8000-0000000005{index:02d}"
        body = {"worklog_id": worklog, "started_at": "2026-11-20T08:00:00.000Z", "seconds": item["seconds"]}
        _ok(writer.browser.post(f"/v1/tasks/{item['task_id']}/worklogs", json={**body, "adjust": "leave"}))
        if item.get("voided"):
            _ok(writer.browser.post(f"/v1/tasks/{item['task_id']}/worklogs/{worklog}/void", json={}))
    for item in scene["tasks"]:
        # the table holds microseconds, the rows the hub answers milliseconds: `micros` are the microseconds a stored
        # time has beyond the millisecond of the file (created, last activity, closed)
        beyond = [timedelta(microseconds=value) for value in item.get("micros", [0, 0, 0])]
        created, updated = (datetime.fromisoformat(text) for text in item["times"])
        desk.execute(
            "UPDATE hub.task SET created_at = %s, last_activity_at = %s WHERE id = %s",
            created + beyond[0],
            updated + beyond[1],
            item["task_id"],
        )
        if "closed" in item:
            closed = datetime.fromisoformat(item["closed"]) + beyond[2]
            desk.execute("UPDATE hub.task SET closed_at = %s WHERE id = %s", closed, item["task_id"])
        if "status_at" in item:
            # the time of the last status change, like the other times (the row's trigger keeps a time that a
            # statement sets itself)
            changed = datetime.fromisoformat(item["status_at"]) + timedelta(microseconds=item.get("status_micros", 0))
            desk.execute("UPDATE hub.task SET status_at = %s WHERE id = %s", changed, item["task_id"])
    # the topics whose keys are started, once the tasks have their times: numbered by creation (ADR-906 section 2)
    for topic in scene.get("keys", []):
        _ok(desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/topics/{topic}/keys/start", json={}))
    listed = _ok(writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"limit": "200"}))
    return sorted(listed["tasks"], key=lambda row: int(row["number"]))


def at(desk: Desk, now: str) -> None:
    """Move the hub's clock to the time of the vector file (never back)."""
    seconds = (datetime.fromisoformat(now) - desk.hub.clock()).total_seconds()
    assert seconds >= 0, seconds
    desk.hub.clock.advance(seconds)
