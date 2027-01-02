"""U-HUB-contexts (ADR-650): from a pull request to every task and session involved in it - the device's rows of
succeeded operations (also of subagents), the person who asked a task, the read with the tasks' session trees, an
unlinked pull request, the refusals, the rights (also of the user's agent, ADR-056), the bounds and the audit rows."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents.pinning import family_of
from agent_hub.audit import turns
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.contexts import involvement, routes
from agent_hub.crypto import context
from agent_hub.crypto.encoding import format_time
from agent_hub.operations import limits
from agent_hub.pulls.covered import created as created_pulls
from agent_hub.subscription_kinds import BY_KIND
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import DEFAULT_AUTO_MERGE, NOT_CONTRACT, WK, Checkpoints, error, link_pass
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.lock_waits import LIMIT, STEP, WAITING
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.kind_cases import each_kind

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

REPO = "Example-Org/Example-Repo"
TAG = context.pr_link_tag(context.pr_link_key(WK), REPO, 544)
OTHER = context.pr_link_tag(context.pr_link_key(WK), REPO, 614)
BODY_KEY = context.pr_link_body_key(WK)
EMPTY: dict[str, Any] = {"link": None, "involved": [], "truncated": False, "tasks": [], "tasks_truncated": False}
"""The answer for a pull request nothing names (a `404` means a hub without the route)."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def sealed(task: str, origin: str, *, tag: str = TAG, wg: str) -> str:
    return context.seal_pr_link(
        BODY_KEY,
        wg_id=wg,
        epoch=1,
        tag=tag,
        task_id=task,
        origin=origin,
        repo=REPO,
        number=544 if tag == TAG else 614,
    )


def subagent(ops: Ops, task: str, parent: str, model: str = "claude-opus-5-5") -> str:
    """A subagent session under `parent` on the scene's device, as the tasks area stores it."""
    session = new_id()
    scene = ops.scene
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " model_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s, %s)",
        session,
        task,
        scene.org,
        scene.wg,
        scene.writer.id,
        ops.device.id,
        parent,
        model,
        ops.hub.clock(),
    )
    scene.sessions[session] = (task, scene.wg)
    return session


def done(ops: Ops, session: str, op_type: str) -> str:
    """A succeeded operation of the session, registered and finished through the device API."""
    operation, _answer = ops.decide(session, op_type)
    ops.finish(operation)
    return operation


def involve(ops: Ops, session: str, operation: str, role: str, *, tag: str = TAG, **changes: Any) -> tuple[int, Any]:
    task, wg = ops.scene.sessions[session]
    body = {
        "session_id": session,
        "operation_id": operation,
        "epoch": 1,
        "tag": tag,
        "role": role,
        "sealed": sealed(task, f"device:{session}", tag=tag, wg=wg),
        **changes,
    }
    return error(ops.fleet.client(ops.device).post("/v1/device/pr-involvement", json=body))


def path(ops: Ops, tag: str = TAG, epoch: int = 1) -> str:
    return f"/v1/workgroups/{ops.scene.wg}/pr-involvement/{epoch}/{tag}"


