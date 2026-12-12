"""U-HUB-contexts (ADR-930): who made a pull request, in every workgroup the caller reads, in one read - the places a
link or a row names with the workgroup route's answer, the tasks with their number, owner, person and sealed title, the
workgroups the caller does not read (never looked at), the refusals of malformed requests, the read audit and the
speed bound of the lookup."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import who
from agent_hub.crypto import context
from agent_hub.operations import limits
from tests.platform.hub.agents.support import agent_client, stored_agent
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import done, involve, path, sealed, subagent
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

REPO = "Example-Org/Example-Repo"
TAG = context.pr_link_tag(context.pr_link_key(WK), REPO, 544)
NOTHING = context.pr_link_tag(context.pr_link_key(WK), REPO, 999)
BODY = "S" * 378 + "Q"
ROUTE = "/v1/me/pr-involvement"
BOUND_S = 0.1
"""The lookup's bound on the hub (ADR-930): 100 ms for the whole route, audit included."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def at(wg: str, tag: str = TAG, epoch: int = 1) -> str:
    return f"{wg}.{epoch}.{tag}"


def ask(client: Any, *places: str) -> tuple[int, Any]:
    return error(client.get(ROUTE, params=[("at", place) for place in places]))


def titled(ops: Ops, task: str, times: int = 2) -> None:
    """`task.meta` events of the task's title, as a person's client appends them (the newest one counts)."""
    scene = ops.scene
    for _ in range(times):
        event = scene.wg_event(scene.writer, "task.meta", task=task)
        response = scene.writer.browser.post("/v1/events", json={"events": [{"event": event}]})
        assert response.status_code == 200, response.text


def created(checkpoints: Checkpoints, ops: Ops, *, title: bool = True) -> tuple[str, str, str]:
    """Task A opens the pull request (link and row), a review subagent reviews it: `(task, main, review)`."""
    task, main = ops.session()
    if title:
        titled(ops, task)
    operation = done(ops, main, "github.create_pull_request")
    body = sealed(task, f"device:{main}", wg=ops.scene.wg)
    linked = checkpoints.client().post(
        "/v1/device/pr-links", json={"session_id": main, "epoch": 1, "tag": TAG, "sealed": body}
    )
    assert error(linked) == (200, {"replayed": False})
    assert involve(ops, main, operation, "created") == (200, {"replayed": False})
    ops.hub.clock.advance(5)
    review = subagent(ops, task, main)
    assert involve(ops, review, done(ops, review, "review.verdict"), "reviewed") == (200, {"replayed": False})
    return task, main, review


def hidden_workgroup(ops: Ops) -> str:
    """A second workgroup of the org that only the writer reads (not the reader)."""
    scene = ops.scene
    wg = new_id()
    scene.draft.add("wg_create", scene.admin, wg=wg, epoch=1)
    scene.draft.add("grant", scene.admin, subject=scene.writer.id, wg=wg, access="write")
    response = scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", wg, 1, [scene.admin, scene.writer]))
    assert response.status_code == 200, response.text
    return wg


