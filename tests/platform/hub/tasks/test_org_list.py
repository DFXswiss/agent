"""U-HUB-tasks (contracts/changes/org-tasks-list.md): `GET /v1/orgs/{org}/tasks`, the tasks of every workgroup of an
organization the caller reads in one list by the latest activity, paged, with the filters of the list of one workgroup
and the bounded total of what they leave - rows and total only of workgroups the caller reads."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention.derive import OVERVIEW, SITUATIONS, WORK_STATES, overview_of, situation_of, work_state_of
from agent_hub.attention.read import readable_workgroups
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.device.tasks import TASK_STATES, encode_cursor
from agent_hub.sessions import rows
from agent_hub.tasks import query, read, routes
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.tasks.test_captured import _topic
from tests.platform.hub.tasks.test_my_tasks import _capture, _hidden_wg

NOT_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}
KINDS = (
    ("needs_decision", "question", "idle"),
    ("needs_decision", "assigned", "idle"),
    ("needs_decision", "merge", "idle"),
    ("needs_decision", "credit_empty", "scheduling"),
    ("blocked", "session_failed", "failed"),
    ("blocked", "quota_wait", "idle"),
    ("done", "pull_draft", "idle"),
    ("done", "pull_hub_merge", "idle"),
    ("done", "idle", "idle"),
    ("done", "unstarted", "idle"),
    ("working", "working", "working"),
    ("working", "operation", "working"),
    ("pending", "starting", "starting"),
    ("pending", "queued", "scheduling"),
    ("pending", "test_vm", "pending"),
    ("unknown", "device_silent", "unknown"),
    ("done", "closed", "closed"),
)
"""The attention record and the state of the tasks `_many` writes: every situation, task state and state has one. Their
number shares no factor with the 2, 3 and 4 `_many` takes workgroups, persons and urgencies in turn by, so the tasks of
one kind lie in both workgroups."""


def _asked(desk: Desk, actor: Actor, **params: Any) -> dict[str, Any]:
    response = actor.browser.get(f"/v1/orgs/{desk.org}/tasks", params=params or None)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _listed(desk: Desk, actor: Actor, **params: Any) -> tuple[list[str], int]:
    """The IDs of the first page and the total."""
    body = _asked(desk, actor, **params)
    return [row["task_id"] for row in body["tasks"]], body["total"]


def _refused(desk: Desk, pointer: str, **params: Any) -> None:
    response = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/tasks", params=params, **NOT_CONTRACT)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [pointer]}},
    ), params


def _two_workgroups(desk: Desk) -> tuple[str, dict[str, str]]:
    """A workgroup only the admin reads, and tasks of both in turn, oldest first."""
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    hidden = _hidden_wg(desk)
    return hidden, {
        "first": _capture(desk, writer),
        "secret": _capture(desk, admin, wg=hidden, assignee_id=reader.id),
        "second": _capture(desk, admin, assignee_id=reader.id),
        "other secret": _capture(desk, admin, wg=hidden),
        "third": _capture(desk, writer),
    }


def _dashboard(desk: Desk) -> dict[str, str]:
    """Four tasks a second apart: a captured urgent task without a person, a captured normal one of the reader, a
    completed captured one and an agent task (inProgress)."""
    writer = desk.scene.writer
    found = {
        "urgent": _capture(desk, writer, urgency="urgent"),
        "mine": _capture(desk, writer, assignee_id=desk.scene.reader.id),
        "done": _capture(desk, writer),
    }
    desk.hub.clock.advance(1)
    found["agent"], _ = desk.started()
    desk.hub.clock.advance(1)
    response = writer.browser.put(f"/v1/tasks/{found['done']}/fields", json={"status": "completed"})
    assert response.status_code == 200, response.text
    return found


def _many(desk: Desk, hidden: str, topic: str) -> list[dict[str, Any]]:
    """Three tasks of each of `KINDS`, newest first, in turn in the desk's workgroup and in `hidden`, with every
    urgency, two persons or none, and `topic` or none."""
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    made: list[dict[str, Any]] = []
    for index in range(3 * len(KINDS)):
        category, reason, state = KINDS[index % len(KINDS)]
        wg, owner = (desk.wg, writer) if index % 2 == 0 else (hidden, admin)
        fields = {
            "urgency": read.URGENCY_KEYS[index % 4],
            "assignee_id": (reader.id, admin.id, None)[index % 3],
            "topic_id": (topic, None)[index // 2 % 2],
        }
        task = _capture(desk, owner, wg=wg, **{name: value for name, value in fields.items() if value is not None})
        status = {"closed": "completed", "assigned": "todo", "unstarted": "todo"}.get(reason, "inProgress")
        now = desk.hub.clock()
        desk.execute(
            "UPDATE hub.task SET state = %s, status = %s, closed_at = %s WHERE id = %s",
            state,
            status,
            now if state == "closed" else None,
            task,
        )
        desk.execute(
            "UPDATE hub.task_attention SET category = %s, reason = %s, ref_kind = NULL, ref_id = NULL, since = %s"
            " WHERE task_id = %s",
            category,
            reason,
            now,
            task,
        )
        made.append(
            {
                **fields,
                "id": task,
                "wg": wg,
                "state": state,
                "status": status,
                "overview": overview_of(category, reason),
                "situation": situation_of(category, reason),
                "work_state": work_state_of(category, reason),
                "open": state != "closed",
                "admin's": admin.id in (owner.id, fields["assignee_id"]),
            }
        )
    return made[::-1]


def _walked(desk: Desk, actor: Actor, **params: Any) -> tuple[list[str], int]:
    """The IDs of every page of two tasks and the total, the same on each page."""
    asked = {**params, "limit": "2"}
    body = _asked(desk, actor, **asked)
    total = body["total"]
    seen = [row["task_id"] for row in body["tasks"]]
    while body["next_before"] is not None:
        assert len(body["tasks"]) == 2, params
        body = _asked(desk, actor, **asked, before=body["next_before"])
        assert (body["total"], bool(body["tasks"])) == (total, True), params
        seen += [row["task_id"] for row in body["tasks"]]
    return seen, total


def test_the_later_pages_of_every_filter_go_on_where_the_page_before_ended(desk: Desk) -> None:
    """Every value of every filter, alone and together, over two workgroups: the pages hold each task the filter
    leaves once and in the list's order, and every page names their number."""
    hidden, topic = _hidden_wg(desk), _topic(desk)
    tasks = _many(desk, hidden, topic)
    admin, reader = desk.scene.admin, desk.scene.reader
    waiting = {"field": "overview", "op": "=", "value": "waiting"}
    still_open = {"field": "status", "op": "in", "values": ["todo", "inProgress"]}

    codes: dict[str, Any] = {
        "overview": OVERVIEW,
        "situation": SITUATIONS,
        "work_state": WORK_STATES,
        "state": sorted(TASK_STATES),
        "status": read.STATUS_KEYS,
        "urgency": read.URGENCY_KEYS,
    }
    # a request's parameters and what the tasks it leaves have in common
    asked: list[tuple[dict[str, Any], dict[str, Any]]] = [
        ({}, {}),
        *(({name: value}, {name: value}) for name, values in codes.items() for value in values),
        ({"assignee": reader.id}, {"assignee_id": reader.id}),
        ({"assignee": "none"}, {"assignee_id": None}),
        ({"topic": topic}, {"topic_id": topic}),
        ({"topic": "none"}, {"topic_id": None}),
        ({"mine": "0"}, {}),
        ({"mine": "1"}, {"admin's": True}),
        ({"wg": [hidden]}, {"wg": hidden}),
        ({"wg": [desk.wg, hidden]}, {}),
        ({"done_today": "UTC"}, {"state": "closed"}),
        ({"query": json.dumps({"where": still_open})}, {"open": True}),
        ({"query": json.dumps({"where": waiting})}, {"overview": "waiting"}),
        ({"mine": "1", "overview": "waiting"}, {"admin's": True, "overview": "waiting"}),
        ({"status": "inProgress", "urgency": "urgent"}, {"status": "inProgress", "urgency": "urgent"}),
    ]
    for params, common in asked:
        wanted = [task["id"] for task in tasks if common.items() <= task.items()]
        assert len(wanted) > 2, params  # more than one page
        assert _walked(desk, admin, **params) == (wanted, len(wanted)), params