def test_a_pull_request_leads_to_every_task_and_session(checkpoints: Checkpoints, ops: Ops) -> None:
    hub, scene, desk = ops.hub, ops.scene, ops.desk
    assert error(scene.reader.browser.get(path(ops))) == (200, EMPTY)
    # task A opens the pull request; its review subagents review it
    first, main = ops.session()
    created = done(ops, main, "github.create_pull_request")
    link_body = sealed(first, f"device:{main}", wg=scene.wg)
    linked = checkpoints.client().post(
        "/v1/device/pr-links", json={"session_id": main, "epoch": 1, "tag": TAG, "sealed": link_body}
    )
    assert error(linked) == (200, {"replayed": False})
    assert involve(ops, main, created, "created") == (200, {"replayed": False})
    hub.clock.advance(5)
    review_1 = subagent(ops, first, main)
    verdict = done(ops, review_1, "review.verdict")
    assert involve(ops, review_1, verdict, "reviewed") == (200, {"replayed": False})
    hub.clock.advance(5)
    review_2 = subagent(ops, first, main, "claude-fable-5-2")
    a38 = done(ops, review_2, "github.comment")
    assert involve(ops, review_2, a38, "reviewed") == (200, {"replayed": False})
    # task B continues it: reads it, resolves its conflicts, pushes and comments
    hub.clock.advance(5)
    second, other = ops.session()
    steps = [
        ("github.get_pull_request", "read"),
        ("github.merge_base", "resolved_conflicts"),
        ("github.push", "pushed"),
        ("github.comment", "commented"),
    ]
    later: list[tuple[str, str]] = []
    for op_type, role in steps:
        hub.clock.advance(1)
        operation = done(ops, other, op_type)
        assert involve(ops, other, operation, role) == (200, {"replayed": False})
        later.append((operation, role))
    # the same registration again changes nothing
    assert involve(ops, other, later[-1][0], "commented") == (200, {"replayed": True})
    status, found = error(scene.reader.browser.get(path(ops)))
    assert (status, "auto_merge" in found["link"]) == (200, False)  # no pass stored it yet, and the read works none out
    link_pass(checkpoints)
    status, found = error(scene.reader.browser.get(path(ops)))
    assert status == 200
    assert found["link"] == {
        "task_id": first,
        "session_id": main,
        "linked_by": None,
        "sealed": link_body,
        "created_at": found["link"]["created_at"],
        "watch": None,  # no report of the conflict watch yet (ADR-608)
        "untold": None,  # within the bound of ADR-608 (amendment of 2026-12-12)
        "auto_merge": DEFAULT_AUTO_MERGE,  # nobody set it: a candidate by default, held by the merge account
        "obligation": None,  # not merged: no merge left anything open (ADR-1153 decision 8)
        "outcome": None,
        "outcome_at": None,
    }
    roles = [(row["task_id"], row["session_id"], row["role"]) for row in found["involved"]]
    assert roles == [
        (first, main, "created"),
        (first, review_1, "reviewed"),
        (first, review_2, "reviewed"),
        *[(second, other, role) for _operation, role in later],
    ]
    assert [row["id"] for row in found["involved"]] == [created, verdict, a38, *[op for op, _role in later]]
    assert all(row["user_id"] is None for row in found["involved"])
    times = [row["at"] for row in found["involved"]]
    assert times == sorted(times)
    assert (found["truncated"], found["tasks_truncated"]) == (False, False)
    tasks = {task["task_id"]: task for task in found["tasks"]}
    assert [task["task_id"] for task in found["tasks"]] == [first, second]
    trees = [(s["session_id"], s["parent_session_id"], s["depth"]) for s in tasks[first]["sessions"]]
    assert trees == [(main, None, 0), (review_1, main, 1), (review_2, main, 1)]
    assert tasks[first]["sessions"][2]["model_id"] == "claude-fable-5-2"
    assert [s["session_id"] for s in tasks[second]["sessions"]] == [other]
    assert tasks[second]["sessions_truncated"] is False
    # the audit names the device, the role and the epoch; the hub never sees the pull request
    rows = audit_rows(desk, "pr.involved")
    assert [(row[0], row[2], row[3]["role"]) for row in rows] == [
        ("device", TAG, role) for role in ("created", "reviewed", "reviewed", *[role for _op, role in later])
    ]
    # members read it, also through their agent; a stranger does not
    for client in (scene.writer.browser, agent_client(hub, UUID(scene.reader.id))):
        assert error(client.get(path(ops))) == (200, found)
    for client in (scene.stranger.browser, agent_client(hub, UUID(scene.stranger.id))):
        assert client.get(path(ops)).status_code in (403, 404)


@pytest.mark.parametrize(
    ("op_type", "role", "wakes"),
    [
        ("github.create_pull_request", "created", 1),
        ("github.create_pull_request", "adopted", 1),
        ("github.push", "pushed", 0),
        ("github.merge_base", "resolved_conflicts", 0),
        ("github.comment", "commented", 0),
        ("github.get_pull_request", "read", 0),
    ],
)
def test_a_registered_creation_wakes_the_job_that_keeps_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, op_type: str, role: str, wakes: int
) -> None:
    """`created` and `adopted` and no other role, and no repetition of a row (ADR-4675)."""
    assert {"created", "adopted"} == created_pulls.ROLES
    _task, session = ops.session()
    operation = done(ops, session, op_type)
    woken: list[str] = []
    monkeypatch.setattr(created_pulls, "wake_job", woken.append)
    for replayed in (False, True):
        assert involve(ops, session, operation, role) == (200, {"replayed": replayed})
    assert woken == [created_pulls.JOB] * wakes


