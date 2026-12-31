"""U-HUB-monitor: the records, routes, device state section and sweep of monitors (ADR-940; `agent_hub.monitor`)."""

from __future__ import annotations

import base64
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.events import paging
from agent_hub.monitor import jobs, routes, rules, store
from agent_hub.monitor.routes import LIST_MAX
from agent_hub.notifications import view
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.held_lock import brief, held, passes_until, queued
from tests.platform.hub.kept import history
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows, frames


def _digest(name: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(name.encode()).digest()).decode().rstrip("=")


def _monitor(ops: Ops, task: str, client: Any = None) -> Any:
    return (client or ops.scene.writer.browser).get(f"/v1/tasks/{task}/monitor")


def _now(ops: Ops) -> datetime:
    """The hub's fixed clock (the routes' time)."""
    now: datetime = ops.hub.app.state.hub.clock()
    return now


def _put(ops: Ops, task: str, body: dict[str, Any], client: Any = None, *, contract: bool = True) -> Any:
    return (client or ops.scene.writer.browser).put(
        f"/v1/tasks/{task}/monitor", json=body, extensions={"contract": contract}
    )


def _on(ops: Ops) -> tuple[str, str]:
    task, session = ops.session()
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    return task, session


def _checked(ops: Ops, task: str, version: int = 1) -> None:
    """The check of `version` published (the operation `monitor.set_check` is P2's; the row is what it writes)."""
    assert _put(ops, task, {"interval_s": 60}).status_code == 200
    ops.desk.execute("UPDATE hub.monitor SET check_version = %s WHERE task_id = %s", version, task)


def _sweep(ops: Ops, now: datetime) -> int:
    return jobs.sweep(SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=ops.hub.app.state.hub.config))


def _section(ops: Ops, device: Any = None) -> dict[str, Any]:
    response = ops.fleet.client(device or ops.device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json()["monitor"])


def _report(ops: Ops, task: str, run: str, *, device: Any = None, contract: bool = True, **body: Any) -> Any:
    started = _now(ops) - timedelta(seconds=5)
    payload = {
        "outcome": "ok",
        "started_at": format_time(started),
        "ended_at": format_time(started + timedelta(seconds=2)),
        "hits": [],
        "operations": 2,
        "result_sealed": "AAEC",
        "state_sealed": "AAEC",
        **body,
    }
    client = ops.fleet.client(device or ops.device)
    return client.put(f"/v1/device/tasks/{task}/monitor/runs/{run}", json=payload, extensions={"contract": contract})


def _hit(name: str, severity: str = "warn", text: str = "t") -> dict[str, str]:
    return {"digest": _digest(name), "fingerprint": _digest(name + text + severity), "severity": severity}


def _at(ops: Ops, now: datetime) -> None:
    """Move the hub's fixed clock (the routes' time) forward to `now`."""
    clock = ops.hub.app.state.hub.clock
    if now > clock():
        clock.advance((now - clock()).total_seconds())


def _run(ops: Ops, task: str, now: datetime) -> str:
    """Sweep at `now` (the routes' clock moved there too) and give the run it ordered for the task."""
    _at(ops, now)
    _sweep(ops, now)
    [row] = ops.desk.rows("SELECT id FROM hub.monitor_run WHERE task_id = %s AND state = 'ordered'", task)
    return str(row[0])


def _state(ops: Ops, task: str) -> tuple[str, str | None]:
    [row] = ops.desk.rows("SELECT state, reason FROM hub.monitor WHERE task_id = %s", task)
    return row[0], row[1]


def _alerts(ops: Ops, task: str) -> list[str]:
    rows = ops.desk.rows("SELECT ref FROM hub.notification WHERE kind = 'monitor.alert' AND task_id = %s", task)
    return sorted(row[0] for row in rows)


def test_a_task_without_the_mode_has_no_monitor(ops: Ops) -> None:
    task, _session = ops.session()
    assert _monitor(ops, task).status_code == 404
    assert _monitor(ops, new_id()).status_code == 404
    assert _monitor(ops, "not-an-id").status_code == 404
    refused = _put(ops, task, {"paused": True})
    assert (refused.status_code, refused.json()["detail"]) == (409, {"reason": "monitor_off"})
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor") == [(0,)]


def test_a_read_shows_the_defaults_and_writes_nothing(ops: Ops) -> None:
    task, _session = _on(ops)
    response = _monitor(ops, task, ops.scene.reader.browser)
    assert response.status_code == 200, response.text
    record = response.json()["monitor"]
    assert (record["state"], record["interval_s"], record["wakes_per_hour"], record["check_version"]) == (
        "running",
        rules.DEFAULT_INTERVAL_S,
        rules.DEFAULT_WAKES_PER_HOUR,
        None,
    )
    assert (record["last_run"], record["open_hits"], record["wakes_last_hour"], record["cost_today_micro_usd"]) == (
        None,
        [],
        0,
        0,
    )
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor") == [(0,)]


def test_a_writer_changes_pauses_and_resumes(ops: Ops, published: MemoryPublisher) -> None:
    task, _session = _on(ops)
    assert _put(ops, task, {}, contract=False).status_code == 400
    assert _put(ops, task, {"interval_s": 59}, contract=False).status_code == 400
    assert _put(ops, task, {"paused": True}, ops.scene.reader.browser).status_code == 403
    published.clear()
    changed = _put(ops, task, {"interval_s": 300, "wakes_per_hour": 2, "daily_cost_cap_micro_usd": 5})
    assert changed.status_code == 200, changed.text
    record = changed.json()["monitor"]
    assert (record["interval_s"], record["wakes_per_hour"], record["daily_cost_cap_micro_usd"]) == (300, 2, 5)
    assert [str(item.audience.id) for item in published.items() if item.frame == "reconcile"] == [ops.scene.device.id]
    assert _put(ops, task, {"interval_s": 300}).status_code == 200  # unchanged: no audit row
    paused = _put(ops, task, {"paused": True}).json()["monitor"]
    assert (paused["state"], paused["reason"]) == ("paused", "person")
    assert _put(ops, task, {"paused": True}).json()["monitor"]["state"] == "paused"
    resumed = _put(ops, task, {"paused": False}).json()["monitor"]
    # no run ever started: the resume writes no start time (the next run is due at once by `cap_since`, rules.due)
    assert (resumed["state"], resumed["reason"], resumed["last_started_at"]) == ("running", None, None)
    [cap_since] = ops.desk.rows("SELECT cap_since FROM hub.monitor WHERE task_id = %s", task)
    assert cap_since == (_now(ops),)
    assert _put(ops, task, {"paused": False}).status_code == 200
    updates = [row[3] for row in audit_rows(ops.desk, "monitor.update")]
    assert updates == [
        {"interval_s": 300, "wakes_per_hour": 2, "daily_cost_cap_micro_usd": 5},
        {"paused": True},
        {"paused": False},
    ]
    states = [row[3] for row in audit_rows(ops.desk, "monitor.state")]
    assert [(item["state"], item["reason"]) for item in states] == [("paused", "person"), ("running", None)]
    assert _alerts(ops, task) == []  # a person's pause and resume send no notice
    kept = history(ops.hub.pool, "monitor")
    assert {row[2].get("state") for row in kept if "state" in row[2]} == {"running", "paused"}
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    off = _monitor(ops, task).json()["monitor"]
    assert (off["state"], off["reason"]) == ("off", None)
    assert _put(ops, task, {"paused": True}).status_code == 409