def test_one_list_over_the_workgroups_by_the_latest_activity(desk: Desk) -> None:
    """The tasks of both workgroups in one order; while none of them changes, the pages hold each once and name the same
    total, with the rows and readers the list of a workgroup answers."""
    hidden, found = _two_workgroups(desk)
    admin = desk.scene.admin
    everything = [found[name] for name in ("third", "other secret", "second", "secret", "first")]
    assert _listed(desk, admin) == (everything, 5)
    seen: list[str] = []
    rows: dict[str, Any] = {}
    readers: dict[str, Any] = {}
    params: dict[str, Any] = {"limit": "2"}
    for size in (2, 2, 1):
        body = _asked(desk, admin, **params)
        assert (len(body["tasks"]), body["total"]) == (size, 5)
        assert [item["task_id"] for item in body["readers"]] == [row["task_id"] for row in body["tasks"]]
        seen += [row["task_id"] for row in body["tasks"]]
        rows |= {row["task_id"]: row for row in body["tasks"]}
        readers |= {item["task_id"]: item for item in body["readers"]}
        params["before"] = body["next_before"]
    assert (seen, params["before"]) == (everything, None)
    for wg in (desk.wg, hidden):
        one = admin.browser.get(f"/v1/workgroups/{wg}/tasks", params={"order": "activity"}).json()
        for row, item in zip(one["tasks"], one["readers"], strict=True):
            assert (rows.pop(row["task_id"]), readers.pop(row["task_id"])) == (row, item)
    assert (rows, readers) == ({}, {})
    # a page after the last task holds none and still names the total
    last = desk.rows("SELECT last_activity_at, id FROM hub.task WHERE id = %s", found["first"])[0]
    after = _asked(desk, admin, before=encode_cursor(*last))
    assert (after["tasks"], after["readers"], after["next_before"], after["total"]) == ([], [], None, 5)
    # the order is the hub's activity, also after a task moved
    desk.hub.clock.advance(1)
    moved = admin.browser.put(f"/v1/tasks/{found['first']}/fields", json={"urgency": "high"})
    assert moved.status_code == 200, moved.text
    order = [row["task_id"] for row in _asked(desk, admin)["tasks"]]
    activity = dict(desk.rows("SELECT id::text, last_activity_at FROM hub.task WHERE org_id = %s", desk.org))
    assert order == sorted(order, key=lambda task: (activity[task], task), reverse=True)


