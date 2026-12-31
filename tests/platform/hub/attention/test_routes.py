"""U-HUB-attention (reads): `GET /v1/orgs/{org}/attention` and `GET /v1/orgs/{org}/attention/summary` - the order of
each category, the cursor in both orders, the filters, the counters and the rights: a member who cannot read a
workgroup never sees its tasks, not even in a counter (03-api.md section 4.6, ADR-076 sections 4 and 6; KOR-39)."""

from __future__ import annotations

import itertools
import json
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from agent_hub.attention import read
from agent_hub.attention.derive import CATEGORIES, OVERVIEW, overview_of, situation_of
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.http import limits
from tests.platform.hub.attention import test_list_timing
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.attention.test_list_timing import volume
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor, new_id

__all__ = ["volume"]

NOT_CONTRACT = {"contract": False}
KINDS = (
    ("needs_decision", "question"),
    ("needs_decision", "assigned"),
    ("needs_decision", "merge"),
    ("needs_decision", "credit_empty"),
    ("blocked", "session_failed"),
    ("blocked", "quota_wait"),
    ("working", "working"),
    ("pending", "queued"),
    ("unknown", "device_silent"),
    ("done", "idle"),
    ("done", "unstarted"),
    ("done", "pull_draft"),
    ("done", "closed"),
)
"""One record of every situation and the closed one."""


def _cursor_at(micros: int) -> str:
    """A cursor of the right shape whose time is `micros`."""
    return b64u_encode(json.dumps({"at": micros, "id": new_id()}, separators=(",", ":")).encode())


def _second_workgroup(situation: Situation) -> str:
    """A workgroup of the org that `writer` writes and `reader` cannot read."""
    scene = situation.scene
    wg = new_id()
    scene.draft.add("wg_create", scene.admin, wg=wg, epoch=1)
    scene.draft.add("grant", scene.admin, subject=scene.writer.id, wg=wg, access="write")
    response = scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", wg, 1, [scene.admin, scene.writer]))
    assert response.status_code == 200, response.text
    return wg


def _get(actor: Actor, org: str, suffix: str = "", **params: str) -> httpx.Response:
    return actor.browser.get(f"/v1/orgs/{org}/attention{suffix}", params=params)