def test_the_list_holds_the_monitors_the_user_reads(ops: Ops) -> None:
    task, _session = _on(ops)
    _checked(ops, task)
    other, _other = _on(ops)
    _checked(ops, other)
    listed = ops.scene.reader.browser.get("/v1/monitors")
    assert listed.status_code == 200, listed.text
    assert [item["task_id"] for item in listed.json()["monitors"]] == [other, task]
    assert (listed.json()["total"], listed.json()["truncated"]) == (2, False)
    ops.desk.execute("UPDATE hub.monitor SET wg_id = wg_id")  # nothing to hide: the stranger reads no workgroup
    assert ops.scene.stranger.browser.get("/v1/monitors").json() == {
        "monitors": [],
        "total": 0,
        "by_state": {"running": 0, "degraded": 0, "stale": 0, "paused": 0, "off": 0},
        "truncated": False,
    }


def _monitor_rows(ops: Ops, tasks: list[str], state: str) -> None:
    """Monitor records of `tasks` in `state`, inserted as the volume data set inserts them (no mode row: unless the
    task's mode is on, the hub names them `off`)."""
    now = _now(ops)
    with ops.hub.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour,"
            " daily_cost_cap_micro_usd, state_at, created_at, updated_at) SELECT id, org_id, wg_id, %s, 180, 6,"
            " 10000000, %s, %s, %s FROM hub.task WHERE id = %s",
            [(state, now, now, now, task) for task in tasks],
        )


def _second_wg(ops: Ops) -> str:
    """A workgroup of the scene's organization that the writer writes and the reader cannot read."""
    scene, wg = ops.scene, new_id()
    scene.draft.add("wg_create", scene.admin, wg=wg, epoch=1)
    scene.draft.add("grant", scene.admin, subject=scene.writer.id, wg=wg, access="write")
    response = scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", wg, 1, [scene.admin, scene.writer]))
    assert response.status_code == 200, response.text
    return str(wg)


def test_the_list_counts_the_readable_monitors_per_state(ops: Ops) -> None:
    paused, _session = _on(ops)
    assert _put(ops, paused, {"paused": True}).status_code == 200
    off, _off = _on(ops)
    _checked(ops, off)
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{off}/modes/monitor").status_code == 200
    stale, _stale = _on(ops)
    _checked(ops, stale)
    ops.desk.execute("UPDATE hub.monitor SET state = 'stale' WHERE task_id = %s", stale)
    hidden = ops.scene.new_task(_second_wg(ops))
    _monitor_rows(ops, [hidden], "stale")
    read = ops.scene.reader.browser.get("/v1/monitors").json()
    assert sorted(item["task_id"] for item in read["monitors"]) == sorted([paused, off, stale])
    # the monitor of a task the reader cannot read is neither listed nor counted
    assert (read["total"], read["truncated"]) == (3, False)
    assert read["by_state"] == {"running": 0, "degraded": 0, "stale": 1, "paused": 1, "off": 1}
    written = ops.scene.writer.browser.get("/v1/monitors").json()
    assert sorted(item["task_id"] for item in written["monitors"]) == sorted([paused, off, stale, hidden])
    # its mode is off: `off`, as the monitor route names it
    assert (written["total"], written["by_state"]["stale"], written["by_state"]["off"]) == (4, 1, 2)


def test_the_task_row_names_the_state_of_its_monitor(ops: Ops) -> None:
    plain, _plain = ops.session()
    virtual, _virtual = _on(ops)
    paused, _paused = _on(ops)
    assert _put(ops, paused, {"paused": True}).status_code == 200
    off, _off = _on(ops)
    _checked(ops, off)
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{off}/modes/monitor").status_code == 200
    response = ops.scene.reader.browser.get(f"/v1/workgroups/{ops.scene.wg}/tasks")
    assert response.status_code == 200, response.text
    rows = {row["task_id"]: row for row in response.json()["tasks"]}
    states = {task: row.get("monitor_state") for task, row in rows.items()}
    # as the monitor route names it: the defaults while no record is written, `off` once the mode is off
    assert {task: states[task] for task in (plain, virtual, paused, off)} == {
        plain: None,
        virtual: "running",
        paused: "paused",
        off: "off",
    }
    assert "monitor_state" not in rows[plain]  # a task that never had the mode has no field
    for task in (virtual, paused, off):
        assert states[task] == _monitor(ops, task, ops.scene.reader.browser).json()["monitor"]["state"]
    assert ops.scene.reader.browser.get(f"/v1/tasks/{paused}").json()["task"]["monitor_state"] == "paused"


def test_the_list_holds_a_monitor_without_a_record_as_the_task_rows_name_it(ops: Ops) -> None:
    virtual, _virtual = _on(ops)  # the mode on, no record written yet
    paused, _paused = _on(ops)
    assert _put(ops, paused, {"paused": True}).status_code == 200
    off, _off = _on(ops)
    _checked(ops, off)
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{off}/modes/monitor").status_code == 200
    plain, _plain = ops.session()
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor WHERE task_id = %s", virtual) == [(0,)]
    body = ops.scene.reader.browser.get("/v1/monitors").json()
    items = {item["task_id"]: item for item in body["monitors"]}
    assert sorted(items) == sorted([virtual, paused, off])
    # the defaults of a monitor without a record, as the task page shows them
    assert items[virtual] == _monitor(ops, virtual, ops.scene.reader.browser).json()["monitor"]
    assert (items[virtual]["state"], items[virtual]["check_version"]) == ("running", None)
    assert body["by_state"] == {"running": 1, "degraded": 0, "stale": 0, "paused": 1, "off": 1}
    # the figures and the items name the state the task rows name
    rows = ops.scene.reader.browser.get(f"/v1/workgroups/{ops.scene.wg}/tasks").json()["tasks"]
    named = {row["task_id"]: row.get("monitor_state") for row in rows}
    assert {task: item["state"] for task, item in items.items()} == {task: named[task] for task in items}
    assert named[plain] is None
    counted = dict.fromkeys(body["by_state"], 0)
    for state in named.values():
        if state is not None:
            counted[state] += 1
    assert counted == body["by_state"]


def test_the_figures_and_the_items_come_from_one_snapshot(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    first = ops.scene.new_task()
    _monitor_rows(ops, [first], "stale")
    late = ops.scene.new_task()
    original = routes.listed
    seen: list[str] = []

    def racing(connection: Any, *arguments: Any) -> dict[str, Any]:
        seen.append(connection.execute("SHOW transaction_isolation").fetchone()[0])
        connection.execute("SELECT 1 FROM hub.monitor LIMIT 1").fetchall()  # the snapshot is taken here
        _monitor_rows(ops, [late], "stale")  # committed by another connection after the snapshot
        return original(connection, *arguments)

    monkeypatch.setattr(routes, "listed", racing)
    body = ops.scene.reader.browser.get("/v1/monitors").json()
    assert seen == ["repeatable read"]
    # the monitor committed meanwhile is in neither the items nor the figures
    assert ([item["task_id"] for item in body["monitors"]], body["total"], body["truncated"]) == ([first], 1, False)
    assert body["by_state"]["off"] == 1
    monkeypatch.undo()
    assert ops.scene.reader.browser.get("/v1/monitors").json()["total"] == 2


def test_the_list_says_when_it_is_cut(ops: Ops) -> None:
    tasks = [ops.scene.new_task() for _ in range(LIST_MAX + 1)]
    _monitor_rows(ops, tasks, "stale")
    response = ops.scene.reader.browser.get("/v1/monitors")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (len(body["monitors"]), body["total"], body["truncated"]) == (LIST_MAX, LIST_MAX + 1, True)
    # the mode of these tasks is off: the hub names them `off`, in the items and in the figures alike
    assert body["by_state"] == {"running": 0, "degraded": 0, "stale": 0, "paused": 0, "off": LIST_MAX + 1}
    assert {item["state"] for item in body["monitors"]} == {"off"}


def _more_monitors(ops: Ops, task: str, count: int) -> None:
    """`count` more monitors of new tasks in `task`'s workgroup, older than `task`'s monitor."""
    ids = [new_id() for _ in range(count)]
    ops.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT unnest(%s::uuid[]), org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at"
        " FROM hub.task WHERE id = %s",
        ids,
        task,
    )
    ops.desk.execute(
        "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour, daily_cost_cap_micro_usd,"
        " state_at, created_at, updated_at)"
        " SELECT unnest(%s::uuid[]), org_id, wg_id, 'running', interval_s, wakes_per_hour, daily_cost_cap_micro_usd,"
        " state_at, created_at, updated_at - interval '1 second' FROM hub.monitor WHERE task_id = %s",
        ids,
        task,
    )