def test_a_task_with_new_activity_between_two_pages_is_on_no_later_page(desk: Desk) -> None:
    """Each page is a read of its own: a task that moves to the start of the list after the first page is on no later
    one, shown before or not, and a fresh first page starts with it; the total counts the list as it is then."""
    writer = desk.scene.writer
    tasks = [_capture(desk, writer) for _ in range(5)][::-1]
    first = _asked(desk, writer, limit="2")
    assert [row["task_id"] for row in first["tasks"]] == tasks[:2]
    for moved in (tasks[0], tasks[3]):  # one the first page showed and one it did not
        desk.hub.clock.advance(1)
        desk.execute("UPDATE hub.task SET last_activity_at = %s WHERE id = %s", desk.hub.clock(), moved)
    new = _capture(desk, writer)
    later = _asked(desk, writer, before=first["next_before"])
    assert ([row["task_id"] for row in later["tasks"]], later["next_before"]) == ([tasks[2], tasks[4]], None)
    assert (first["total"], later["total"]) == (5, 6)
    assert _listed(desk, writer) == ([new, tasks[3], tasks[0], tasks[1], tasks[2], tasks[4]], 6)


def test_rows_and_total_are_only_those_of_the_workgroups_the_caller_reads(desk: Desk) -> None:
    hidden, found = _two_workgroups(desk)
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    visible = [found[name] for name in ("third", "second", "first")]
    for actor in (writer, reader):
        assert _listed(desk, actor) == (visible, 3)
        assert _listed(desk, actor, limit="1") == (visible[:1], 3)
    # a task assigned to the reader in a workgroup the reader does not read is neither listed nor counted, by any filter
    assert _listed(desk, reader, mine="1") == ([found["second"]], 1)
    assert _listed(desk, reader, assignee=reader.id) == ([found["second"]], 1)
    assert _listed(desk, admin, assignee=reader.id) == ([found["second"], found["secret"]], 2)
    tree = json.dumps({"where": {"field": "workgroup", "op": "=", "value": hidden}})
    assert _listed(desk, reader, query=tree) == ([], 0)
    assert _listed(desk, admin, query=tree) == ([found["other secret"], found["secret"]], 2)
    # the workgroups a request names: one, several, and none the caller cannot read
    assert _listed(desk, admin, wg=[hidden]) == ([found["other secret"], found["secret"]], 2)
    assert _listed(desk, admin, wg=[hidden, desk.wg])[1] == 5
    assert _listed(desk, reader, wg=[desk.wg]) == (visible, 3)
    for chosen in ([hidden], [desk.wg, hidden], [new_id()]):
        response = reader.browser.get(f"/v1/orgs/{desk.org}/tasks", params={"wg": chosen})
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # access that ends takes the rows and the number with it
    ended = "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE user_id = %s"
    desk.execute(f"{ended} AND wg_id = %s", admin.id, hidden)
    assert _listed(desk, admin) == (visible, 3)
    desk.execute(ended, reader.id)
    assert _asked(desk, reader) == {"tasks": [], "readers": [], "next_before": None, "total": 0}
    # who is no member of the organization is answered as on the counters' route
    outsider = desk.scene.world.user()
    refused = outsider.browser.get(f"/v1/orgs/{desk.org}/tasks")
    counts = outsider.browser.get(f"/v1/orgs/{desk.org}/tasks/counts")
    assert refused.status_code in (403, 404)
    assert (refused.status_code, refused.json()) == (counts.status_code, counts.json())