def _page(situation: Situation, actor: Actor, /, **params: str) -> dict[str, Any]:
    response = _get(actor, situation.desk.org, **params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _all(situation: Situation, actor: Actor, /, **params: str) -> list[str]:
    """Every task ID of a list, page by page; `params` may hold the query parameter `situation` too."""
    found: list[str] = []
    query = dict(params)
    while True:
        body = _page(situation, actor, **query)
        found.extend(item["task"]["task_id"] for item in body["items"])
        if body["next_before"] is None:
            return found
        query["before"] = body["next_before"]


def _records(situation: Situation, wg: str, owner: str, kind: tuple[str, str], times: list[datetime]) -> list[str]:
    tasks = []
    for since in times:
        task = situation.insert_task(wg, owner)
        situation.insert_record(task, wg, owner, kind, since)
        tasks.append(task)
    return tasks


def test_lists_are_ordered_per_category_and_paged_in_both_orders(situation: Situation) -> None:
    scene, wg = situation.scene, situation.desk.wg
    now = situation.hub.clock()
    times = [now - timedelta(minutes=minutes) for minutes in (5, 1, 9, 1, 3, 7, 1)]
    waiting = _records(situation, wg, scene.writer.id, ("needs_decision", "question"), times)
    running = _records(situation, wg, scene.writer.id, ("working", "working"), times)
    ascending = [task for _since, task in sorted(zip(times, waiting, strict=True))]
    descending = [task for _since, task in sorted(zip(times, running, strict=True), reverse=True)]
    assert _all(situation, scene.reader, category="needs_decision", limit="3") == ascending
    assert _all(situation, scene.reader, category="working", limit="2") == descending
    assert _all(situation, scene.reader, category="working") == descending
    assert _all(situation, scene.reader, category="blocked") == []
    first = _page(situation, scene.reader, category="needs_decision", limit="7")
    assert first["next_before"] is None
    item = first["items"][0]
    assert item["task"]["task_id"] == item["attention"]["task_id"] == ascending[0]
    assert item["attention"]["category"] == "needs_decision"
    assert item["task"]["wg_id"] == wg


def test_a_member_never_sees_a_workgroup_it_cannot_read(situation: Situation) -> None:
    scene, wg = situation.scene, situation.desk.wg
    hidden_wg = _second_workgroup(situation)
    now = situation.hub.clock()
    visible = _records(situation, wg, scene.writer.id, ("blocked", "session_failed"), [now])
    hidden = _records(situation, hidden_wg, scene.writer.id, ("blocked", "session_failed"), [now])
    _records(situation, hidden_wg, scene.writer.id, ("needs_decision", "question"), [now])
    assert _all(situation, scene.reader, category="blocked") == visible
    assert sorted(_all(situation, scene.writer, category="blocked")) == sorted(visible + hidden)
    assert _get(scene.reader, situation.desk.org, "/summary").json() == {
        "needs_decision": 0,
        "needs_decision_mine": 0,
        "needs_decision_mine_tasks": 0,
        "blocked": 1,
        "working": 0,
        "done_since": 0,
        "open_working": 0,
        "open_pending": 0,
        "open_unknown": 0,
        "open_waiting": 0,
        "open_no_agent": 1,
        "closed_since": 0,
        "open_answer": 0,
        "open_person": 0,
        "open_merge": 0,
        "open_decision": 0,
        "open_stuck": 1,
        "open_paused": 0,
        "open_pull": 0,
        "open_result": 0,
        "open_todo": 0,
        "open_total": 1,
    }
    assert _get(scene.writer, situation.desk.org, "/summary").json()["needs_decision"] == 1
    assert _get(scene.writer, situation.desk.org, "/summary").json()["open_waiting"] == 1
    assert _all(situation, scene.reader, overview="no_agent") == visible
    assert _all(situation, scene.reader, overview="waiting") == []
    lonely = situation.scene.world.user()
    situation.scene.world.join(scene.draft, lonely)
    assert _all(situation, lonely, category="blocked") == []
    assert set(_get(lonely, situation.desk.org, "/summary").json().values()) == {0}


def test_filters_mine_and_since(situation: Situation) -> None:
    scene, wg = situation.scene, situation.desk.wg
    now = situation.hub.clock()
    old = _records(situation, wg, scene.writer.id, ("needs_decision", "approval"), [now - timedelta(hours=2)])
    mine = _records(situation, wg, scene.reader.id, ("needs_decision", "question"), [now - timedelta(minutes=1)])
    assert _all(situation, scene.reader, category="needs_decision", mine="1") == mine
    assert _all(situation, scene.reader, category="needs_decision", mine="0") == old + mine
    since = format_time(now - timedelta(hours=1))
    assert _all(situation, scene.reader, category="needs_decision", since=since) == mine
    summary = _get(scene.reader, situation.desk.org, "/summary").json()
    assert (summary["needs_decision"], summary["needs_decision_mine"]) == (2, 1)


def test_the_later_pages_of_every_filter_go_on_where_the_page_before_ended(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every category, overview and situation, each alone, with `mine`, with `since` and with both: the pages of two
    records hold each record the filters leave once and in the list's order, also those of the same instant."""
    for kind in limits.PER_MINUTE:  # the test reads the lists, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    scene, wg = situation.scene, situation.desk.wg
    reader, writer = scene.reader.id, scene.writer.id
    now = situation.hub.clock()
    times = [now - timedelta(minutes=minutes) for minutes in (9, 1, 4, 1)]
    recent = now - timedelta(minutes=5)
    records: list[dict[str, Any]] = []
    for (category, reason), owner in itertools.product(KINDS, (writer, reader)):
        waits_for = owner
        tasks = _records(situation, wg, owner, (category, reason), times)
        if reason == "assigned":  # it waits for the person it was captured for, not for its owner
            waits_for = reader if owner == writer else writer
            situation.desk.execute(
                "UPDATE hub.task_attention SET ref_kind = 'user', ref_id = %s WHERE task_id = ANY(%s::uuid[])",
                waits_for,
                tasks,
            )
        records += [
            {
                "task": task,
                "since": entered,
                "mine": waits_for == reader,
                "category": category,
                "overview": overview_of(category, reason),
                "situation": situation_of(category, reason) or read.CLOSED_LIST,
            }
            for entered, task in zip(times, tasks, strict=True)
        ]
    lists = [("category", name) for name in CATEGORIES]
    lists += [("overview", name) for name in OVERVIEW]
    lists += [("situation", name) for name in read.LIST_SITUATIONS]
    mine, since = {"mine": "1"}, {"since": format_time(recent)}
    filters: list[dict[str, str]] = [{}, mine, since, {**mine, **since}]
    for (name, value), more in itertools.product(lists, filters):
        kept = [record for record in records if record[name] == value]
        params = {name: value, **more}
        if "mine" in params:
            kept = [record for record in kept if record["mine"]]
        if "since" in params:
            kept = [record for record in kept if record["since"] >= recent]
        assert len(kept) > 2, params  # more than one page
        newest_first = kept[0]["category"] != "needs_decision"
        kept.sort(key=lambda record: (record["since"], record["task"]), reverse=newest_first)
        assert _all(situation, scene.reader, limit="2", **params) == [record["task"] for record in kept], params
        first = _page(situation, scene.reader, limit="2", **params)
        assert first["total"] == len(kept), params
        assert "total" not in _page(situation, scene.reader, limit="2", before=first["next_before"], **params), params


def test_the_total_of_a_list_counts_what_the_reader_sees_up_to_its_bound(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One more than `read.TOTAL_MAX` says "more": over the categories of an overview together, never of a workgroup the
    caller cannot read, and 0 for a list without a record."""
    scene, wg, now = situation.scene, situation.desk.wg, situation.hub.clock()
    hidden = _second_workgroup(situation)
    times = [now - timedelta(minutes=minute) for minute in range(4)]
    _records(situation, wg, scene.writer.id, ("blocked", "session_failed"), times[:3])
    _records(situation, wg, scene.writer.id, ("done", "idle"), times[:2])
    _records(situation, hidden, scene.writer.id, ("blocked", "session_failed"), times)

    def totals(actor: Actor) -> list[int]:
        lists = ({"category": "blocked"}, {"category": "done"}, {"overview": "no_agent"}, {"category": "working"})
        return [_page(situation, actor, limit="1", **asked)["total"] for asked in lists]

    assert read.TOTAL_MAX == 1000
    assert (totals(scene.reader), totals(scene.writer)) == ([3, 2, 5, 0], [7, 2, 9, 0])
    monkeypatch.setattr(read, "TOTAL_MAX", 3)
    assert (totals(scene.reader), totals(scene.writer)) == ([3, 2, 4, 0], [4, 2, 4, 0])


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """`quiet` without its bound on the time of the autovacuum workers, which only a measurement needs."""
    with database.admin() as admin:
        admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {', '.join(tables)}")


@pytest.fixture
def many(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Situation:
    """The volume of the timing test in small numbers: 15,000 tasks of the organization and as many of another one, so
    the reader sees more tasks of every category than a total counts (1,500 each `working`, `blocked`, `pending` and
    `unknown`; of the `unknown` ones 1,167 lie in a workgroup the reader reads, the fewest)."""
    small = {"TASKS": 15_000, "WORKGROUPS": 45, "READABLE": 40, "LINKS": 20, "LINKED": (3, 9, 12, 18, 27, 14_994)}
    for name, value in small.items():
        monkeypatch.setattr(test_list_timing, name, value)
    monkeypatch.setattr(test_list_timing, "quiet", _vacuumed)
    found: Situation = request.getfixturevalue("volume")
    return found


def test_a_page_of_many_tasks_reads_the_tasks_of_the_page_alone(many: Situation) -> None:
    """Whether the planner knows the values or not (its custom and its generic plan), the statement of a list never
    scans the tasks, sessions or links and reads no more tasks than the page asks for. The first page of a category
    names a cursor, counts up to the bound of the total and every link of its tasks; the last one ends early and names
    no total. Every list answers full pages of 100 as well, the second without a task of the first and without a total.
    The lists that never fill a page hold and count all of their own records."""
    test_list_timing._reads_the_page_alone(many)
    reader = many.scene.reader
    for category in CATEGORIES:
        first = _page(many, reader, category=category, limit="10")
        assert (len(first["items"]), first["total"]) == (10, read.TOTAL_MAX + 1), category
        assert first["next_before"] is not None, category
        assert max(item["task"]["pr_links"] for item in first["items"]) == test_list_timing.LINKS, category
        cursor = test_list_timing._near_the_end(many, category)
        last = _page(many, reader, category=category, limit="10", before=cursor)
        assert (len(last["items"]), last["next_before"], "total" in last) == (test_list_timing.LAST, None, False)
    since = format_time(many.hub.clock() - test_list_timing.SINCE)
    for name, params in test_list_timing.QUERIES.items():
        asked = {**params, "limit": "100", **({"since": since} if "since" in params else {})}
        first = _page(many, reader, **asked)
        assert len(first["items"]) == 100 < first["total"] <= read.TOTAL_MAX + 1, name
        assert first["next_before"] is not None, name
        if name.startswith("category"):
            assert first["total"] == read.TOTAL_MAX + 1, name
            assert max(item["task"]["pr_links"] for item in first["items"]) == test_list_timing.LINKS, name
        second = _page(many, reader, **asked, before=first["next_before"])
        assert (len(second["items"]), "total" in second) == (100, False), name
        assert len({item["task"]["task_id"] for item in (*first["items"], *second["items"])}) == 200, name
    for name, own in (("done", 5), ("needs_decision", 0)):  # every 3,000th task is the admin's, all of them closed
        few = _page(many, many.scene.admin, category=name, mine="1", limit="100")
        assert (len(few["items"]), few["next_before"], few["total"]) == (own, None, own), name
    short = _page(many, reader, **{**test_list_timing.SHORT, "since": since, "limit": "100"})
    assert test_list_timing.ROWS < len(short["items"]) == short["total"] < 100


def test_the_summary_counts_recently_finished_tasks(situation: Situation) -> None:
    scene, wg = situation.scene, situation.desk.wg
    now = situation.hub.clock()
    _records(situation, wg, scene.writer.id, ("done", "idle"), [now - timedelta(hours=1), now - timedelta(hours=30)])
    _records(situation, wg, scene.writer.id, ("done", "closed"), [now - timedelta(hours=23)])
    _records(situation, wg, scene.writer.id, ("working", "working"), [now - timedelta(days=9)])
    summary = _get(scene.writer, situation.desk.org, "/summary").json()
    assert (summary["done_since"], summary["working"]) == (2, 1)
    week = _get(scene.writer, situation.desk.org, "/summary", since="2026-11-01T00:00:00.000Z").json()
    assert week["done_since"] == 3
    assert timedelta(hours=24) == read.DONE_WINDOW


def test_the_overview_counts_every_open_task_once_and_lists_it(situation: Situation) -> None:
    """The start page's numbers: every record of an open task in exactly one, `done/closed` in none; the list of
    an overview holds exactly the counted tasks, in the order of its categories and paged by the cursor."""
    scene, wg = situation.scene, situation.desk.wg
    now = situation.hub.clock()
    minutes = [now - timedelta(minutes=value) for value in (4, 1, 6)]
    running = _records(situation, wg, scene.writer.id, ("working", "working"), minutes[:1])
    running += _records(situation, wg, scene.writer.id, ("working", "operation"), minutes[1:2])
    running += _records(situation, wg, scene.writer.id, ("working", "subagents"), minutes[2:])
    pending = _records(situation, wg, scene.writer.id, ("pending", "queued"), minutes[:1])
    pending += _records(situation, wg, scene.writer.id, ("pending", "test_vm"), minutes[1:2])
    unknown = _records(situation, wg, scene.writer.id, ("unknown", "device_silent"), minutes[:1])
    waiting = _records(situation, wg, scene.writer.id, ("needs_decision", "question"), minutes[:1])
    waiting += _records(situation, wg, scene.writer.id, ("needs_decision", "approval"), minutes[2:])
    waiting += _records(situation, wg, scene.writer.id, ("needs_decision", "device_missing"), minutes[1:2])
    idle = _records(situation, wg, scene.writer.id, ("done", "idle"), [now - timedelta(days=30)])
    failed = _records(situation, wg, scene.writer.id, ("blocked", "session_failed"), minutes[1:2])
    _records(situation, wg, scene.writer.id, ("done", "closed"), minutes)
    summary = _get(scene.reader, situation.desk.org, "/summary").json()
    assert (summary["open_working"], summary["open_waiting"], summary["open_no_agent"]) == (3, 3, 2)
    assert (summary["open_pending"], summary["open_unknown"]) == (2, 1)
    assert summary["open_working"] == summary["working"]
    assert summary["open_waiting"] == summary["needs_decision"]
    assert summary["open_no_agent"] == summary["blocked"] + 1
    assert summary["open_total"] == 11  # every open task once: the sum of the situations (HOME-TOTALS)
    assert _all(situation, scene.reader, overview="working", limit="1") == [running[1], running[0], running[2]]
    assert _all(situation, scene.reader, overview="waiting", limit="2") == [waiting[1], waiting[0], waiting[2]]
    assert _all(situation, scene.reader, overview="no_agent", limit="1") == failed + idle
    assert _all(situation, scene.reader, overview="no_agent", mine="1") == []
    listed = [_all(situation, scene.reader, overview=name) for name in OVERVIEW]
    assert sorted(task for tasks in listed for task in tasks) == sorted(
        running + pending + unknown + waiting + idle + failed
    )


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({}, "/category"),
        ({"category": "stuck"}, "/category"),
        ({"overview": "closed"}, "/overview"),
        ({"overview": "no_agent", "category": "blocked"}, "/category"),
        ({"situation": "blocked"}, "/situation"),
        ({"situation": "answer", "category": "blocked"}, "/category"),
        ({"situation": "answer", "overview": "working"}, "/overview"),
        ({"category": "done", "mine": "yes"}, "/mine"),
        ({"category": "done", "limit": "101"}, "/limit"),
        ({"category": "done", "limit": "0"}, "/limit"),
        ({"category": "done", "since": "yesterday"}, "/since"),
        ({"category": "done", "since": "2026-02-31T00:00:00.000Z"}, "/since"),
        ({"category": "done", "before": "not-a-cursor"}, "/before"),
        # an empty value is a value outside its form, never a parameter left out
        ({"category": ""}, "/category"),
        ({"overview": ""}, "/overview"),
        ({"situation": ""}, "/situation"),
        ({"category": "done", "mine": ""}, "/mine"),
        ({"category": "done", "limit": ""}, "/limit"),
        ({"category": "done", "since": ""}, "/since"),
        ({"category": "done", "before": ""}, "/before"),
        # more digits than Python converts, and cursors whose time no date holds: refused, never a failure
        ({"category": "done", "limit": "1" * 5000}, "/limit"),
        ({"category": "done", "before": _cursor_at(10**100)}, "/before"),
        ({"category": "done", "before": _cursor_at(10**400)}, "/before"),
    ],
)
def test_malformed_queries_are_refused(situation: Situation, params: dict[str, str], pointer: str) -> None:
    response = situation.scene.reader.browser.get(
        f"/v1/orgs/{situation.desk.org}/attention", params=params, extensions=NOT_CONTRACT
    )
    assert response.status_code == 400, response.text
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": [pointer]}}


def test_a_malformed_since_of_the_summary_is_refused(situation: Situation) -> None:
    response = situation.scene.reader.browser.get(
        f"/v1/orgs/{situation.desk.org}/attention/summary", params={"since": "now"}, extensions=NOT_CONTRACT
    )
    assert response.status_code == 400
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/since"]}}


@pytest.mark.parametrize("suffix", ["", "/summary"])
def test_strangers_and_unknown_orgs_get_not_found(situation: Situation, suffix: str) -> None:
    params = {"category": "done"} if not suffix else {}
    for actor, org in (
        (situation.scene.stranger, situation.desk.org),
        (situation.scene.reader, new_id()),
        (situation.scene.reader, "not-an-id"),
    ):
        response = actor.browser.get(f"/v1/orgs/{org}/attention{suffix}", params=params)
        assert response.status_code == 404, (actor, org)
        assert response.json()["error"] == "not_found"