def test_the_list_says_when_it_was_cut(ops: Ops) -> None:
    task, _session = _on(ops)
    _checked(ops, task)
    _more_monitors(ops, task, 99)
    whole = ops.scene.reader.browser.get("/v1/monitors")
    assert whole.status_code == 200, whole.text
    assert (len(whole.json()["monitors"]), whole.json()["truncated"]) == (100, False)  # exactly 100: nothing left out
    _more_monitors(ops, task, 1)
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor") == [(101,)]
    cut = ops.scene.reader.browser.get("/v1/monitors").json()
    assert (len(cut["monitors"]), cut["truncated"]) == (100, True)  # 101 readable: the list says it was cut
    assert cut["monitors"][0]["task_id"] == task  # the newest change first


def _mixed_monitors(ops: Ops) -> dict[str, str]:
    """Monitors of every way to a state, by task, with the state the hub names: with a record and without one, the
    mode off, the task closed, and records of one time in two workgroups (the order of their IDs decides)."""
    states: dict[str, str] = {}
    for state in ("running", "paused", "stale"):
        task, _session = _on(ops)
        _checked(ops, task)
        reason = "person" if state == "paused" else None
        ops.desk.execute("UPDATE hub.monitor SET state = %s, reason = %s WHERE task_id = %s", state, reason, task)
        states[task] = state
    virtual, _virtual = _on(ops)
    states[virtual] = "running"
    for record in (True, False):
        closed, _closed = _on(ops)
        if record:
            _checked(ops, closed)
        ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", closed)
        states[closed] = "off"
    other = ops.scene.new_task(_second_wg(ops))
    older = ops.scene.new_task()
    _monitor_rows(ops, [other, older], "stale")
    ops.desk.execute("UPDATE hub.monitor SET updated_at = updated_at - interval '1 day' WHERE task_id = %s", older)
    states |= {other: "off", older: "off"}
    return states


def _pages(ops: Ops, limit: int, **params: str) -> list[dict[str, Any]]:
    """Every page of the list the writer reads with `params`, in order."""
    pages: list[dict[str, Any]] = []
    cursor: dict[str, str] = {}
    while True:
        response = ops.scene.writer.browser.get("/v1/monitors", params={**params, "limit": str(limit), **cursor})
        assert response.status_code == 200, response.text
        pages.append(response.json())
        after = pages[-1]["next_before"]
        assert pages[-1]["truncated"] is (after is not None)
        if after is None:
            return pages
        cursor = {"before": after}


def test_the_pages_of_the_list_hold_every_monitor_once(ops: Ops) -> None:
    states = _mixed_monitors(ops)
    whole = ops.scene.writer.browser.get("/v1/monitors").json()
    assert "next_before" not in whole  # without `limit` and `before` the answer is the one of before
    assert {item["task_id"]: item["state"] for item in whole["monitors"]} == states
    for limit in (1, 3, len(states)):
        pages = _pages(ops, limit)
        assert [item for page in pages for item in page["monitors"]] == whole["monitors"]
        # the figures are those of the whole list on every page
        assert {page["total"] for page in pages} == {len(states)}
        assert all(page["by_state"] == whole["by_state"] for page in pages)


def test_the_list_of_one_state_is_the_whole_list_filtered(ops: Ops) -> None:
    states = _mixed_monitors(ops)
    whole = ops.scene.writer.browser.get("/v1/monitors").json()
    for state in ("running", "degraded", "stale", "paused", "off"):
        expected = [item for item in whole["monitors"] if item["state"] == state]
        assert len(expected) == list(states.values()).count(state) == whole["by_state"][state]
        pages = _pages(ops, 1, state=state)
        assert [item for page in pages for item in page["monitors"]] == expected
        assert {page["total"] for page in pages} == {len(expected)}
        assert all(page["by_state"] == whole["by_state"] for page in pages)
        capped = ops.scene.writer.browser.get("/v1/monitors", params={"state": state}).json()
        assert (capped["monitors"], capped["total"], capped["truncated"]) == (expected, len(expected), False)
    # the reader does not read the second workgroup: its monitor is neither listed nor counted
    read = ops.scene.reader.browser.get("/v1/monitors", params={"state": "off", "limit": "10"}).json()
    assert (len(read["monitors"]), read["total"]) == (3, 3)


EMPTY = [{"state": ""}, {"limit": ""}, {"before": ""}]
HUGE = [{"limit": "9" * 4_400}, {"before": b64u_encode(b"[" * 48_000)}, {"state": "running" * 700}]
"""More digits than Python converts, more brackets than its JSON parser nests, and a long state."""


@pytest.mark.parametrize(
    "params", [{"state": "other"}, {"limit": "0"}, {"limit": "101"}, {"before": "x"}, *EMPTY, *HUGE]
)
def test_a_malformed_page_of_monitors_is_refused(ops: Ops, params: dict[str, str]) -> None:
    refused = ops.scene.reader.browser.get("/v1/monitors", params=params, extensions={"contract": False})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")


def test_the_figures_of_a_page_count_every_monitor(ops: Ops) -> None:
    _mixed_monitors(ops)
    body = ops.scene.writer.browser.get("/v1/monitors", params={"limit": "1"}).json()
    assert (len(body["monitors"]), body["total"], body["truncated"]) == (1, 8, True)
    assert body["by_state"] == {"running": 2, "degraded": 0, "stale": 1, "paused": 1, "off": 4}


def test_a_mode_carries_the_workgroup_of_its_task(ops: Ops) -> None:
    """The trigger `task_mode_wg`: no writer names the workgroup, and the list reads the modes by it."""
    task, _session = _on(ops)
    found = ops.desk.rows(
        "SELECT m.wg_id = t.wg_id FROM hub.task_mode m JOIN hub.task t ON t.id = m.task_id WHERE t.id = %s", task
    )
    assert found == [(True,)]


def test_more_than_a_thousand_monitors_are_counted_exactly(ops: Ops) -> None:
    """The clients show the figures as exact numbers, so the hub bounds none of them."""
    task, _session = _on(ops)
    _checked(ops, task)
    _more_monitors(ops, task, 1_004)
    ops.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
        " SELECT m.task_id, t.mode, t.version, t.state, t.chosen_by, t.way, t.changed_at"
        " FROM hub.monitor m CROSS JOIN hub.task_mode t"
        " WHERE t.task_id = %s AND t.mode = 'monitor' AND m.task_id <> %s",
        task,
        task,
    )
    ops.desk.execute(
        "UPDATE hub.monitor SET state = 'stale' WHERE task_id IN"
        " (SELECT task_id FROM hub.monitor WHERE task_id <> %s ORDER BY task_id DESC LIMIT 3)",
        task,
    )
    body = ops.scene.reader.browser.get("/v1/monitors", params={"limit": "10"}).json()
    assert body["by_state"] == {"running": 1_002, "degraded": 0, "stale": 3, "paused": 0, "off": 0}
    assert (body["total"], len(body["monitors"]), body["truncated"]) == (1_005, 10, True)
    stale = ops.scene.reader.browser.get("/v1/monitors", params={"state": "stale", "limit": "10"}).json()
    assert (stale["total"], len(stale["monitors"]), stale["truncated"]) == (3, 3, False)
    assert stale["by_state"] == body["by_state"]