def test_every_filter_keeps_the_tasks_of_the_workgroup_s_list_and_of_the_counters(desk: Desk) -> None:
    """With one workgroup the list is the workgroup's own list by activity, and its total the counters' total, under
    every filter both take."""
    found = _dashboard(desk)
    reader = desk.scene.reader
    asked: list[dict[str, str]] = [
        {},
        *({"overview": name} for name in OVERVIEW),
        *({"situation": name} for name in SITUATIONS),
        *({"work_state": name} for name in WORK_STATES),
        *({"status": name} for name in read.STATUS_KEYS),
        *({"urgency": name} for name in read.URGENCY_KEYS),
        {"state": "closed"},
        {"assignee": reader.id},
        {"assignee": "none"},
        {"topic": "none"},
        {"topic": new_id()},
        {"mine": "0"},
        {"mine": "1"},
        {"mine": "1", "overview": "waiting"},
        {"status": "todo", "urgency": "urgent", "assignee": "none"},
    ]
    sizes: set[int] = set()
    for params in asked:
        one = reader.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"order": "activity", **params})
        counted = reader.browser.get(f"/v1/orgs/{desk.org}/tasks/counts", params=params or None)
        ids, total = _listed(desk, reader, **params)
        assert ids == [row["task_id"] for row in one.json()["tasks"]], params
        assert total == counted.json()["total"] == len(ids), params
        sizes.add(total)
    assert sizes >= {0, 1, 2, 4}
    # "Finished today" of the reader's day
    assert _listed(desk, reader, done_today="UTC") == ([found["done"]], 1)
    # two days later, past the 12 hours of the test's browser sessions
    desk.execute("UPDATE hub.browser_session SET expires_at = expires_at + interval '2 days'")
    desk.hub.clock.advance(2 * 86400)
    assert _listed(desk, reader, done_today="UTC") == ([], 0)
    assert _listed(desk, reader, work_state="done") == ([found["done"]], 1)


def test_the_hub_part_of_a_query_is_one_more_filter(desk: Desk) -> None:
    """Plain clauses, clauses of the attention record and both keep the tasks the workgroup's list keeps; the list
    has its own order, so a query with one is refused."""
    found = _dashboard(desk)
    reader = desk.scene.reader
    still_open = {"field": "status", "op": "in", "values": ["todo", "inProgress"]}
    waiting = {"field": "overview", "op": "=", "value": "waiting"}
    todo = {"field": "situation", "op": "=", "value": "todo"}
    for tree, names in (
        (still_open, ("agent", "mine", "urgent")),
        (waiting, ("mine",)),
        ({"or": [waiting, todo]}, ("mine", "urgent")),
        ({"and": [{"not": waiting}, still_open]}, ("agent", "urgent")),
    ):
        text = json.dumps({"where": tree})
        one = reader.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"order": "activity", "query": text})
        ids, total = _listed(desk, reader, query=text, tz="Europe/Zurich")
        assert ids == [row["task_id"] for row in one.json()["tasks"]], tree
        assert (set(ids), total) == ({found[name] for name in names}, len(names)), tree
    text = json.dumps({"where": still_open})
    assert _listed(desk, reader, query=text, mine="1") == ([found["mine"]], 1)
    first = _asked(desk, reader, query=text, limit="2")
    second = _asked(desk, reader, query=text, limit="2", before=first["next_before"])
    assert (len(first["tasks"]), len(second["tasks"]), second["next_before"]) == (2, 1, None)
    assert (first["total"], second["total"]) == (3, 3)
    _refused(desk, "/query/order", query=json.dumps({"order": [{"field": "number", "dir": "asc"}]}))
    _refused(desk, "/query", query="[]")
    _refused(desk, "/tz", tz="Mars/Base")