def test_an_unlinked_pull_request_shows_who_worked_on_it(ops: Ops) -> None:
    task, session = ops.session()
    operation = done(ops, session, "github.comment")
    assert involve(ops, session, operation, "commented", tag=OTHER) == (200, {"replayed": False})
    status, found = error(ops.scene.reader.browser.get(path(ops, OTHER)))
    assert (status, found["link"], [row["role"] for row in found["involved"]]) == (200, None, ["commented"])
    assert [t["task_id"] for t in found["tasks"]] == [task]
    # a pull request no platform session touched names nothing
    nothing = context.pr_link_tag(context.pr_link_key(WK), REPO, 999)
    assert error(ops.scene.reader.browser.get(path(ops, nothing))) == (200, EMPTY)


def test_a_pull_request_a_task_works_on_without_any_link_is_linked_to_it(ops: Ops) -> None:
    """ADR-608, amendment of 2026-12-12 (cause d): a task that continued a pull request nothing linked was watched only
    on its device, and the hub never knew of it. Now a new row of `github.merge_base` or `github.create_pull_request`
    for a tag no link names links it to the row's task with the row's body, as the device's link would - so the hub's
    watch assigns it to the device of the task's newest main session; a read or a comment links nothing, and a tag
    linked already (to whichever task) stays as it is."""
    desk = ops.desk
    task, session = ops.session()
    for op_type, role in (("github.get_pull_request", "read"), ("github.comment", "commented")):
        operation = done(ops, session, op_type)
        assert involve(ops, session, operation, role, tag=OTHER) == (200, {"replayed": False})
    assert desk.rows("SELECT count(*) FROM hub.pr_link") == [(0,)]
    merged = done(ops, session, "github.merge_base")
    assert involve(ops, session, merged, "resolved_conflicts", tag=OTHER) == (200, {"replayed": False})
    [(body,)] = desk.rows("SELECT sealed FROM hub.pr_involvement WHERE id = %s", merged)
    assert desk.rows("SELECT task_id::text, session_id::text, linked_by, sealed FROM hub.pr_link") == [
        (task, session, None, body)
    ]
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, "session.pr_linked")] == [
        ("device", OTHER, {"epoch": 1})
    ]
    status, assigned = error(ops.fleet.client(ops.device).get("/v1/device/pr-watch"))
    assert status == 200
    assert [(item["tag"], item["task_id"], item["sealed"]) for item in assigned["items"]] == [(OTHER, task, body)]
    # the same row again, and another task's work on the linked pull request, change no link
    assert involve(ops, session, merged, "resolved_conflicts", tag=OTHER) == (200, {"replayed": True})
    second, other = ops.session()
    again = done(ops, other, "github.merge_base")
    assert involve(ops, other, again, "resolved_conflicts", tag=OTHER) == (200, {"replayed": False})
    assert desk.rows("SELECT task_id::text FROM hub.pr_link") == [(task,)]
    assert len(audit_rows(desk, "session.pr_linked")) == 1
    del second


def test_an_adopted_pull_request_is_its_task_s_with_the_registration_itself(ops: Ops) -> None:
    """A task took over a pull request nobody else registered. With that one request, and without the device's own
    registration of the link (30 minutes later), the task counts it and the conflict watch assigns it."""
    task, session = ops.session()
    shown = f"/v1/tasks/{task}"

    def counts() -> tuple[int, int]:
        status, found = error(ops.scene.reader.browser.get(shown))
        assert status == 200
        row = found.get("task", found)
        return row["pr_links"], row["pr_open"]

    assert counts() == (0, 0)
    adoption = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, adoption, "adopted") == (200, {"replayed": False})
    assert counts() == (1, 1)
    status, assigned = error(ops.fleet.client(ops.device).get("/v1/device/pr-watch"))
    assert (status, [(item["tag"], item["task_id"]) for item in assigned["items"]]) == (200, [(TAG, task)])


@pytest.mark.parametrize(("epoch", "tag"), [("0", TAG), ("2147483648", TAG), ("x", TAG), ("1", "short")])
def test_a_malformed_path_names_nothing(ops: Ops, epoch: str, tag: str) -> None:
    found = ops.scene.reader.browser.get(
        f"/v1/workgroups/{ops.scene.wg}/pr-involvement/{epoch}/{tag}", extensions=NOT_CONTRACT
    )
    assert error(found) == (404, {"error": "not_found"})