class _Counting:
    """A connection that counts its statements."""

    def __init__(self, connection: Any) -> None:
        self.connection, self.statements = connection, 0

    def execute(self, *arguments: Any, **options: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*arguments, **options)


def test_the_statements_of_the_list_do_not_grow_with_it(ops: Ops) -> None:
    _mixed_monitors(ops)
    counts = []
    with ops.hub.pool.connection() as connection:
        for limit in (1, 8):
            counting = _Counting(connection)
            window = paging.Window(paged=True, limit=limit)
            answer = routes.listed(counting, uuid.UUID(ops.scene.writer.id), _now(ops), window, None)
            assert len(answer["monitors"]) == limit
            counts.append(counting.statements)
    assert counts[0] == counts[1]


def test_the_items_of_the_list_are_the_monitors_of_their_tasks(ops: Ops) -> None:
    """The figures read for the whole page at once (hits, last run, wakes, cost) are those of each monitor alone."""
    now = _now(ops)
    first, session = _on(ops)
    second, _second = _on(ops)
    for task in (first, second):
        _checked(ops, task)
    run = _run(ops, first, now)
    hits = [_hit("a"), _hit("b", "critical")]
    assert _report(ops, first, run, hits=hits).json()["wake_id"] is not None
    ops.desk.execute(
        "INSERT INTO hub.usage_counter (session_id, cost_micro_usd, cost_basis, updated_at)"
        " VALUES (%s, 70, 'provider', now()) ON CONFLICT (session_id) DO UPDATE SET cost_micro_usd = 70",
        session,
    )
    ops.desk.execute(
        "UPDATE hub.monitor SET cost_day = %s, cost_base_micro_usd = 20 WHERE task_id = %s", now.date(), first
    )
    body = ops.scene.reader.browser.get("/v1/monitors", params={"limit": "10"}).json()
    items = {item["task_id"]: item for item in body["monitors"]}
    assert items == {task: _monitor(ops, task).json()["monitor"] for task in (first, second)}
    assert (len(items[first]["open_hits"]), items[first]["last_run"]["run_id"]) == (2, run)
    assert (items[first]["wakes_last_hour"], items[first]["cost_today_micro_usd"]) == (1, 50)
    assert (items[second]["open_hits"], items[second]["cost_today_micro_usd"]) == ([], 0)


def test_no_run_without_a_check_a_live_session_or_the_mode(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    assert _put(ops, task, {"interval_s": 60}).status_code == 200
    assert _sweep(ops, now) == 0  # no check version yet
    ops.desk.execute("UPDATE hub.monitor SET check_version = 1 WHERE task_id = %s", task)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    assert _sweep(ops, now) == 0  # no live main session
    assert _section(ops) == {"api": 1, "runs": [], "wakes": [], "turns": []}
    ops.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", session)
    assert _put(ops, task, {"paused": True}).status_code == 200
    assert _sweep(ops, now) == 0  # paused
    assert _put(ops, task, {"paused": False}).status_code == 200
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert _sweep(ops, now) == 0  # closed
    ops.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", task)
    assert _sweep(ops, now) == 1
    assert _sweep(ops, now) == 0  # one run at a time, and not before the interval
    with ops.hub.pool.connection() as connection, connection.transaction():
        swept = store.sweep(connection, uuid.UUID(new_id()), now)  # an unknown task
        assert (swept.notices, swept.devices) == ([], [])


def test_a_run_reported_ok_with_hits_wakes_the_session(ops: Ops, published: MemoryPublisher) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    published.clear()
    run = _run(ops, task, now)
    assert [str(item.audience.id) for item in published.items() if item.frame == "reconcile"] == [ops.scene.device.id]
    section = _section(ops)
    assert section["runs"] == [
        {
            "task_id": task,
            "run_id": run,
            "session_id": session,
            "check_version": 1,
            "timeout_s": 30,
            "ordered_at": section["runs"][0]["ordered_at"],
            "last_ok_run_id": None,
            "last_ok_at": None,
        }
    ]
    assert _section(ops, ops.scene.other_device)["runs"] == []
    hits = [_hit("buy-1", "critical"), _hit("note", "info")]
    published.clear()
    answered = _report(ops, task, run, hits=hits)
    assert answered.status_code == 200, answered.text
    wake = answered.json()["wake_id"]
    assert wake is not None
    # the device that serves the main session is told of the wake
    assert [str(item.audience.id) for item in published.items() if item.frame == "reconcile"] == [ops.scene.device.id]
    assert _report(ops, task, run, hits=hits).json() == {"wake_id": wake}  # a repeat changes nothing
    [entry] = _section(ops)["wakes"]
    assert entry == {
        "task_id": task,
        "wake_id": wake,
        "run_id": run,
        "kind": "hits",
        "new": 1,
        "changed": 0,
        "cleared": 0,
    }
    [row] = audit_rows(ops.desk, "monitor.wake")
    assert (row[0], row[3]["kind"], row[3]["new"]) == ("hub", "hits", 1)
    record = _monitor(ops, task).json()["monitor"]
    assert record["last_run"]["state"] == "ok"
    assert sorted(item["severity"] for item in record["open_hits"]) == ["critical", "info"]
    assert record["last_hit_at"] is not None
    assert record["wakes_last_hour"] == 1
    client = ops.fleet.client(ops.device)
    assert client.put(f"/v1/device/tasks/{task}/monitor/wakes/{wake}", json={}).json() == {}
    assert client.put(f"/v1/device/tasks/{task}/monitor/wakes/{wake}", json={}).status_code == 200
    assert _section(ops)["wakes"] == []
    other, _other = _on(ops)
    assert client.put(f"/v1/device/tasks/{other}/monitor/wakes/{wake}", json={}).status_code == 404
    assert client.put(f"/v1/device/tasks/{task}/monitor/wakes/{new_id()}", json={}).status_code == 404


def test_changed_known_and_cleared_hits(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("a"), _hit("b"), _hit("c")]).json()["wake_id"] is not None
    second = _run(ops, task, now + timedelta(seconds=60))
    unchanged = _report(ops, task, second, hits=[_hit("a"), _hit("b"), _hit("c")])
    assert unchanged.json() == {"wake_id": None}  # known hits wake nothing
    ops.desk.execute("UPDATE hub.monitor_hit SET acked = true WHERE task_id = %s AND digest = %s", task, _digest("b"))
    third = _run(ops, task, now + timedelta(seconds=120))
    changed = _report(ops, task, third, hits=[_hit("a", text="worse"), _hit("b", text="worse")])
    assert changed.json()["wake_id"] is not None
    [wake] = ops.desk.rows("SELECT new_hits, changed_hits, cleared_hits FROM hub.monitor_wake WHERE run_id = %s", third)
    assert wake == (0, 1, 1)  # a changed (b is acknowledged), c cleared
    states = ops.desk.rows("SELECT digest, state FROM hub.monitor_hit WHERE task_id = %s ORDER BY digest", task)
    assert sorted(states) == sorted([(_digest("a"), "open"), (_digest("b"), "open"), (_digest("c"), "cleared")])


