"""What the CI controller of a device asks the hub instead of GitHub (ADR-4550, KONZEPT E-93,
`agent_hub.ghmirror.cireports`) on a real PostgreSQL: the App's own check runs and statuses of a commit, and whether one
that is not named is missing at GitHub as well - which the hub says only while nothing it knows of speaks against it."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci, cireports, projector
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_mirror_session_checks import Checks
from tests.platform.hub.contexts.test_mirror_session_read import NAME, Database
from tests.platform.hub.ghmirror.support import HEAD, NEXT_HEAD, Sent, stored
from tests.platform.hub.ghmirror.test_checks import run, status
from tests.platform.hub.operations.support import Ops

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
GAP = (
    "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
    " repository_id) VALUES ('app:1', %s, %s, 0, 'failed', %s, now(), %s)"
)


class Reports(Checks):
    def ask(self, sha: str = HEAD, name: str = NAME) -> dict[str, Any]:
        """The answer of the route, checked against its contract by the client of the tests."""
        path = f"/v1/device/github-mirror/{name}/ci-reports?head_sha={sha}"
        status_code, body = error(self.client.get(path))
        assert status_code == 200, body
        return body

    def current(self) -> bool:
        body = self.ask()
        assert body["kept"] is True
        return bool(body["current"])


@pytest.fixture
def scene(ops: Ops, core_org: CoreOrg, writer: Database, owner: Database) -> Reports:
    core_org(ops.scene.org)
    return Reports(ops, writer, owner)


def own(run_id: int, name: str, conclusion: str | None = None, **change: Any) -> tuple[str, dict[str, Any]]:
    state = "in_progress" if conclusion is None else "completed"
    return ("check_run", run(run_id, state, 2, conclusion=conclusion, name=name, **{"app": display.app(), **change}))


def posted(status_id: int, context: str, state: str, sender: str | None = None) -> tuple[str, dict[str, Any]]:
    login = f"{display.app()[1]}[bot]" if sender is None else sender
    return ("status", status(status_id, state, 1, context=context, sender=login))


def test_the_app_s_own_reports_of_a_commit_newest_first(scene: Reports) -> None:
    """Another App or account posts what it likes under these names: the controller would adopt or end that run."""
    assert scene.ask() == {"kept": True, "current": True, "check_runs": [], "statuses": []}
    scene.send(
        own(11, "agent/lint", "cancelled"),
        own(12, "agent/lint"),
        own(13, "agent/ci"),
        own(14, "agent/migrations", "success"),
        own(15, "test"),  # what the App shows of a run is no report of the controller
        own(16, "agent/lint", app=(778, "other-ci")),
        own(17, "agent/lint", sha=NEXT_HEAD),
        posted(21, "agent/ci", "pending"),
        posted(22, "agent/ci", "success"),
        posted(23, "agent/lint", "failure"),
        posted(24, "agent/lint", "success", sender="someone"),
        posted(25, "other/ci", "success"),
    )
    body = scene.ask()
    assert body["current"] is True
    assert [(item["id"], item["name"], item["status"], item["conclusion"]) for item in body["check_runs"]] == [
        (14, "agent/migrations", "completed", "success"),
        (13, "agent/ci", "in_progress", None),
        (12, "agent/lint", "in_progress", None),
        (11, "agent/lint", "completed", "cancelled"),
    ]
    assert body["statuses"] == [
        {"context": "agent/lint", "state": "failure"},
        {"context": "agent/ci", "state": "success"},
    ]
    assert [item["id"] for item in scene.ask(NEXT_HEAD)["check_runs"]] == [17]
    assert scene.ask(name=NAME.upper())["check_runs"] == body["check_runs"]


def lost(scene: Reports, event: str, at: datetime, repository: int | None = None, reason: str = "failed") -> None:
    ident = f"lost-{event}-{at:%H%M%S}".replace("_", "-")
    scene.write(GAP.replace("'failed'", f"'{reason}'"), ident, event, at, repository)


def test_a_delivery_not_projected_yet_is_no_proof_that_a_run_is_missing(scene: Reports) -> None:
    assert scene.current()
    with scene.writer.transaction():
        stored(scene.writer, Sent(*own(11, "agent/lint")), scene.now - timedelta(seconds=ci.LAG_SECONDS + 1))
    assert not scene.current()
    with scene.writer.transaction():
        while projector.project_one(scene.writer, scene.now, checks_on=True) is not None:
            pass
    assert scene.current()
    assert [item["id"] for item in scene.ask()["check_runs"]] == [11]


@pytest.mark.parametrize("event", cireports.EVENTS)
def test_a_lost_delivery_of_the_last_hour_is_no_proof_either(scene: Reports, event: str) -> None:
    lost(scene, "workflow_run", scene.now)  # no report of the controller
    lost(scene, event, scene.now - cireports.LOST_WITHIN - timedelta(seconds=1))
    lost(scene, event, scene.now, repository=8)  # another repository's
    assert scene.current()
    lost(scene, event, scene.now - timedelta(minutes=30), repository=scene.double.id)
    assert not scene.current()


def test_a_ledger_not_compared_lately_is_no_proof_either(scene: Reports) -> None:
    scene.compared(scene.now - cireports.COMPARED)
    assert scene.current()
    scene.compared(scene.now - cireports.COMPARED - timedelta(seconds=1))
    assert not scene.current()
    scene.write("UPDATE hub.gh_hook_health SET compared_at = NULL")
    assert not scene.current()


REASON = (
    "INSERT INTO hub.gh_sync_reason (id, kind, object_id, owner, repository_id, head_sha, cause, seq, opened_at)"
    " VALUES (gen_random_uuid(), 'delivery', NULL, 'invented-org', %s, %s, 'failed', 1, now())"
)


def test_a_rebuild_a_mirror_without_checks_and_an_open_reason_are_no_proof_either(scene: Reports) -> None:
    for column, value, usual in (
        ("rebuild_requested_at", "now()", "NULL"),
        ("replay_until", "seq", "NULL"),
        ("checks_since", "1", "0"),
        ("checks_through", "checks_through + 1", "seq"),
    ):
        scene.write(f"UPDATE hub.gh_position SET {column} = {value} WHERE name = 'projector'")
        assert not scene.current(), column
        scene.write(f"UPDATE hub.gh_position SET {column} = {usual} WHERE name = 'projector'")
        assert scene.current(), column
    scene.write(REASON, scene.double.id, NEXT_HEAD)
    assert scene.current()
    scene.write(REASON, scene.double.id, HEAD)
    assert not scene.current()


def test_a_list_that_is_cut_is_no_proof_either(scene: Reports, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.send(own(11, "agent/lint"), own(12, "agent/lint"), posted(21, "agent/ci", "pending"))
    monkeypatch.setattr(cireports, "RUNS_MAX", 2)
    assert scene.current()
    monkeypatch.setattr(cireports, "RUNS_MAX", 1)
    body = scene.ask()
    assert (body["current"], [item["id"] for item in body["check_runs"]]) == (False, [12])
    monkeypatch.setattr(cireports, "RUNS_MAX", 2)
    scene.send(posted(22, "agent/lint", "pending"))
    monkeypatch.setattr(cireports, "STATUSES_MAX", 1)
    body = scene.ask()
    assert (body["current"], len(body["statuses"])) == (False, 1)
    monkeypatch.setattr(cireports, "STATUSES_MAX", 2)
    monkeypatch.setattr(cireports, "STATUSES_READ", 1)
    assert not scene.current()


def test_a_repository_the_hub_does_not_keep_for_the_device(scene: Reports, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = {"kept": False}
    assert scene.ask(name="invented-org/unknown") == kept
    scene.repository(unlisted_at=scene.now)
    assert scene.ask() == kept
    scene.repository(unlisted_at=None)
    assert scene.current()
    scene.repository(coordinated=False)  # read for the overview alone
    assert scene.ask() == kept
    scene.repository(coordinated=True)
    # the repository of an organization the device works for no workgroup of
    scene.write("UPDATE hub.core_repo SET org_id = gen_random_uuid() WHERE id = %s", scene.repo_id)
    assert scene.ask() == kept
    monkeypatch.setattr(ci, "enabled_in", lambda _features: False)
    assert scene.ask() == kept


@pytest.mark.parametrize("sha", [None, "", "x", "a" * 39, "A" * 40, "a" * 41])
def test_a_question_that_names_no_commit(scene: Reports, sha: str | None) -> None:
    query = "" if sha is None else f"?head_sha={sha}"
    answer = scene.client.get(f"/v1/device/github-mirror/{NAME}/ci-reports{query}", extensions=NOT_CONTRACT)
    assert error(answer)[0] == 400
    assert answer.json()["detail"] == {"pointers": ["/head_sha"]}
    named = scene.client.get(f"/v1/device/github-mirror/-/x/ci-reports?head_sha={HEAD}", extensions=NOT_CONTRACT)
    assert named.status_code == 404