def test_refused_device_rows(checkpoints: Checkpoints, ops: Ops) -> None:
    scene, desk = ops.scene, ops.desk
    _task, session = ops.session()
    comment = done(ops, session, "github.comment")
    pointer = {"error": "request_invalid", "detail": {"pointers": []}}

    def at(where: str) -> tuple[int, Any]:
        return 400, {**pointer, "detail": {"pointers": [where]}}

    # an operation the hub does not know (yet): the runner retries
    assert involve(ops, session, new_id(), "commented") == (404, {"error": "not_found"})
    # an unknown session, one of another device or outside the device's workgroups
    body = {"session_id": new_id(), "operation_id": comment, "epoch": 1, "tag": TAG, "role": "commented"}
    body["sealed"] = sealed(_task, f"device:{session}", wg=scene.wg)
    assert error(checkpoints.client().post("/v1/device/pr-involvement", json=body)) == (404, {"error": "not_found"})
    other = checkpoints.client(scene.other_device).post(
        "/v1/device/pr-involvement", json={**body, "session_id": session}
    )
    assert error(other) == (403, {"error": "forbidden"})
    assert involve(ops, session, comment, "commented", epoch=2) == at("/epoch")
    # the operation of another session, one that did not succeed, a role its type does not allow
    _other_task, second = ops.session()
    assert involve(ops, second, comment, "commented") == at("/operation_id")
    # an operation whose end has not reached the hub yet is retried; one that failed is refused
    pending, _ = ops.decide(session, "github.push")
    assert involve(ops, session, pending, "pushed") == (404, {"error": "not_found"})
    ops.finish(pending, "failed")
    assert involve(ops, session, pending, "pushed") == at("/operation_id")
    assert involve(ops, session, comment, "pushed") == at("/role")
    checkout = done(ops, session, "github.checkout")
    assert involve(ops, session, checkout, "read") == at("/role")
    # only a github.create_pull_request may say it took an open pull request over (CI-02)
    assert involve(ops, session, comment, "adopted") == at("/role")
    adoption = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, adoption, "adopted", tag=OTHER) == (200, {"replayed": False})
    # a person's role is never a device's
    refused = ops.fleet.client(ops.device).post(
        "/v1/device/pr-involvement",
        json={**body, "session_id": session, "role": "asked"},
        extensions=NOT_CONTRACT,
    )
    assert error(refused)[0] == 400
    # once stored, the operation names this pull request in this role only
    assert involve(ops, session, comment, "commented") == (200, {"replayed": False})
    assert involve(ops, session, comment, "reviewed") == (409, {"error": "id_conflict"})
    assert involve(ops, session, comment, "commented", tag=OTHER) == (409, {"error": "id_conflict"})
    assert desk.rows("SELECT count(*) FROM hub.pr_involvement") == [(2,)]


def ask(ops: Ops, task: str, client: Any = None, **changes: Any) -> tuple[int, Any]:
    scene = ops.scene
    body = {
        "id": changes.pop("id", None) or new_id(),
        "epoch": 1,
        "tag": TAG,
        "sealed": sealed(task, f"user:{scene.writer.id}", wg=scene.wg),
        "task_id": task,
        "role": "asked",
        **changes,
    }
    return error((client or scene.writer.browser).post(f"/v1/workgroups/{scene.wg}/pr-involvement", json=body))


def test_a_person_asks_a_task_to_work_on_a_pull_request(ops: Ops) -> None:
    hub, scene, desk = ops.hub, ops.scene, ops.desk
    task, _session = ops.session()
    row_id = new_id()
    at = format_time(hub.clock())
    body = sealed(task, f"user:{scene.writer.id}", wg=scene.wg)
    row = {
        "id": row_id,
        "task_id": task,
        "session_id": None,
        "user_id": scene.writer.id,
        "role": "asked",
        "sealed": body,
        "at": at,
    }
    assert ask(ops, task, id=row_id, sealed=body) == (201, {"created": True, "involvement": row})
    hub.clock.advance(5)
    # a retry seals the body anew; the stored row stays
    assert ask(ops, task, id=row_id) == (200, {"created": False, "involvement": row})
    assert ask(ops, task, id=row_id, tag=OTHER) == (409, {"error": "id_conflict"})
    other_task, _ = ops.session()
    assert ask(ops, other_task, id=row_id) == (409, {"error": "id_conflict"})
    # the user's agent asks like its user (ADR-056)
    assert ask(ops, task, agent_client(hub, UUID(scene.writer.id)), id=new_id())[0] == 201
    status, found = error(scene.reader.browser.get(path(ops)))
    assert (status, found["link"], [r["role"] for r in found["involved"]]) == (200, None, ["asked", "asked"])
    assert [(r[0], r[2], r[3]) for r in audit_rows(desk, "pr.involved")] == [
        ("user", TAG, {"epoch": 1, "role": "asked"}),
        ("user", TAG, {"epoch": 1, "role": "asked"}),
    ]