def test_a_mute_is_carried_into_a_new_opening(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    _report(ops, task, first, hits=[_hit("a")])
    ops.desk.execute("UPDATE hub.monitor_hit SET muted_until = %s WHERE task_id = %s", now + timedelta(days=1), task)
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[]).json() == {"wake_id": None}  # a muted hit clears silently
    third = _run(ops, task, now + timedelta(seconds=120))
    assert _report(ops, task, third, hits=[_hit("a")]).json() == {"wake_id": None}
    [row] = ops.desk.rows("SELECT muted_until FROM hub.monitor_hit WHERE task_id = %s AND state = 'open'", task)
    assert row[0] is not None


def test_a_held_audit_lock_neither_holds_the_sweep_nor_loses_a_run(ops: Ops) -> None:
    """ADR-4716 section 7: the task is left over within a moment, and the next pass orders its due run once."""
    task, _session = _on(ops)
    _checked(ops, task)
    runs = "SELECT count(*) FROM hub.monitor_run WHERE task_id = %s"
    with held(ops.hub.pool):
        assert brief(lambda: _sweep(ops, _now(ops))) == 0
    assert [str(key) for key in jobs.SWEPT.left()] == [task]
    assert ops.desk.rows(runs, task) == [(0,)]
    assert _sweep(ops, _now(ops)) == 1
    assert jobs.SWEPT.left() == {}
    assert ops.desk.rows(runs, task) == [(1,)]


def test_a_monitor_with_nothing_to_do_asks_for_no_lock(ops: Ops) -> None:
    """ADR-4716 section 7: the sweep looks first. While another transaction holds the audit lock, a pass over monitors
    whose run is ordered, or was just reported, leaves nothing over; the pass that finds the next run due does."""
    waiting, reported = _on(ops)[0], _on(ops)[0]
    for task in (waiting, reported):
        _checked(ops, task)
    now = _now(ops)
    _run(ops, waiting, now)
    run = _run(ops, reported, now)
    assert _report(ops, reported, run).status_code == 200
    with held(ops.hub.pool):
        assert brief(lambda: _sweep(ops, now + timedelta(seconds=30))) == 0
        assert jobs.SWEPT.left() == {}
        assert brief(lambda: _sweep(ops, now + timedelta(seconds=61))) == 0
        assert [str(key) for key in jobs.SWEPT.left()] == [reported]
    assert _sweep(ops, now + timedelta(seconds=61)) == 1
    assert jobs.SWEPT.left() == {}


