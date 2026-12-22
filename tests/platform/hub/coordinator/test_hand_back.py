"""U-HUB-coordinator: the job `hand_back` of the working mode `coordinator` (ADR-1417 addendum "The chosen default",
`agent_hub.coordinator.machine.hand_back`, `agent_hub.coordinator.store.uncoordinated`) through the hub's real paths:
the session's operation `github.create_pull_request` finished through the device API and the device's involvement row
(`POST /v1/device/pr-involvement`), which names the pull request in the clear only for a coordinated repository of the
core organization - so the hub writes no link for any other one, and no row here is written by hand but the
repository and the reader's pull request of the coordinated one."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.coordinator import machine, store
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_pr_involvement import OTHER, REPO, TAG, done, involve
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    _driver,
    _jobs,
    _now,
    _on,
    _post,
    _session,
    _state,
    _sweep,
    _turn,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org"]  # the fixture, used by name

NUMBER = 544
"""The number of `TAG`'s pull request (`test_pr_involvement`)."""


def _task_modes(ops: Ops, task: str) -> list[dict[str, Any]]:
    response = ops.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    return list(response.json()["task"]["modes"])


def _hand_back_rows(ops: Ops) -> list[dict[str, Any]]:
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    return [row for row in hub if row.get("step") == "handed_back"]


def _links(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows("SELECT number, role FROM hub.core_pull_task ORDER BY number")
    return found


def _others(ops: Ops, task: str) -> dict[str, Any]:
    return dict(_driver(ops, task).get(store.OTHERS) or {})


def test_a_pull_request_the_task_opened_where_the_hub_does_not_coordinate_is_handed_back_once(ops: Ops) -> None:
    """Review 1 of #2041 at 17cf44a: the hub writes no link of a task to a pull request in a repository it does not
    coordinate, so the case is the task's involvement row without a link (today the start reason `not_tied`). The pull
    request gets exactly one job `hand_back` with the reason `not_coordinated`, keyed by its opaque link; the device
    lists and reports it delivered, the task page counts it, and a repeat gives no second job. The mode is a person's
    choice in the web here: the hub cannot tell it from the chosen default, so both are handed back alike."""
    now = _now(ops)
    task, session = _on(ops)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created") == (200, {"replayed": False})  # no pull: no coordinated repository
    assert _links(ops) == []  # the hub writes no link for it
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1  # the device of the task's newest main session is told
    own = machine.State.of({key: value for key, value in _driver(ops, task).items() if key != store.OTHERS})
    assert (own.step, own.start_reason) == ("start", "not_tied")
    key = f"{store.HANDED_KEY}1:{TAG}"
    assert list(_others(ops, task)) == [key]
    handed = machine.State.of(_others(ops, task)[key])
    assert handed.order is not None
    assert (handed.step, handed.order.kind, handed.order.reason) == ("handed_back", "hand_back", "not_coordinated")
    assert (handed.repo, handed.number, handed.order.head) == (None, None, "")
    [job] = _jobs(ops)
    assert job["id"] == str(handed.order.id)
    lines = job["text"].splitlines()
    assert lines[0] == (
        "Platform job hand_back of the working mode coordinator for a pull request this task opened or took over"
        f" (job {job['id']}):"
    )
    assert "(reason not_coordinated)" in job["text"]
    assert "Review 1, the light checks, Review 2 and Ready" in job["text"]
    assert "the hub decides the next step" not in job["text"]
    [mode] = _task_modes(ops, task)
    assert mode["handed_back"] == 1
    assert _post(ops, job["id"], session).json() == {"state": "delivered"}
    device = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "device"]
    assert device[-1] == {"mode": "coordinator", "step": "handed_back"}  # no number: the hub knows none
    _turn(ops, session)
    # a repeat, also long after the job, and a further involvement of the same pull request: no second job
    pushed = done(ops, session, "github.comment")
    assert involve(ops, session, pushed, "commented")[0] == 200
    assert _sweep(ops, now + timedelta(minutes=1)) == 0
    assert _sweep(ops, now + timedelta(hours=6)) == 0
    assert _jobs(ops) == []
    again = machine.State.of(_others(ops, task)[key])
    assert again.order is not None
    assert again.order.id == handed.order.id
    assert _hand_back_rows(ops) == [
        {"mode": "coordinator", "step": "handed_back", "job": "hand_back"},
        {"mode": "coordinator", "step": "handed_back", "reason": "not_coordinated"},
    ]


def _coordinated(ops: Ops) -> None:
    """A listed, coordinated repository of the hub's state and the reader's row of its pull request `NUMBER` at
    `HEAD` - what the hub's reader writes; the task's link comes from the device's involvement row."""
    repo = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo,
        ops.scene.org,
        REPO.lower(),
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        str(uuid7()),
        ops.scene.org,
        repo,
        NUMBER,
        HEAD,
    )