def test_refused_person_rows(ops: Ops) -> None:
    scene, desk = ops.scene, ops.desk
    task, _session = ops.session()
    assert ask(ops, task, scene.reader.browser) == (403, {"error": "forbidden"})
    assert ask(ops, task, scene.stranger.browser) == (403, {"error": "forbidden"})
    invalid_task = (400, {"error": "request_invalid", "detail": {"pointers": ["/task_id"]}})
    assert ask(ops, new_id()) == invalid_task
    outside, _ = scene.start_session(wg=scene.draft.default_wg)
    assert ask(ops, outside) == invalid_task
    assert ask(ops, task, epoch=2) == (400, {"error": "epoch_stale"})
    refused = scene.writer.browser.post(
        f"/v1/workgroups/{scene.wg}/pr-involvement",
        json={"id": new_id(), "epoch": 1, "tag": TAG, "sealed": "AAAA", "task_id": task, "role": "asked"},
        extensions=NOT_CONTRACT,
    )
    assert error(refused) == (400, {"error": "request_invalid", "detail": {"pointers": ["/sealed"]}})
    # another person's ID is never taken over
    row_id = new_id()
    assert ask(ops, task, id=row_id)[0] == 201
    desk.execute("UPDATE hub.pr_involvement SET user_id = %s WHERE id = %s", scene.reader.id, row_id)
    assert ask(ops, task, id=row_id) == (409, {"error": "id_conflict"})
    # the ID of an operation is its device's: a person never takes it first
    operation, _answer = ops.decide(_session, "github.comment")
    assert ask(ops, task, id=operation) == (400, {"error": "request_invalid", "detail": {"pointers": ["/id"]}})