def test_the_sweep_orders_every_run_while_writers_queue_for_the_audit_lock(ops: Ops) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it; every due run is ordered all
    the same, each once."""
    tasks = [_on(ops)[0] for _ in range(3)]
    for task in tasks:
        _checked(ops, task)
    now = _now(ops)

    def ordered() -> list[tuple[Any, ...]]:
        return ops.desk.rows("SELECT task_id::text FROM hub.monitor_run ORDER BY 1")

    wanted = [(task,) for task in sorted(tasks)]
    with queued(ops.hub.config.database):
        passes_until(lambda: ordered() == wanted, lambda: _sweep(ops, now))
    assert _sweep(ops, now) == 0
    assert ordered() == wanted
    assert jobs.SWEPT.left() == {}


def test_a_failed_run_degrades_once_and_a_success_recovers(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    failed = _report(ops, task, first, outcome="error", error_code="exit_status", state_sealed=None)
    assert failed.status_code == 200, failed.text
    assert failed.json()["wake_id"] is not None
    assert _state(ops, task) == ("degraded", "error")
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, outcome="timeout", state_sealed=None).json() == {"wake_id": None}
    assert _state(ops, task) == ("degraded", "error")
    assert _monitor(ops, task).json()["monitor"]["last_error_code"] == "timeout"
    third = _run(ops, task, now + timedelta(seconds=120))
    assert _report(ops, task, third).json() == {"wake_id": None}
    assert _state(ops, task) == ("running", None)
    assert _alerts(ops, task) == ["degraded", "recovered"]
    [kind] = ops.desk.rows("SELECT kind FROM hub.monitor_wake WHERE task_id = %s", task)
    assert kind == ("degraded",)


def test_the_owner_lists_a_monitor_alert(ops: Ops) -> None:
    """`GET /v1/notifications` serves a `monitor.alert` row in the form of the contract (the client checks it)."""
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    assert _report(ops, task, run, outcome="error", error_code="x", state_sealed=None).status_code == 200
    listed = ops.scene.writer.browser.get("/v1/notifications", extensions={"contract": True})
    assert listed.status_code == 200, listed.text
    [row] = [item for item in listed.json()["notifications"] if item["kind"] == "monitor.alert"]
    assert (row["task_id"], row["ref"], row["detail"], row["target"]) == (
        task,
        "degraded",
        {"event": "degraded"},
        {"kind": "task", "org": ops.scene.org, "task": task},
    )


def test_a_lost_run_times_out(ops: Ops, published: MemoryPublisher) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    _sweep(ops, now + timedelta(seconds=89))
    assert ops.desk.rows("SELECT state FROM hub.monitor_run WHERE id = %s", run) == [("ordered",)]
    published.clear()
    assert _sweep(ops, now + timedelta(seconds=91)) == 2  # the wake of the lost run, then the next run
    assert ops.desk.rows("SELECT state, error_code FROM hub.monitor_run WHERE id = %s", run) == [("timeout", "lost")]
    assert _state(ops, task) == ("degraded", "timeout")
    [wake] = ops.desk.rows("SELECT id FROM hub.monitor_wake WHERE run_id = %s", run)
    assert _report(ops, task, run).json() == {"wake_id": str(wake[0])}


def test_the_wake_cap_pauses_the_monitor(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    assert _put(ops, task, {"wakes_per_hour": 1}).status_code == 200
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("a")]).json()["wake_id"] is not None
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[_hit("a"), _hit("b")]).json() == {"wake_id": None}
    assert _state(ops, task) == ("paused", "wake_cap")
    assert _alerts(ops, task) == ["wake_cap"]
    assert _sweep(ops, now + timedelta(seconds=120)) == 0  # paused: no run


def test_a_report_while_paused_wakes_nothing(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    assert _put(ops, task, {"paused": True}).status_code == 200
    assert _report(ops, task, run, hits=[_hit("a")]).json() == {"wake_id": None}
    late = _run_after_resume(ops, task, now)
    assert _report(ops, task, late, outcome="error", error_code="x", state_sealed=None).json()["wake_id"] is not None


def _run_after_resume(ops: Ops, task: str, now: datetime) -> str:
    """Resume a second after the last run started and sweep a second later, long before the interval passed: the
    resume makes the next run due at once, and the run it ordered keeps its true start time."""
    _at(ops, now + timedelta(seconds=1))
    assert _put(ops, task, {"paused": False}).status_code == 200
    run = _run(ops, task, now + timedelta(seconds=2))
    [started] = ops.desk.rows("SELECT last_started_at FROM hub.monitor WHERE task_id = %s", task)
    assert started == (now + timedelta(seconds=2),)
    return run


@pytest.mark.parametrize(
    ("access", "model", "basis"),
    [
        ("platform", "deepseek/deepseek-v4-pro", "provider"),
        ("subscription", "claude-opus-5-5", "subscription_equivalent"),
        ("subscription", "gpt-5.2-codex", "subscription_equivalent"),
        ("subscription", "gpt-6.3-astra", "subscription_equivalent"),
    ],
)
def test_the_daily_cost_cap(ops: Ops, access: str, model: str, basis: str) -> None:
    """The cap counts the equivalent cost of a subscription like a paid cost, for the models of both programs."""
    day = datetime(2030, 1, 1, 12, tzinfo=UTC)
    task, session = _on(ops)
    _checked(ops, task)
    assert _put(ops, task, {"daily_cost_cap_micro_usd": 100}).status_code == 200
    ops.desk.execute("UPDATE hub.session SET model_access = %s, model_id = %s WHERE id = %s", access, model, session)
    ops.desk.execute(
        "INSERT INTO hub.usage_counter (session_id, cost_micro_usd, cost_basis, updated_at)"
        " VALUES (%s, 50, %s, now()) ON CONFLICT (session_id)"
        " DO UPDATE SET cost_micro_usd = 50, cost_basis = excluded.cost_basis",
        session,
        basis,
    )
    ops.desk.execute("UPDATE hub.monitor SET state_at = %s, last_ok_at = %s WHERE task_id = %s", day, day, task)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)  # no run, so no stale
    _sweep(ops, day)  # the day's base is taken
    ops.desk.execute("UPDATE hub.usage_counter SET cost_micro_usd = 149 WHERE session_id = %s", session)
    _sweep(ops, day + timedelta(minutes=1))
    assert _state(ops, task)[0] == "running"
    assert _monitor(ops, task).json()["monitor"]["cost_today_micro_usd"] == 0  # the real clock is another day
    ops.desk.execute("UPDATE hub.usage_counter SET cost_micro_usd = 150 WHERE session_id = %s", session)
    _sweep(ops, day + timedelta(minutes=2))
    assert _state(ops, task) == ("paused", "cost_cap")
    _sweep(ops, day + timedelta(minutes=3))
    assert _alerts(ops, task) == ["cost_cap"]
    _sweep(ops, day + timedelta(days=1))
    assert _state(ops, task) == ("running", None)
    with ops.hub.pool.connection() as connection:
        monitor = store.load(connection, store_uuid(task))
        assert monitor is not None
        assert store.cost_today(monitor, 175, day + timedelta(days=1)) == 25


def test_a_resume_after_the_cost_cap_counts_the_cap_from_the_resume(ops: Ops) -> None:
    day = _now(ops)  # the person's resume runs on the hub's clock (noon, so the minutes below stay in its day)
    task, session = _on(ops)
    _checked(ops, task)
    assert _put(ops, task, {"daily_cost_cap_micro_usd": 100}).status_code == 200
    ops.desk.execute(
        "INSERT INTO hub.usage_counter (session_id, cost_micro_usd, cost_basis, updated_at)"
        " VALUES (%s, 50, 'provider', now()) ON CONFLICT (session_id) DO UPDATE SET cost_micro_usd = 50",
        session,
    )
    ops.desk.execute("UPDATE hub.monitor SET state_at = %s, last_ok_at = %s WHERE task_id = %s", day, day, task)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)  # no run before the resume
    _sweep(ops, day)  # the day's base is taken
    ops.desk.execute("UPDATE hub.usage_counter SET cost_micro_usd = 150 WHERE session_id = %s", session)
    _sweep(ops, day + timedelta(minutes=1))
    assert _state(ops, task) == ("paused", "cost_cap")
    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", session)
    _at(ops, day + timedelta(minutes=2))
    resumed = _put(ops, task, {"paused": False})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["monitor"]["cost_today_micro_usd"] == 0
    run = _run(ops, task, day + timedelta(minutes=3))  # the next sweep orders a run and does not pause it again
    assert _state(ops, task) == ("running", None)
    assert _alerts(ops, task) == ["cost_cap"]
    assert _report(ops, task, run).json() == {"wake_id": None}
    ops.desk.execute("UPDATE hub.usage_counter SET cost_micro_usd = 250 WHERE session_id = %s", session)
    _sweep(ops, day + timedelta(minutes=4))  # the cap counted from the resume is reached again
    assert _state(ops, task) == ("paused", "cost_cap")
    assert _alerts(ops, task) == ["cost_cap", "cost_cap"]


def store_uuid(task: str) -> uuid.UUID:
    return uuid.UUID(task)


def test_a_monitor_without_success_goes_stale_once(ops: Ops) -> None:
    task, session = _on(ops)
    _checked(ops, task)
    [row] = ops.desk.rows("SELECT state_at FROM hub.monitor WHERE task_id = %s", task)
    start = row[0]
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    _sweep(ops, start + timedelta(seconds=599))
    assert _state(ops, task)[0] == "running"
    _sweep(ops, start + timedelta(seconds=601))
    assert _state(ops, task) == ("stale", None)
    _sweep(ops, start + timedelta(seconds=900))
    assert _alerts(ops, task) == ["stale"]
    ops.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    run = _run(ops, task, start + timedelta(seconds=901))
    assert _report(ops, task, run).json() == {"wake_id": None}
    assert _state(ops, task) == ("running", None)
    assert _alerts(ops, task) == ["recovered", "stale"]


def _monitor_frames(published: MemoryPublisher, task: str) -> list[str | None]:
    """The `monitor_state` of every `task` frame of the task, in order."""
    return [frame.get("monitor_state") for frame in frames(published, "task") if frame["task_id"] == task]


def test_every_state_change_publishes_the_task_frame(ops: Ops, published: MemoryPublisher) -> None:
    task, session = _on(ops)
    _checked(ops, task)
    [row] = ops.desk.rows("SELECT state_at FROM hub.monitor WHERE task_id = %s", task)
    start = row[0]
    published.clear()
    # a person's pause and resume; a change of the settings alone changes no state and sends no frame
    assert _put(ops, task, {"paused": True}).status_code == 200
    assert _put(ops, task, {"interval_s": 120}).status_code == 200
    assert _put(ops, task, {"paused": False}).status_code == 200
    assert _monitor_frames(published, task) == ["paused", "running"]
    # the sweep marks it stale; a sweep that changes nothing sends no frame. The first sweep places the task's main
    # session for the due run (`agent_hub.monitorops.placement`, P2): that frame is the task row's, its monitor state
    # unchanged
    published.clear()
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    _sweep(ops, start + timedelta(seconds=10))
    assert _monitor_frames(published, task) == ["running"]
    published.clear()
    _sweep(ops, start + timedelta(seconds=20))
    assert _monitor_frames(published, task) == []
    _sweep(ops, start + timedelta(seconds=1200))
    assert _monitor_frames(published, task) == ["stale"]
    # a successful run recovers it; a failed one degrades it
    ops.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    published.clear()
    run = _run(ops, task, start + timedelta(seconds=1201))
    assert _report(ops, task, run).json() == {"wake_id": None}
    run = _run(ops, task, start + timedelta(seconds=1400))
    assert _report(ops, task, run, outcome="error", error_code="x", state_sealed=None).status_code == 200
    assert _monitor_frames(published, task) == ["running", "degraded"]
    # one sweep ends a cost-cap pause on a new UTC day and places the ended main session again: the last frame of the
    # task is the current row, with the new state and the new main session (built after the placement)
    ops.desk.execute(
        "UPDATE hub.monitor SET state = 'paused', reason = 'cost_cap', cost_day = %s WHERE task_id = %s",
        (start + timedelta(seconds=1400)).date(),
        task,
    )
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE task_id = %s AND depth = 0", task)
    published.clear()
    _sweep(ops, start + timedelta(days=2))
    assert _state(ops, task) == ("running", None)
    [placed] = ops.desk.rows(
        "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1", task
    )
    assert str(placed[0]) != session
    last = [frame for frame in frames(published, "task") if frame["task_id"] == task][-1]
    assert (last["monitor_state"], last["main_session_id"]) == ("running", str(placed[0]))
    # the mode switched off: the frame of the mode change names `off`
    published.clear()
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    assert _monitor_frames(published, task) == ["off"]


def test_closing_the_task_ends_the_monitor_and_reopening_gives_it_back(ops: Ops, published: MemoryPublisher) -> None:
    paused, _paused = _on(ops)
    assert _put(ops, paused, {"paused": True}).status_code == 200
    virtual, _virtual = _on(ops)  # the mode on, no record yet
    reader = ops.scene.reader.browser

    def named(task: str) -> tuple[str | None, str, str | None]:
        """The state of the task row, of the monitor route and of the list's item."""
        rows = reader.get(f"/v1/workgroups/{ops.scene.wg}/tasks").json()["tasks"]
        items = {item["task_id"]: item["state"] for item in reader.get("/v1/monitors").json()["monitors"]}
        row = next(found for found in rows if found["task_id"] == task)
        return row.get("monitor_state"), _monitor(ops, task, reader).json()["monitor"]["state"], items.get(task)

    published.clear()
    for task in (paused, virtual):
        closed = ops.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
        assert closed.json()["task"]["state"] == "closed"
    # closing ends the monitor (ADR-940 sections 1 and 6): `off` everywhere, also without a record
    assert named(paused) == ("off", "off", "off")
    assert named(virtual) == ("off", "off", "off")
    assert reader.get("/v1/monitors").json()["by_state"] == {
        "running": 0,
        "degraded": 0,
        "stale": 0,
        "paused": 0,
        "off": 2,
    }
    assert _monitor_frames(published, paused)[-1] == "off"
    # reopening gives the record's state again, and the defaults without one
    for task in (paused, virtual):
        reopened = ops.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "todo"})
        assert reopened.json()["task"]["state"] != "closed"
    assert named(paused) == ("paused", "paused", "paused")
    assert named(virtual) == ("running", "running", "running")
    assert _monitor_frames(published, paused)[-1] == "paused"