def test_a_query_of_the_attention_record_starts_from_the_records_that_meet_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Few records that meet the query name the tasks of the list (`read._held`), also where another field is an
    alternative to them; more of them than `HELD_MAX`, and a query a task without a record meets, too, leave it to the
    walk. Both ways answer the same pages and totals."""
    admin = desk.scene.admin
    made = _many(desk, _hidden_wg(desk), _topic(desk))
    bare = made[0]["id"]
    desk.execute("DELETE FROM hub.task_attention WHERE task_id = %s", bare)
    held: list[int | None] = []
    first_read = read._held

    def noted(*given: Any) -> Any:
        found = first_read(*given)
        held.append(None if found is None else len(found))
        return found

    monkeypatch.setattr(read, "_held", noted)

    def situation(op: str, *codes: str) -> dict[str, Any]:
        return {"field": "situation", "op": op, **({"values": list(codes)} if codes else {})}

    def those(*codes: str | None) -> list[str]:
        return [task["id"] for task in made if task["id"] != bare and task["situation"] in codes]

    in_progress = {"field": "status", "op": "=", "value": "inProgress"}
    is_bare = {"field": "task", "op": "=", "value": bare}
    merge, both = those("merge"), those("merge", "todo")
    working = [task["id"] for task in made if task["id"] in both and task["status"] == "inProgress"]
    cases: tuple[tuple[dict[str, Any], list[str], list[int | None]], ...] = (
        (situation("not_in", *SITUATIONS), [], [0]),
        (situation("in", "merge"), merge, [len(merge)]),
        ({"and": [situation("in", "merge", "todo"), in_progress]}, working, [len(both)]),
        ({"or": [situation("in", "merge"), situation("in", "todo")]}, both, [len(both)]),
        # a task without a record meets it, too
        (situation("empty"), [task["id"] for task in made if task["id"] == bare or task["situation"] is None], [None]),
        # another field is an alternative to the record: alone, beside a requirement, and written with `not`
        ({"or": [situation("in", "merge"), is_bare]}, [bare, *merge], [len(merge)]),
        ({"or": [{"and": [situation("in", "merge"), in_progress]}, is_bare]}, [bare, *merge], [len(merge)]),
        ({"and": [{"or": [situation("in", "merge"), is_bare]}, in_progress]}, merge, [len(merge)]),
        ({"not": {"and": [{"not": situation("in", "merge")}, {"not": is_bare}]}}, [bare, *merge], [len(merge)]),
        # nothing is required of the record
        (is_bare, [bare], []),
    )
    assert merge
    assert working
    # more alternatives than the hub combines: what it leaves out is still checked
    pairs = [
        {"or": [situation("in", "merge", code), {"field": "task", "op": "in", "values": [bare, other["id"]]}]}
        for code, other in zip(("answer", "person", "todo", "stuck", "pull"), made[1:], strict=False)
    ]
    assert 2 ** len(pairs) > query.MAX_WAYS
    for bound in (read.HELD_MAX, 0):
        monkeypatch.setattr(read, "HELD_MAX", bound)
        for tree, expected, counts in cases:
            held.clear()
            assert _walked(desk, admin, query=json.dumps({"where": tree})) == (expected, len(expected)), (bound, tree)
            assert set(held) == {None if bound == 0 and count else count for count in counts}, (bound, tree)
        assert _walked(desk, admin, query=json.dumps({"where": {"and": pairs}})) == ([bare, *merge], 1 + len(merge))
    # too many records in all, few that match by themselves: the others are found by what is asked of the task beside
    monkeypatch.setattr(read, "HELD_MAX", len(merge))
    held.clear()
    either = {"or": [situation("in", "merge"), {"and": [situation("not_empty"), {**is_bare, "op": "!="}, in_progress]}]}
    wanted = [task["id"] for task in made if task["situation"] and task["status"] == "inProgress"]
    assert _walked(desk, admin, query=json.dumps({"where": either})) == (wanted, len(wanted))
    assert set(held) == {None, len(merge)}


def test_a_query_answers_from_one_snapshot(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The records that meet a query are read before the list, in the same snapshot: while one task ceases to match and
    another comes to between the two reads, the answer is that of the time before, not an empty list."""
    writer = desk.scene.writer
    first, second = _capture(desk, writer), _capture(desk, writer)
    record = (
        "UPDATE hub.task_attention SET category = %s, reason = %s, ref_kind = NULL, ref_id = NULL WHERE task_id = %s"
    )
    desk.execute(record, "needs_decision", "merge", first)
    desk.execute(record, "working", "working", second)
    merge = json.dumps({"where": {"field": "situation", "op": "in", "values": ["merge"]}})
    first_read = read._held
    changes = [("working", "working", first), ("needs_decision", "merge", second)]

    def overtaken(*given: Any) -> Any:
        found = first_read(*given)
        while changes:
            desk.execute(record, *changes.pop())
        return found

    monkeypatch.setattr(read, "_held", overtaken)
    assert _listed(desk, writer, query=merge) == ([first], 1)
    assert changes == []
    assert _listed(desk, writer, query=merge) == ([second], 1)