def test_the_read_is_bounded(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = ops.session()
    second, other = ops.session()
    subagent(ops, task, session)
    for owner in (session, other):
        ops.hub.clock.advance(1)
        operation = done(ops, owner, "github.comment")
        assert involve(ops, owner, operation, "commented") == (200, {"replayed": False})
    monkeypatch.setattr(involvement, "INVOLVED_MAX", 1)
    monkeypatch.setattr(involvement, "TASKS_MAX", 1)
    monkeypatch.setattr(involvement, "SESSIONS_MAX", 1)
    status, found = error(ops.scene.reader.browser.get(path(ops)))
    assert status == 200
    assert [row["task_id"] for row in found["involved"]] == [task]
    assert (found["truncated"], found["tasks_truncated"]) == (True, False)
    assert [(t["task_id"], len(t["sessions"]), t["sessions_truncated"]) for t in found["tasks"]] == [(task, 1, True)]
    monkeypatch.setattr(involvement, "INVOLVED_MAX", 10)
    status, found = error(ops.scene.reader.browser.get(path(ops)))
    assert ([t["task_id"] for t in found["tasks"]], found["tasks_truncated"]) == ([task], True)
    del second


def test_rows_go_with_their_task_and_keep_one_origin(ops: Ops) -> None:
    import psycopg  # noqa: PLC0415

    task, session = ops.session()
    operation = done(ops, session, "github.push")
    assert involve(ops, session, operation, "pushed") == (200, {"replayed": False})
    insert = (
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, user_id, role, sealed, at,"
        " created_at) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, now(), now())"
    )
    scene, body = ops.scene, "S" * 378 + "Q"
    for session_id, user_id, role in (
        (None, None, "pushed"),
        (session, scene.writer.id, "pushed"),
        (session, None, "asked"),
        (None, scene.writer.id, "pushed"),
        (session, None, "linked"),
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            ops.desk.execute(insert, new_id(), scene.wg, TAG, task, session_id, user_id, role, body)
    ops.desk.execute("DELETE FROM hub.task WHERE id = %s", task)
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement") == [(0,)]


@each_kind()
def test_the_sessions_of_a_pull_request_name_their_model(ops: Ops, subscription_kind: str) -> None:
    """The model of a session stands with the name of the hub's catalog, of every provider alike."""
    catalog = ops.hub.config.model_catalog
    family = BY_KIND[subscription_kind].family
    model = next(model for model in catalog.models() if family_of(catalog, model) == family)
    task, main = ops.session()
    named, nameless = subagent(ops, task, main, model), subagent(ops, task, main, "model-without-a-name")
    assert involve(ops, named, done(ops, named, "review.verdict"), "reviewed") == (200, {"replayed": False})
    for query in ("", "?limit=10"):
        status, found = error(ops.scene.reader.browser.get(path(ops) + query))
        assert status == 200
        labels = {row["session_id"]: row["model_label"] for row in found["tasks"][0]["sessions"]}
        assert (labels[named], labels[nameless]) == (catalog.models()[model]["label"], None)
        assert labels[named] != model


def test_reports_behind_the_audit_lock_leave_connections_to_the_reads(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer holds the audit lock and more reports arrive than the pool has connections: only their turns
    (`agent_hub.audit.turns.WRITERS`) wait in the database, a read of the device is answered meanwhile, and every
    report is stored once the lock is free."""
    _task, main = ops.session()
    operations = [done(ops, main, "github.get_pull_request") for _ in range(ops.hub.pool.max_size + 2)]
    asked: list[None] = []
    run = turns.WRITERS.run

    async def counted(work: Callable[[], Any]) -> Any:
        asked.append(None)
        return await run(work)

    monkeypatch.setattr(turns.WRITERS, "run", counted)
    with ThreadPoolExecutor(len(operations)) as callers:
        with ops.hub.pool.connection() as other, other.transaction():
            other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            answers = [callers.submit(involve, ops, main, operation, "read") for operation in operations]
            until = time.monotonic() + LIMIT
            while len(asked) < len(operations) or _waits(other) < turns.WRITERS.most:
                assert time.monotonic() < until, f"{len(asked)} reports asked for a turn, {_waits(other)} wait"
                time.sleep(STEP)
            assert ops.fleet.client(ops.device).get("/v1/device/state").status_code == 200
            assert _waits(other) == turns.WRITERS.most
        assert [answer.result() for answer in answers] == [(200, {"replayed": False})] * len(operations)


@pytest.mark.usefixtures("switches")  # the mark of the module sets them for every test
def test_a_report_cancelled_in_the_queue_still_announces_its_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that is cancelled while it waits for its turn leaves its work in the queue: it commits later, and what
    follows the commit (frames, wakes) goes out with it."""
    free, begun = threading.Event(), threading.Event()
    order: list[str] = []
    monkeypatch.setattr(routes, "device_id", lambda principal: principal)
    monkeypatch.setattr(routes, "device_view", lambda *_found: None)
    context: Any = SimpleNamespace(
        config=SimpleNamespace(platform_root_key=b""),
        pool=SimpleNamespace(connection=lambda: nullcontext(SimpleNamespace(transaction=nullcontext))),
    )

    def holds() -> None:
        begun.set()
        free.wait(LIMIT)

    def work(_connection: Any, _view: Any, _device: Any) -> str:
        order.append("work")
        return "answer"

    async def scene() -> None:
        ahead = [asyncio.create_task(turns.WRITERS.run(holds)) for _ in range(turns.WRITERS.most)]
        await asyncio.to_thread(begun.wait, LIMIT)
        queued = asyncio.create_task(routes._device_work(context, None, work, audits=True, then=order.append))
        await asyncio.sleep(STEP)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        assert order == []
        free.set()
        await asyncio.gather(*ahead)
        until = time.monotonic() + LIMIT
        while len(order) < 2:
            assert time.monotonic() < until, order
            await asyncio.sleep(STEP)

    asyncio.run(scene())
    assert order == ["work", "answer"]


def _waits(connection: Any) -> int:
    """How many connections of the test's database wait for a lock, read on `connection`."""
    return int(connection.execute(WAITING).fetchone()[0])