def test_a_closed_tasks_monitor_takes_no_change(ops: Ops) -> None:
    virtual, _virtual = _on(ops)  # the mode on, no record yet
    paused, _paused = _on(ops)
    assert _put(ops, paused, {"paused": True}).status_code == 200
    updates = len(audit_rows(ops.desk, "monitor.update"))
    for task in (virtual, paused):
        closed = ops.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
        assert closed.json()["task"]["state"] == "closed"
        for body in ({"paused": True}, {"paused": False}, {"interval_s": 300}):
            refused = _put(ops, task, body)
            assert (refused.status_code, refused.json()["detail"]) == (409, {"reason": "monitor_off"})
    # nothing written: no record for the task without one, the paused record as it was, no audit row
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor WHERE task_id = %s", virtual) == [(0,)]
    assert _state(ops, paused) == ("paused", "person")
    [interval] = ops.desk.rows("SELECT interval_s FROM hub.monitor WHERE task_id = %s", paused)
    assert interval == (rules.DEFAULT_INTERVAL_S,)
    assert len(audit_rows(ops.desk, "monitor.update")) == updates
    assert audit_rows(ops.desk, "monitor.state")[-1][3]["state"] == "paused"


def test_a_stale_monitor_that_fails_is_degraded(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    ops.desk.execute("UPDATE hub.monitor SET state = 'stale' WHERE task_id = %s", task)
    assert _report(ops, task, run, outcome="error", error_code="x", state_sealed=None).json()["wake_id"] is not None
    assert _state(ops, task) == ("degraded", "error")


def test_refusals_of_the_run_report(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    other, _other = _on(ops)
    assert _report(ops, other, run).status_code == 404  # another task
    assert _report(ops, task, new_id()).status_code == 404
    assert _report(ops, new_id(), run).status_code == 404
    assert _report(ops, task, run, device=ops.scene.other_device).status_code == 404
    assert _report(ops, task, run, error_code="x").status_code == 400  # an error code with ok
    assert _report(ops, task, run, outcome="error", hits=[_hit("a")]).status_code == 400
    late = format_time(_now(ops) + timedelta(hours=1))
    assert _report(ops, task, run, started_at=late).status_code == 400  # ends before it started
    assert _report(ops, task, run, started_at="2026-13-45T99:00:00.000Z", contract=False).status_code == 400
    assert _report(ops, task, run, result_sealed="").status_code == 400
    assert _report(ops, task, run, result_sealed="A", contract=False).status_code == 400
    assert ops.desk.rows("SELECT state FROM hub.monitor_run WHERE id = %s", run) == [("ordered",)]


def test_the_notice_view_of_a_monitor_alert() -> None:
    assert view.detail("monitor.alert", "stale") == {"event": "stale"}
    assert view.detail("monitor.alert", "other") is None
    org, wg, task = (new_id() for _ in range(3))
    target = view.target("monitor.alert", uuid.UUID(org), uuid.UUID(wg), uuid.UUID(task), "stale")
    assert target == {"kind": "task", "org": org, "task": task}


def test_mode_off_and_a_closed_task_stop_runs_and_wakes(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("a")]).json()["wake_id"] is not None
    second = _run(ops, task, now + timedelta(seconds=60))
    assert [item["run_id"] for item in _section(ops)["runs"]] == [second]
    assert len(_section(ops)["wakes"]) == 1
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    assert _section(ops) == {"api": 1, "runs": [], "wakes": [], "turns": []}
    assert _report(ops, task, second, hits=[_hit("b")]).json() == {"wake_id": None}  # stored, nothing woken
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor_hit WHERE task_id = %s", task) == [(1,)]
    third_task, _third = _on(ops)
    _checked(ops, third_task)
    orphan = _run(ops, third_task, now + timedelta(seconds=61))
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", third_task)
    _sweep(ops, now + timedelta(seconds=62))
    assert ops.desk.rows("SELECT state, error_code FROM hub.monitor_run WHERE id = %s", orphan) == [
        ("error", "monitor_off")
    ]
    [cancelled] = ops.desk.rows("SELECT cancelled_at FROM hub.monitor_wake WHERE task_id = %s", task)
    assert cancelled[0] is not None
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    assert _section(ops)["wakes"] == []  # the cancelled wake stays cancelled
    _sweep(ops, now + timedelta(minutes=5))
    assert _state(ops, task) == ("running", None)
    [wake] = ops.desk.rows("SELECT id FROM hub.monitor_wake WHERE task_id = %s", task)
    client = ops.fleet.client(ops.device)
    assert client.put(f"/v1/device/tasks/{task}/monitor/wakes/{wake[0]}", json={}).status_code == 404


def test_a_check_that_keeps_failing_alerts_once(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    for minute in range(0, 40, 2):
        run = _run(ops, task, now + timedelta(minutes=minute))
        _report(ops, task, run, outcome="error", error_code="exit_status", state_sealed=None)
    assert _state(ops, task) == ("degraded", "error")
    assert _alerts(ops, task) == ["degraded"]
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor_wake WHERE task_id = %s", task) == [(1,)]


def test_lost_runs_of_a_stale_monitor_change_nothing(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    _run(ops, task, now)
    ops.desk.execute("UPDATE hub.monitor SET state = 'stale' WHERE task_id = %s", task)
    _sweep(ops, now + timedelta(seconds=91))
    assert _state(ops, task) == ("stale", None)
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor_wake WHERE task_id = %s", task) == [(0,)]


def test_a_persons_pause_replaces_a_cap_pause(ops: Ops) -> None:
    day = datetime(2030, 1, 1, 12, tzinfo=UTC)
    task, _session = _on(ops)
    _checked(ops, task)
    ops.desk.execute(
        "UPDATE hub.monitor SET state = 'paused', reason = 'cost_cap', cost_day = %s, cost_base_micro_usd = 0"
        " WHERE task_id = %s",
        day.date(),
        task,
    )
    paused = _put(ops, task, {"paused": True}).json()["monitor"]
    assert (paused["state"], paused["reason"]) == ("paused", "person")
    assert [row[3] for row in audit_rows(ops.desk, "monitor.update")][-1] == {"paused": True}
    _sweep(ops, day + timedelta(days=1))
    assert _state(ops, task) == ("paused", "person")


def test_hits_held_by_a_pause_are_told_after_the_resume(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    assert _put(ops, task, {"wakes_per_hour": 1}).status_code == 200
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("a")]).json()["wake_id"] is not None
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[_hit("a"), _hit("b")]).json() == {"wake_id": None}
    assert _state(ops, task) == ("paused", "wake_cap")
    _at(ops, now + timedelta(seconds=120))
    assert _put(ops, task, {"paused": False}).status_code == 200  # the cap's window starts afresh
    third = _run(ops, task, now + timedelta(seconds=121))
    wake = _report(ops, task, third, hits=[_hit("a"), _hit("b")]).json()["wake_id"]
    assert wake is not None
    [counts] = ops.desk.rows("SELECT new_hits, changed_hits, cleared_hits FROM hub.monitor_wake WHERE id = %s", wake)
    assert counts == (1, 0, 0)


def test_a_run_with_nothing_to_tell_is_no_wake_at_a_full_cap(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    assert _put(ops, task, {"wakes_per_hour": 1}).status_code == 200
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("a")]).json()["wake_id"] is not None
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[_hit("a")]).json() == {"wake_id": None}
    assert _state(ops, task) == ("running", None)
    assert _alerts(ops, task) == []