def test_a_later_page_and_its_total_are_of_one_snapshot(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """With a total at its bound a later page is a statement of its own, also without a query: while the last task
    ceases to match between the two, the answer is that of the time before, not its total beside an empty page."""
    writer = desk.scene.writer
    tasks = [_capture(desk, writer) for _ in range(3)][::-1]
    desk.execute("UPDATE hub.task SET urgency = 'urgent' WHERE id = ANY(%s::uuid[])", tasks)
    monkeypatch.setattr(read, "ORG_TOTAL_MAX", 2)
    first = _asked(desk, writer, urgency="urgent", limit="2")
    assert ([row["task_id"] for row in first["tasks"]], first["total"]) == (tasks[:2], 3)
    columns = rows.task_columns
    statements: list[Any] = []

    def overtaken(*given: Any) -> str:
        statements.append(given)
        if len(statements) == 2:  # the total is read, the page is not
            desk.execute("UPDATE hub.task SET urgency = 'normal' WHERE id = %s", tasks[2])
        return columns(*given)

    monkeypatch.setattr(rows, "task_columns", overtaken)
    later = {"urgency": "urgent", "limit": "2", "before": first["next_before"]}
    assert _listed(desk, writer, **later) == ([tasks[2]], 3)
    assert len(statements) == 2
    assert _listed(desk, writer, **later) == ([], 2)


def test_the_plain_first_page_reads_rights_and_tasks_from_one_snapshot(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The workgroups the caller reads are read before the tasks: while the caller's access ends between the two and a
    task comes to the list only after that, the answer is that of the time before and does not hold the task."""
    reader, writer = desk.scene.reader, desk.scene.writer
    before, after = _capture(desk, writer, urgency="urgent"), _capture(desk, writer)
    ended: list[bool] = []

    def overtaken(*given: Any) -> Any:
        found = readable_workgroups(*given)
        if not ended:
            ended.append(True)
            desk.execute("UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE user_id = %s", reader.id)
            desk.execute("UPDATE hub.task SET urgency = 'urgent' WHERE id = %s", after)
        return found

    monkeypatch.setattr(routes, "readable_workgroups", overtaken)
    assert _listed(desk, reader, urgency="urgent") == ([before], 1)
    assert ended == [True]
    assert _listed(desk, reader, urgency="urgent") == ([], 0)


def test_the_list_takes_every_clause_of_a_joined_condition(desk: Desk) -> None:
    """The statement checks each clause it is given beside its join of the attention record, however many they are, and
    the filters after them."""
    writer = desk.scene.writer
    first, second, _other = (_capture(desk, writer) for _ in range(3))
    working = "UPDATE hub.task_attention SET category = 'working', reason = 'working' WHERE task_id = ANY(%s::uuid[])"
    desk.execute(working, [first, second])
    desk.execute("UPDATE hub.task SET urgency = 'urgent' WHERE id = %s", first)
    joins = [f"CROSS JOIN LATERAL ({codes}) {alias}" for alias, codes in read.COUNTED_SOURCES.items()]
    clauses, params = ["att.situation = %s", "t.urgency = %s"], ["working", "urgent"]
    with desk.hub.pool.connection() as connection:
        for count, state, wanted in ((1, None, [second, first]), (2, None, [first]), (2, "closed", [])):
            found = read.list_org_tasks(
                connection,
                UUID(desk.org),
                [UUID(desk.wg)],
                state=state,
                before=None,
                limit=10,
                ticket=read.TicketFilter(),
                joined=(clauses[:count], params[:count], joins),
            )
            assert ([row["task_id"] for row in found["tasks"]], found["total"]) == (wanted, len(wanted))


def test_the_total_is_counted_up_to_its_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """One more than the bound means more than it, on every page; at the bound the total is exact."""
    writer = desk.scene.writer
    tasks = [_capture(desk, writer) for _ in range(4)][::-1]
    monkeypatch.setattr(read, "ORG_TOTAL_MAX", 4)
    assert _listed(desk, writer) == (tasks, 4)
    monkeypatch.setattr(read, "ORG_TOTAL_MAX", 2)
    first = _asked(desk, writer, limit="3")
    second = _asked(desk, writer, limit="3", before=first["next_before"])
    assert (first["total"], second["total"]) == (3, 3)
    assert [row["task_id"] for row in (*first["tasks"], *second["tasks"])] == tasks
    # with a total at its bound the later pages go on behind it, with a filter and with a query of the attention record
    some = json.dumps({"where": {"field": "situation", "op": "not_empty"}})
    for params in ({}, {"mine": "1"}, {"query": some}):
        assert _walked(desk, writer, **params) == (tasks, 3), params


def test_a_value_outside_its_form_is_refused_with_its_pointer(desk: Desk) -> None:
    for name, value in (
        ("state", "open"),
        ("before", "nope"),
        ("status", "open"),
        ("urgency", "huge"),
        ("assignee", "me"),
        ("topic", "x"),
        ("overview", "closed"),
        ("situation", "x"),
        ("work_state", "no_agent"),
        ("done_today", "yes"),
        ("mine", "true"),
        ("wg", "x"),
        ("wg", [new_id() for _ in range(routes.WG_MAX + 1)]),
    ):
        _refused(desk, f"/{name}", **{name: value})
    # an empty value is a value outside its form, never a parameter left out
    for name in ("state", "before", "status", "urgency", "assignee", "topic", "overview", "situation", "work_state"):
        _refused(desk, f"/{name}", **{name: ""})
    for name in ("done_today", "mine", "wg", "query", "tz"):
        _refused(desk, f"/{name}", **{name: ""})
    # cursors of the right shape whose time no date holds, the second longer than any cursor of the hub
    for micros in (10**100, 10**400):
        cursor = json.dumps({"at": micros, "id": new_id()}, separators=(",", ":"))
        _refused(desk, "/before", before=b64u_encode(cursor.encode()))
    # a page size outside its bounds, also with more digits than Python converts, and `order`: the list has one order,
    # so it is no parameter
    sizes = ("0", "", str(read.LIST_MAX + 1), "1" * 5000)
    for params in (*({"limit": size} for size in sizes), {"order": "activity"}):
        response = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/tasks", params=params, **NOT_CONTRACT)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), params
    assert desk.scene.writer.browser.get("/v1/orgs/x/tasks", **NOT_CONTRACT).status_code == 404


@switched_off
def test_switched_off_the_list_answers_without_readers(desk: Desk) -> None:
    """While `work_management` is off the list and its total answer as well, without what belongs to that feature."""
    task = _capture(desk, desk.scene.writer)
    body = _asked(desk, desk.scene.reader)
    assert ([row["task_id"] for row in body["tasks"]], body["next_before"], body["total"]) == ([task], None, 1)
    assert set(body) == {"tasks", "next_before", "total"}
