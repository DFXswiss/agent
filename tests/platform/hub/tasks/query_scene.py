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


def build(desk: Desk, scene: dict[str, Any]) -> list[dict[str, Any]]:
    """Create the scene - `{topics, tasks: [{task_id, set, times: [created, updated], closed?, micros?}], links}` -
    in the test hub and answer the hub's rows of the workgroup, oldest first."""
    writer = desk.scene.writer
    for topic in scene["topics"]:
        _ok(
            writer.browser.post(
                "/v1/events", json={"events": [{"event": desk.scene.org_event(writer, "topic.profile", ref=topic)}]}
            )
        )
    for item in scene["tasks"]:
        task = item["task_id"]
        events = [desk.scene.wg_event(writer, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
        _ok(writer.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events}))
    for item in scene["tasks"]:
        task = item["task_id"]
        # one write per task; a row of the scene that names no person names none (an empty body is refused)
        fields = {"assignee_id": None, **real(desk, item["set"])}
        status = fields.pop("status", None)
        _ok(writer.browser.put(f"/v1/tasks/{task}/fields", json=fields))
        if status is not None:
            _ok(writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": status}))
    for index, (source, target, kind) in enumerate(scene["links"]):
        link = f"0193a000-0000-7000-8000-0000000002{index:02d}"
        body = {"link_id": link, "to_task_id": target, "kind": kind}
        _ok(writer.browser.post(f"/v1/tasks/{source}/links", json=body))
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
    listed = _ok(writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"limit": "200"}))
    return sorted(listed["tasks"], key=lambda row: int(row["number"]))


def at(desk: Desk, now: str) -> None:
    """Move the hub's clock to the time of the vector file (never back)."""
    seconds = (datetime.fromisoformat(now) - desk.hub.clock()).total_seconds()
    assert seconds >= 0, seconds
    desk.hub.clock.advance(seconds)