def test_a_cancelled_wake_leaves_its_hits_untold(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("a")]).json()["wake_id"] is not None
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    _sweep(ops, now + timedelta(seconds=1))
    assert ops.desk.rows("SELECT told_at FROM hub.monitor_hit WHERE task_id = %s", task) == [(None,)]
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    second = _run(ops, task, now + timedelta(seconds=60))
    wake = _report(ops, task, second, hits=[_hit("a")]).json()["wake_id"]
    [counts] = ops.desk.rows("SELECT new_hits, changed_hits, cleared_hits FROM hub.monitor_wake WHERE id = %s", wake)
    assert counts == (1, 0, 0)


def test_a_cancelled_wake_restores_only_what_it_told(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    wake = _report(ops, task, first, hits=[_hit("gone"), _hit("note", "info")]).json()["wake_id"]
    client = ops.fleet.client(ops.device)
    assert client.put(f"/v1/device/tasks/{task}/monitor/wakes/{wake}", json={}).status_code == 200
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[_hit("note", "info"), _hit("a")]).json()["wake_id"] is not None
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    _sweep(ops, now + timedelta(seconds=61))
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    third = _run(ops, task, now + timedelta(seconds=120))
    again = _report(ops, task, third, hits=[_hit("note", "info"), _hit("a")]).json()["wake_id"]
    [counts] = ops.desk.rows("SELECT new_hits, changed_hits, cleared_hits FROM hub.monitor_wake WHERE id = %s", again)
    assert counts == (1, 0, 1)  # a is new again, the clear of gone is told, the info hit stays quiet


def test_cancelled_wakes_in_a_row_leave_nothing_told(ops: Ops) -> None:
    """Two undelivered wakes, the first told a new hit and the second its change: cancelled together, neither told
    anything, so the hit is new again - whatever order the cancellation walks them in (ADR-940 section 4)."""
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    assert _report(ops, task, first, hits=[_hit("a")]).json()["wake_id"] is not None
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[_hit("a", text="worse")]).json()["wake_id"] is not None
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    _sweep(ops, now + timedelta(seconds=61))
    assert ops.desk.rows("SELECT told_at, told_wake FROM hub.monitor_hit WHERE task_id = %s", task) == [(None, None)]
    tells = ops.desk.rows("SELECT count(*) FROM hub.monitor_tell WHERE task_id = %s", task)
    assert tells == [(2,)]  # the tellings stay (E-66)
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    third = _run(ops, task, now + timedelta(seconds=120))
    wake = _report(ops, task, third, hits=[_hit("a", text="worse")]).json()["wake_id"]
    [counts] = ops.desk.rows("SELECT new_hits, changed_hits, cleared_hits FROM hub.monitor_wake WHERE id = %s", wake)
    assert counts == (1, 0, 0)


def test_a_cancelled_wake_keeps_the_mark_of_a_delivered_one(ops: Ops) -> None:
    """A wake delivered before a later one is cancelled keeps its telling: the change is told again, not the hit."""
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    first = _run(ops, task, now)
    told = _report(ops, task, first, hits=[_hit("a")]).json()["wake_id"]
    second = _run(ops, task, now + timedelta(seconds=60))
    assert _report(ops, task, second, hits=[_hit("a", text="worse")]).json()["wake_id"] is not None
    client = ops.fleet.client(ops.device)
    assert client.put(f"/v1/device/tasks/{task}/monitor/wakes/{told}", json={}).status_code == 200
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/monitor").status_code == 200
    _sweep(ops, now + timedelta(seconds=61))
    [[told_at, told_wake]] = ops.desk.rows("SELECT told_at, told_wake FROM hub.monitor_hit WHERE task_id = %s", task)
    assert (told_at, str(told_wake)) == (now, told)
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    third = _run(ops, task, now + timedelta(seconds=120))
    wake = _report(ops, task, third, hits=[_hit("a", text="worse")]).json()["wake_id"]
    [counts] = ops.desk.rows("SELECT new_hits, changed_hits, cleared_hits FROM hub.monitor_wake WHERE id = %s", wake)
    assert counts == (0, 1, 0)


def test_the_hub_clock_counts_for_success(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    future = format_time(now + timedelta(days=30))
    assert _report(ops, task, run, started_at=future, ended_at=future).status_code == 200
    record = _monitor(ops, task).json()["monitor"]
    assert record["last_ok_at"] == format_time(_now(ops))


def test_only_the_serving_device_reports_a_wake_delivered(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    wake = _report(ops, task, run, hits=[_hit("a")]).json()["wake_id"]
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.scene.other_device.id, session)
    client = ops.fleet.client(ops.device)
    assert client.put(f"/v1/device/tasks/{task}/monitor/wakes/{wake}", json={}).status_code == 404


def test_the_reason_belongs_to_a_paused_or_degraded_monitor_only(ops: Ops) -> None:
    task, _session = _on(ops)
    _checked(ops, task)
    for state, reason in (("paused", None), ("degraded", None), ("running", "person")):
        with pytest.raises(psycopg.errors.CheckViolation):
            ops.desk.execute("UPDATE hub.monitor SET state = %s, reason = %s WHERE task_id = %s", state, reason, task)


def test_no_notice_for_an_owner_who_left(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    _checked(ops, task)
    run = _run(ops, task, now)
    ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", ops.scene.stranger.id, task)
    _report(ops, task, run, outcome="error", error_code="x", state_sealed=None)
    assert _state(ops, task) == ("degraded", "error")
    assert _alerts(ops, task) == []