def _handed_one_of_each(ops: Ops, session: str, now: Any) -> None:
    """The task's two pull requests of `test_a_task_with_a_coordinated_and_an_uncoordinated_pull_request` through the
    hub's real paths: the coordinated one (`TAG`, linked by the involvement route) and one in a repository the hub does
    not coordinate (`OTHER`); both registered as the task's links (`POST /v1/device/pr-links`); the coordinated one's
    job `review_1` and the other one's job `hand_back` each delivered and its turn ended."""
    first = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, first, "created", pull={"repo": REPO, "number": NUMBER})[0] == 200
    second = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, second, "created", tag=OTHER)[0] == 200
    device = ops.fleet.client(ops.device)
    for tag in (TAG, OTHER):
        linked = device.post("/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": tag})
        assert linked.status_code == 200, linked.text
    _session(ops, session, "idle")
    for minutes in (0, 1):
        _sweep(ops, now + timedelta(minutes=minutes))
        [job] = _jobs(ops)
        _post(ops, job["id"], session)
        _turn(ops, session)


@pytest.mark.parametrize("outcome", ["merged", "closed"])
def test_a_handed_back_pull_request_that_is_merged_or_closed_drops_out(
    ops: Ops, core_org: CoreOrg, outcome: str
) -> None:
    """Review 1 of #2041 at 98ae9ec: once the link of a handed-back pull request has an outcome - the device's report
    `POST /v1/device/pr-outcomes`, the hub's real path - its key leaves the driver state's `others` (`_UNCOORDINATED`
    no longer finds it, and `step` never decides it `closed`), the task page no longer counts it, no job follows, and
    the task's coordinated pull request keeps its state."""
    core_org(ops.scene.org)
    _coordinated(ops)
    now = _now(ops)
    task, session = _on(ops)
    _handed_one_of_each(ops, session, now)
    key = f"{store.HANDED_KEY}1:{OTHER}"
    assert list(_others(ops, task)) == [key]
    assert _task_modes(ops, task)[0]["handed_back"] == 1
    own = _state(ops, task)
    item = {"session_id": session, "epoch": 1, "tag": OTHER, "outcome": outcome, "at": format_time(now)}
    reported = ops.fleet.client(ops.device).post("/v1/device/pr-outcomes", json={"items": [item]})
    assert reported.status_code == 200, reported.text
    rows_before = len(audit_rows(ops.desk, "task.mode_driver"))
    assert _sweep(ops, now + timedelta(minutes=3)) == 0  # nobody is told: no job
    assert _others(ops, task) == {}
    assert "handed_back" not in _task_modes(ops, task)[0]
    assert _jobs(ops) == []
    assert _state(ops, task) == own  # the coordinated pull request's own state is untouched
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver")[rows_before:] if row[0] == "hub"]
    assert hub == []  # no `closed` decision and no other row for the dropped one
    # a later pass changes nothing more
    assert _sweep(ops, now + timedelta(minutes=4)) == 0
    assert _others(ops, task) == {}


def test_a_task_with_a_coordinated_and_an_uncoordinated_pull_request(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of #2041 at 17cf44a: the pull request the device names in a coordinated repository is linked and keeps
    the hub's process (its job `review_1`); the other one the task opened gets its one job `hand_back` after the first
    job's turn, under the one-job rule; the task page counts only that one, and a repeat gives no second job."""
    core_org(ops.scene.org)
    _coordinated(ops)
    now = _now(ops)
    task, session = _on(ops)
    first = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, first, "created", pull={"repo": REPO, "number": NUMBER})[0] == 200
    second = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, second, "created", tag=OTHER)[0] == 200  # in a repository the hub does not coordinate
    assert _links(ops) == [(NUMBER, "created")]  # the real writer linked only the coordinated one
    _session(ops, session, "idle")
    _sweep(ops, now)
    [review] = _jobs(ops)
    own = _state(ops, task)
    assert own.order is not None
    assert (review["id"], own.number, own.order.kind) == (str(own.order.id), NUMBER, "review_1")
    assert _others(ops, task) == {}  # the hand-back waits behind the first job
    assert "handed_back" not in _task_modes(ops, task)[0]
    _post(ops, review["id"], session)
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=1))
    [handing] = _jobs(ops)
    key = f"{store.HANDED_KEY}1:{OTHER}"
    handed = machine.State.of(_others(ops, task)[key])
    assert handed.order is not None
    assert (handing["id"], handed.order.kind) == (str(handed.order.id), "hand_back")
    assert list(_others(ops, task)) == [key]  # the coordinated one is the task's own, not handed back
    assert _task_modes(ops, task)[0]["handed_back"] == 1
    _post(ops, handing["id"], session)
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=2))
    _sweep(ops, now + timedelta(minutes=3))
    assert _jobs(ops) == []
    assert machine.State.of(_others(ops, task)[key]).order.id == handed.order.id  # type: ignore[union-attr]
    assert _state(ops, task).step == "review_1"  # the coordinated one still waits for its review, the hub's
    assert [row.get("job") for row in _hand_back_rows(ops)] == ["hand_back", None]