def test_one_read_names_the_task_the_person_and_the_sessions(checkpoints: Checkpoints, ops: Ops) -> None:
    scene, desk = ops.scene, ops.desk
    task, main, review = created(checkpoints, ops)
    ops.hub.clock.advance(5)
    other, pusher = ops.session()
    titled(ops, other, 1)
    assert involve(ops, pusher, done(ops, pusher, "github.push"), "pushed") == (200, {"replayed": False})
    status, found = ask(scene.reader.browser, at(scene.wg), at(scene.wg, NOTHING), at(scene.wg, epoch=2))
    assert status == 200
    # one place: the tag a link and rows name, exactly as the workgroup route answers it; the others are left out
    workgroup = error(scene.reader.browser.get(path(ops)))[1]
    assert found["places"] == [{"wg_id": scene.wg, "org_id": scene.org, "epoch": 1, "tag": TAG, "answer": workgroup}]
    assert found["unread"] == []
    tasks = {item["task_id"]: item for item in found["tasks"]}
    assert [item["task_id"] for item in found["tasks"]] == [task, other]
    numbers = dict(desk.rows("SELECT id::text, number FROM hub.task WHERE id = ANY(%s::uuid[])", [task, other]))
    for task_id in (task, other):
        item = tasks[task_id]
        assert (item["org_id"], item["wg_id"], item["state"]) == (scene.org, scene.wg, "working")
        assert item["number"] == numbers[task_id]
        assert (item["owner_id"], item["owner_kind"], item["person_id"]) == (scene.writer.id, "user", scene.writer.id)
        # the newest task.meta event exactly as stored: the client opens the title, the hub never reads it
        title = item["title"]
        assert title["event"]["header"]["kind"] == "task.meta"
        assert title["event"]["header"]["task"] == task_id
        newest = desk.rows(
            "SELECT max(scope_seq) FROM hub.event WHERE task_id = %s AND kind = 'task.meta'", UUID(task_id)
        )
        assert title["scope_seq"] == newest[0][0]
    sessions = [s["session_id"] for s in workgroup["tasks"][0]["sessions"]]
    assert sessions == [main, review]
    # the read is audited for the caller; the user's agent reads like its user (ADR-056)
    assert [(row[0],) for row in audit_rows(desk, "read.me.pr_involvement")] == [("user",)]
    assert ask(agent_client(ops.hub, UUID(scene.reader.id)), at(scene.wg)) == (200, found)


def test_an_agent_owner_names_its_person(checkpoints: Checkpoints, ops: Ops) -> None:
    scene, desk = ops.scene, ops.desk
    task, _main, _review = created(checkpoints, ops, title=False)
    agent = stored_agent(ops.hub, UUID(scene.writer.id))
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", agent.agent_id, task)
    status, found = ask(scene.reader.browser, at(scene.wg))
    assert status == 200
    item = found["tasks"][0]
    assert (item["owner_id"], item["owner_kind"], item["person_id"]) == (str(agent.agent_id), "agent", scene.writer.id)
    assert item["title"] is None


def test_each_task_names_its_assignee_and_the_events_that_opened_it(checkpoints: Checkpoints, ops: Ops) -> None:
    """PR-LIST-OPEN: the responsible person of a pull request is the task's assignee, else the person who opened the
    task - the client reads it from the oldest `task.meta` events (`opened`, at most `OPENED_MAX`, oldest first,
    exactly as stored) and `assignee_id`."""
    scene, desk = ops.scene, ops.desk
    task, _main, _review = created(checkpoints, ops, title=False)
    titled(ops, task, who.OPENED_MAX + 1)
    status, found = ask(scene.reader.browser, at(scene.wg))
    assert status == 200
    item = found["tasks"][0]
    assert item["assignee_id"] is None
    stored = desk.rows(
        "SELECT scope_seq FROM hub.event WHERE task_id = %s AND kind = 'task.meta' ORDER BY scope_seq", UUID(task)
    )
    assert [event["scope_seq"] for event in item["opened"]] == [row[0] for row in stored[: who.OPENED_MAX]]
    assert {event["event"]["header"]["author"] for event in item["opened"]} == {scene.writer.id}
    assert item["title"]["scope_seq"] == stored[-1][0]
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", scene.reader.id, task)
    assert ask(scene.reader.browser, at(scene.wg))[1]["tasks"][0]["assignee_id"] == scene.reader.id
    # a task without a title event names no opener events
    other, pusher = ops.session()
    assert involve(ops, pusher, done(ops, pusher, "github.push"), "pushed") == (200, {"replayed": False})
    tasks = {entry["task_id"]: entry for entry in ask(scene.reader.browser, at(scene.wg))[1]["tasks"]}
    assert tasks[other]["opened"] == []


def test_the_list_names_the_newest_title_of_each_listed_task(checkpoints: Checkpoints, ops: Ops) -> None:
    """PR-LIST-OPEN: `GET /v1/workgroups/{wg}/pr-links` carries `titles` - per task of the page its newest `task.meta`
    exactly as stored (null without one) - so a client names the listed tasks without reading every title event of the
    workgroup."""
    scene, desk = ops.scene, ops.desk
    task, _main, _review = created(checkpoints, ops)  # two title events
    titled(ops, task, 1)
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    status, page = error(scene.reader.browser.get(path, params={"state": "open"}))
    assert status == 200
    newest = desk.rows("SELECT max(scope_seq) FROM hub.event WHERE task_id = %s AND kind = 'task.meta'", UUID(task))
    assert list(page["titles"]) == [task]
    assert page["titles"][task]["scope_seq"] == newest[0][0]
    assert page["titles"][task]["event"]["header"]["task"] == task
    # an empty page names no title
    empty = error(scene.reader.browser.get(path, params={"state": "open", "task": new_id()}))[1]
    assert (empty["items"], empty["titles"]) == ([], {})


def test_a_workgroup_the_caller_does_not_read_is_never_looked_at(checkpoints: Checkpoints, ops: Ops) -> None:
    scene, desk = ops.scene, ops.desk
    hidden = hidden_workgroup(ops)
    secret = scene.new_task(hidden)
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, now(), now())",
        new_id(),
        hidden,
        TAG,
        secret,
        new_id(),
        BODY,
    )
    task, _main, _review = created(checkpoints, ops)
    # the reader names both workgroups: only its own is answered, the hidden one is named in unread without content
    status, found = ask(scene.reader.browser, at(scene.wg), at(hidden))
    assert status == 200
    assert [place["wg_id"] for place in found["places"]] == [scene.wg]
    assert [item["task_id"] for item in found["tasks"]] == [task]
    assert secret not in str(found)
    assert found["unread"] == [hidden]
    # an unknown workgroup reads the same as one the caller does not read, and so does a stranger's every workgroup
    unknown = new_id()
    assert ask(scene.reader.browser, at(unknown)) == (200, {"places": [], "tasks": [], "unread": [unknown]})
    stranger = ask(scene.stranger.browser, at(scene.wg), at(hidden))
    assert stranger == (200, {"places": [], "tasks": [], "unread": sorted([scene.wg, hidden])})
    # the writer reads both and sees the hidden task
    status, found = ask(scene.writer.browser, at(scene.wg), at(hidden))
    assert status == 200
    assert [place["wg_id"] for place in found["places"]] == [scene.wg, hidden]
    assert [item["task_id"] for item in found["tasks"]] == [task, secret]
    assert found["unread"] == []


def test_a_pull_request_no_platform_task_touched_answers_no_place(ops: Ops) -> None:
    scene = ops.scene
    ops.session()
    assert ask(scene.reader.browser, at(scene.wg, NOTHING)) == (200, {"places": [], "tasks": [], "unread": []})


def test_the_same_place_twice_is_answered_once(checkpoints: Checkpoints, ops: Ops) -> None:
    scene = ops.scene
    created(checkpoints, ops)
    status, found = ask(scene.reader.browser, at(scene.wg), at(scene.wg))
    assert (status, len(found["places"]), len(found["tasks"])) == (200, 1, 1)


@pytest.mark.parametrize(
    "places",
    [
        [],
        ["x"],
        [f"{new_id()}.0.{TAG}"],
        [f"{new_id()}.2147483648.{TAG}"],
        [f"{new_id()}.1.short"],
        [f"{new_id()}.{TAG}"],
        [f"not-an-id.1.{TAG}"],
    ],
)
def test_malformed_places_are_refused(ops: Ops, places: list[str]) -> None:
    found = ops.scene.reader.browser.get(ROUTE, params=[("at", place) for place in places], extensions=NOT_CONTRACT)
    assert error(found) == (400, {"error": "request_invalid", "detail": {"pointers": ["/at"]}})


def test_too_many_places_are_refused(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(who, "PLACES_MAX", 2)
    wg = ops.scene.wg
    assert ask(ops.scene.reader.browser, at(wg), at(wg, NOTHING))[0] == 200
    found = ops.scene.reader.browser.get(
        ROUTE, params=[("at", at(wg, tag)) for tag in (TAG, NOTHING, TAG)], extensions=NOT_CONTRACT
    )
    assert error(found) == (400, {"error": "request_invalid", "detail": {"pointers": ["/at"]}})


@pytest.mark.timing
def test_the_lookup_answers_within_its_bound(checkpoints: Checkpoints, ops: Ops) -> None:
    """ADR-930: the whole route - signature, rights, the read audit and the lookup - within 100 ms for a caller who
    names every epoch of many workgroups, while the hub holds many other tasks and pull requests (no scan over them)."""
    scene, desk = ops.scene, ops.desk
    created(checkpoints, ops)
    for number in range(300):  # other pull requests of other tasks: the lookup must not walk them
        task = scene.new_task()
        tag = context.pr_link_tag(context.pr_link_key(WK), REPO, 10_000 + number)
        desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, now(), now())",
            new_id(),
            scene.wg,
            tag,
            task,
            new_id(),
            BODY,
        )
    places = [at(scene.wg)] + [at(scene.wg, epoch=epoch) for epoch in range(2, 40)]
    # 30 workgroups of the org the reader does not read (their right check runs) and 30 unknown ones
    places += [at(hidden_workgroup(ops)) for _ in range(30)] + [at(new_id()) for _ in range(30)]
    assert ask(scene.reader.browser, *places)[0] == 200  # warm: the first read of a key writes its audit row
    timings = []
    for _ in range(5):
        start = time.perf_counter()
        status, found = ask(scene.reader.browser, *places)
        timings.append(time.perf_counter() - start)
        assert (status, len(found["places"]), len(found["unread"])) == (200, 1, 60)
    assert sorted(timings)[len(timings) // 2] < BOUND_S, timings  # the median: one slow scheduling is no finding


WARMUP, RUNS = 5, 40


@pytest.mark.timing
def test_the_responsible_lookup_answers_within_100_ms_at_the_95th_percentile(
    checkpoints: Checkpoints, ops: Ops
) -> None:
    """PR-LIST-OPEN (owner order of 2026-12-12): the responsible task and person of a pull request within 100 ms at the
    hub, p95 over `RUNS` reads after `WARMUP`, with the volume of the largest organization: 6000 links and 6000
    involvement rows of other pull requests over 1000 other tasks, the pull request itself made by one task and touched
    by five more (with their title events), every epoch of the caller's workgroups named."""
    scene, desk = ops.scene, ops.desk
    task, _main, _review = created(checkpoints, ops)
    for _ in range(5):
        other, session = ops.session()
        titled(ops, other, 2)
        assert involve(ops, session, done(ops, session, "github.push"), "pushed") == (200, {"replayed": False})
    others = [scene.new_task() for _ in range(1000)]
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT %s, 1, substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A', (%s::uuid[])[1 + i %% 1000], %s,"
        " now() - make_interval(secs => i) FROM generate_series(1, 6000) i",
        scene.wg,
        others,
        new_id(),
    )
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT gen_random_uuid(), %s, 1, substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A',"
        " (%s::uuid[])[1 + i %% 1000], %s, 'pushed', %s, now(), now() FROM generate_series(1, 6000) i",
        scene.wg,
        others,
        new_id(),
        BODY,
    )
    desk.execute("ANALYZE hub.pr_link")
    desk.execute("ANALYZE hub.pr_involvement")
    places = [at(scene.wg)] + [at(scene.wg, epoch=epoch) for epoch in range(2, 20)]
    places += [at(hidden_workgroup(ops)) for _ in range(10)]
    for _ in range(WARMUP):
        assert ask(scene.reader.browser, *places)[0] == 200
    timings = []
    for _ in range(RUNS):
        start = time.perf_counter()
        response = scene.reader.browser.get(ROUTE, params=[("at", place) for place in places], extensions=NOT_CONTRACT)
        timings.append(time.perf_counter() - start)
        assert response.status_code == 200
    found = response.json()
    assert found["tasks"][0]["task_id"] == task
    assert len(found["tasks"]) == 6
    assert all(item["opened"] for item in found["tasks"])
    p95 = sorted(timings)[-(-len(timings) * 95 // 100) - 1]
    assert p95 <= BOUND_S, f"p95 {p95 * 1000:.1f} ms of {[round(t * 1000, 1) for t in timings]}"
