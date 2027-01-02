"""What the CI controller of a device asks the hub instead of GitHub (ADR-4550, KONZEPT E-93,
`agent_hub.ghmirror.cireports`) on a real PostgreSQL: the App's own check runs and statuses of a commit, and whether one
that is not named is missing at GitHub as well - which the hub says only while nothing it knows of speaks against it -
and what becomes of a creation without an answer, which the hub alone decides (KONZEPT E-76)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci, cireports, projector
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_mirror_session_checks import Checks
from tests.platform.hub.contexts.test_mirror_session_read import NAME, Database
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.ghmirror.support import HEAD, NEXT_HEAD, Sent, stored
from tests.platform.hub.ghmirror.test_checks import run, status
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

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

    @property
    def moment(self) -> datetime:
        found: datetime = self.ops.hub.clock()
        return found

    def post(self, *creations: dict[str, Any], age: int = 0, name: str = NAME, **change: Any) -> Any:
        body = {"head_sha": HEAD, "age": age, "creations": list(creations), "refused": None, **change}
        return self.client.post(f"/v1/device/github-mirror/{name}/ci-reports", json=body)

    def decided(self, *creations: dict[str, Any], **change: Any) -> list[tuple[str, int | None, str | None]]:
        """The hub's decision on each creation: `decision`, `run` and `reason`."""
        status_code, body = error(self.post(*creations, **change))
        assert status_code == 200, body
        told = body["creations"]
        assert [(one["id"], one["attempts"]) for one in told] == [(one["id"], one["attempts"]) for one in creations]
        return [(one["decision"], one["run"], one["reason"]) for one in told]

    def later(self, seconds: float) -> None:
        """Time goes on, and the ledger is compared with GitHub's list as it always is."""
        self.ops.hub.clock.advance(seconds)
        self.compared(self.moment)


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


def waits(scene: Reports, payload: tuple[str, dict[str, Any]], ago: float = 0.0) -> None:
    """The hub took the delivery `ago` seconds ago, and the projector has not come to it yet."""
    with scene.writer.transaction():
        stored(scene.writer, Sent(*payload), scene.moment - timedelta(seconds=ago))


def projected(scene: Reports) -> None:
    with scene.writer.transaction():
        while projector.project_one(scene.writer, scene.moment, checks_on=True) is not None:
            pass


@pytest.mark.parametrize("ago", [0, ci.LAG_SECONDS + 1])
def test_a_delivery_not_projected_yet_is_no_proof_that_a_run_is_missing(scene: Reports, ago: int) -> None:
    """However short it waits. Red on the old state: one that waited less than ten seconds counted as projected."""
    assert scene.current()
    waits(scene, own(11, "agent/lint"), ago)
    assert not scene.current()
    projected(scene)
    assert scene.current()
    assert [item["id"] for item in scene.ask()["check_runs"]] == [11]


def test_only_a_waiting_delivery_that_may_be_of_the_repository_counts(
    scene: Reports, monkeypatch: pytest.MonkeyPatch
) -> None:
    event, payload = own(11, "agent/lint")
    waits(scene, (event, {**payload, "repository": {**payload["repository"], "full_name": "Invented-Org/Other"}}))
    assert scene.current()
    monkeypatch.setattr(cireports, "AHEAD", 1)  # so many wait that the ones behind them are not looked at
    assert not scene.current()
    monkeypatch.setattr(cireports, "AHEAD", 2)
    assert scene.current()
    monkeypatch.undo()
    waits(scene, (event, {name: value for name, value in payload.items() if name != "repository"}))
    assert not scene.current()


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


# -- the decision on a creation without an answer ----------------------------------------------------------------------


def creation(attempts: int = 1, **change: Any) -> dict[str, Any]:
    found = {"id": new_id(), "name": "agent/lint", "age": 5, "attempts": attempts, "known": 0, "given_up": False}
    return {**found, "sent": "queued", "report": "queued", **change}


SETTLED, GIVEN_UP = (int(bound.total_seconds()) for bound in (cireports.SETTLED, cireports.GIVEN_UP))
WAIT, STOP, DONE = (("wait", None, None), ("stop", None, None), ("done", None, None))
ABSENT, UNPROVEN = ("create", None, "absent"), ("create", None, "unproven")


def test_a_creation_delivered_right_before_the_bound_is_never_declared_missing(scene: Reports) -> None:
    """The finding of the review: the delivery comes at 119 s and is projected after the question at 120 s. Red on the
    old state: the mirror counted as current, so the device made the run a second time."""
    asked = creation(age=10**8, sent="in_progress")  # the times GitHub names in these payloads lie far back
    assert scene.decided(asked) == [WAIT]
    scene.later(SETTLED - 1)
    waits(scene, own(11, "agent/lint"))
    scene.later(1)
    assert scene.decided(asked) == [WAIT]
    projected(scene)
    assert scene.decided(asked) == [("adopt", 11, None)]


@pytest.mark.parametrize("report", ["in_progress", "success"])
def test_the_run_of_an_earlier_attempt_never_stands_for_the_newest_one(scene: Reports, report: str) -> None:
    """Both answers of GitHub are lost, and the delivery of the first run comes first. Red on the old state: the run
    that says `queued` was taken up for the newest attempt, whose own run the controller then made a second time."""
    asked = creation(age=10**8)
    assert scene.decided(asked) == [WAIT]
    asked = {**asked, "attempts": 2, "sent": report, "report": report}
    scene.send(("check_run", run(11, "queued", 2, name="agent/lint", app=display.app())))
    assert scene.decided(asked) == [WAIT]
    scene.send(own(12, "agent/lint", None if report == "in_progress" else report))
    assert scene.decided(asked) == [("adopt", 12, None)]


def test_a_failure_under_a_newer_success_is_sent_again(scene: Reports) -> None:
    """Both results are in the record. Red on the old state: the older one, the failure that was lost, was taken up, so
    the newest check run of a check that failed stayed green."""
    asked = creation(age=10**8, sent="failure", report="failure")
    scene.send(own(11, "agent/lint", "failure"), own(12, "agent/lint", "success"))
    assert scene.decided(asked) == [WAIT]
    scene.later(SETTLED)
    assert scene.decided(asked) == [ABSENT]
    again = {**asked, "attempts": 2}
    scene.send(own(13, "agent/lint", "failure"))
    assert scene.decided(again) == [("adopt", 13, None)]


def test_the_record_proves_a_creation_missing_once_it_is_whole_and_settled(scene: Reports) -> None:
    asked = creation()
    assert scene.decided(asked) == [WAIT]
    scene.later(SETTLED - 1)
    assert scene.decided(asked) == [WAIT]
    scene.later(1)
    assert scene.decided(asked) == [ABSENT]
    assert scene.decided(asked) == [ABSENT]  # the same authorization, until it is spent
    again = {**asked, "attempts": 2}
    assert scene.decided(again) == [WAIT]  # spent: this attempt is waited for as long as the first one
    scene.later(SETTLED)
    assert scene.decided(again) == [ABSENT]


def test_a_delivery_lost_since_the_creation_is_no_proof_after_an_hour_either(scene: Reports) -> None:
    """It may be the one that named the run. Red on the old state: it counted for an hour, so then the run was made a
    second time as proven missing. One from before the creation holds up nothing."""
    asked = creation(age=0)
    assert scene.decided(asked) == [WAIT]
    lost(scene, "check_run", scene.moment, repository=scene.double.id)
    scene.later(GIVEN_UP)
    assert scene.decided(asked) == [UNPROVEN]
    again = {**asked, "attempts": 2}
    assert scene.decided(again) == [WAIT]
    scene.later(2 * cireports.LOST_WITHIN.total_seconds())
    assert scene.current()
    assert scene.decided(again) == [STOP]
    younger = creation(age=0)
    assert scene.decided(younger) == [WAIT]
    scene.later(SETTLED)
    assert scene.decided(younger) == [ABSENT]


def rows(scene: Reports) -> list[tuple[Any, ...]]:
    found = scene.owner.execute("SELECT attempts, granted, reason, unproven FROM hub.ci_creation")
    return found.fetchall()


def test_one_creation_without_a_proof_is_granted_for_good(scene: Reports, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mirror proves nothing, and every answer of GitHub is lost: the authorization is a row of the hub, so neither
    a lost answer of the hub nor a restart of it or of the device gives a second one. Red on the old state: the device
    alone counted, from its last attempt on, so another creation followed every ten minutes."""
    scene.write("UPDATE hub.gh_position SET checks_since = 1 WHERE name = 'projector'")
    asked = creation()
    assert scene.decided(asked) == [WAIT]
    scene.later(GIVEN_UP - 1)
    assert scene.decided(asked) == [WAIT]
    scene.later(1)
    assert [scene.decided(asked), scene.decided(asked)] == [[UNPROVEN]] * 2
    assert rows(scene) == [(1, 2, "unproven", ["queued"])]
    again = {**asked, "attempts": 2}
    assert scene.decided(again) == [WAIT]
    for _ in range(3):
        scene.later(GIVEN_UP)
        assert scene.decided(again) == [STOP]
    for _ in range(3):  # a day and longer: still none
        scene.later(cireports.LATE.total_seconds())
        assert scene.decided(again) == [DONE]
    assert rows(scene) == [(2, 2, "unproven", ["queued"])]
    scene.write("UPDATE hub.gh_position SET checks_since = 0 WHERE name = 'projector'")
    assert scene.decided(again) == [ABSENT]  # a proof grants more
    assert rows(scene) == [(2, 3, "absent", ["queued"])]


def test_a_later_phase_gets_one_creation_without_a_proof_of_the_same_one(scene: Reports) -> None:
    """What the check says by now goes out under the open creation, and the hub decides on it."""
    scene.write("UPDATE hub.gh_position SET checks_since = 1 WHERE name = 'projector'")
    asked = creation()
    assert scene.decided(asked) == [WAIT]
    scene.later(GIVEN_UP)
    assert scene.decided(asked) == [UNPROVEN]
    asked = {**asked, "attempts": 2, "report": "in_progress"}
    assert scene.decided(asked) == [WAIT]  # not at once: the newest attempt is waited for
    scene.later(GIVEN_UP)
    assert scene.decided(asked) == [UNPROVEN]
    asked = {**asked, "attempts": 3, "sent": "in_progress"}
    assert scene.decided(asked) == [WAIT]
    scene.later(GIVEN_UP)
    assert [scene.decided({**asked, "report": report}) for report in ("in_progress", "queued")] == [[STOP]] * 2
    assert rows(scene) == [(3, 3, "unproven", ["queued", "in_progress"])]


def test_a_grant_not_spent_goes_over_to_the_report_of_now(scene: Reports) -> None:
    """The answer for `queued` was lost, and the check passed since. Red on the old state: the grant for `queued` was
    answered for `success` too, which then got one of its own as well."""
    scene.write("UPDATE hub.gh_position SET checks_since = 1 WHERE name = 'projector'")
    asked = creation()
    assert scene.decided(asked) == [WAIT]
    scene.later(GIVEN_UP)
    for report in ("queued", "in_progress", "success"):
        [told] = scene.post({**asked, "report": report}).json()["creations"]
        assert (told["decision"], told["reason"], told["report"]) == ("create", "unproven", report)
        assert rows(scene) == [(1, 2, "unproven", [report])]
    asked = {**asked, "attempts": 2, "sent": "success", "report": "success"}
    assert scene.decided(asked) == [WAIT]
    scene.later(GIVEN_UP)
    assert scene.decided(asked) == [STOP]
    assert scene.decided({**asked, "report": "queued"}) == [UNPROVEN]  # that one never went out
    scene.write("UPDATE hub.gh_position SET checks_since = 0 WHERE name = 'projector'")
    assert scene.decided({**asked, "report": "queued"}) == [ABSENT]  # the proof came before it was used
    assert rows(scene) == [(2, 3, "absent", ["success"])]


def test_the_hub_keeps_what_the_newest_attempt_said(scene: Reports) -> None:
    """An older file does not know it: the ended run of that attempt is taken up all the same, and no other one."""
    scene.write("UPDATE hub.gh_position SET checks_since = 1 WHERE name = 'projector'")
    asked = creation(age=10**8)
    assert scene.decided(asked) == [WAIT]
    assert scene.decided({**asked, "attempts": 2, "sent": "success", "report": "success"}) == [WAIT]
    scene.send(own(11, "agent/lint", "success"))
    [told] = scene.post({**asked, "report": "success"}).json()["creations"]
    assert (told["decision"], told["attempts"], told["run"]) == ("wait", 2, None)  # its number first
    lost_word = {**asked, "attempts": 2, "sent": None}
    assert scene.decided({**lost_word, "report": "success"}) == [("adopt", 11, None)]
    assert scene.decided({**lost_word, "report": "failure"}) == [("adopt", 11, None)]
    kept = scene.owner.execute("SELECT sent FROM hub.ci_creation").fetchall()
    assert kept == [("success",)]


def test_fewer_attempts_than_the_hub_knows_get_no_grant_that_was_spent(scene: Reports) -> None:
    """An older file was put back. Red on the old state: the grant of the second attempt was answered again."""
    scene.write("UPDATE hub.gh_position SET checks_since = 1 WHERE name = 'projector'")
    asked = creation()
    assert scene.decided(asked) == [WAIT]
    scene.later(GIVEN_UP)
    assert scene.decided(asked) == [UNPROVEN]
    assert scene.decided({**asked, "attempts": 2}) == [WAIT]
    scene.later(GIVEN_UP)
    for _ in range(2):
        [told] = scene.post(asked).json()["creations"]
        assert (told["decision"], told["attempts"]) == ("wait", 2)
    assert rows(scene) == [(2, 2, "unproven", ["queued"])]
    assert scene.decided({**asked, "attempts": 2}) == [STOP]


def test_a_mirror_that_cannot_tell_is_no_missing_right(scene: Reports, monkeypatch: pytest.MonkeyPatch) -> None:
    """The device serves the repository, and the hub mirrors no checks: it decides, and nothing is proven."""
    monkeypatch.setattr(ci, "enabled_in", lambda _features: False)
    asked = creation()
    assert scene.decided(asked, age=SETTLED) == [WAIT]
    body = scene.post(asked, age=SETTLED).json()
    rest = {name: body[name] for name in body if name != "creations"}
    assert rest == {"kept": False, "settled": False, "refused": None}
    scene.later(GIVEN_UP)
    assert scene.decided(asked) == [UNPROVEN]


def test_the_record_is_settled_for_a_controller_that_runs_long_enough(scene: Reports) -> None:
    assert scene.post(age=SETTLED - 1).json()["settled"] is False
    body = scene.post(age=SETTLED).json()
    assert (body["settled"], body["current"], body["kept"], body["creations"]) == (True, True, True, [])
    waits(scene, own(11, "agent/lint"))
    assert scene.post(age=SETTLED).json()["settled"] is False


NOW = datetime(2026, 12, 31, 6, tzinfo=UTC)


def heard(
    seconds: float, *, granted: int = 1, reason: str | None = None, unproven: bool = False, attempts: int = 1
) -> cireports.Heard:
    since = NOW - timedelta(seconds=seconds)
    return cireports.Heard(since, attempts, since, granted, reason, ("queued",) if unproven else ())


def listed(
    number: int, name: str = "agent/lint", ago: float = 0.0, ended: str | None = None
) -> tuple[int, str, str, str | None, datetime]:
    return number, name, "queued" if ended is None else "completed", ended, NOW - timedelta(seconds=ago)


DAY = int(cireports.LATE.total_seconds())
SKEW = int(cireports.SKEW.total_seconds())


@pytest.mark.parametrize(
    ("change", "row", "current", "runs", "decision"),
    [
        ({}, heard(5), True, (listed(9), listed(8)), ("adopt", 9, None)),  # the newest one
        ({"known": 9}, heard(5), True, (listed(9),), WAIT),  # the one before it
        ({}, heard(5), True, (listed(9, "agent/ci"),), WAIT),  # of another name
        ({}, heard(5), True, (listed(9, ago=5 + SKEW),), ("adopt", 9, None)),
        ({}, heard(5), True, (listed(9, ago=6 + SKEW),), WAIT),  # from long before it was sent
        ({}, heard(SETTLED), False, (listed(9),), ("adopt", 9, None)),  # what is named is there, proof or not
        ({}, heard(5, granted=2, reason="unproven", unproven=True), False, (), UNPROVEN),
        ({}, heard(GIVEN_UP, unproven=True), False, (), STOP),
        ({}, heard(DAY, unproven=True), False, (), DONE),
        ({"report": "success"}, heard(DAY, unproven=True), False, (), UNPROVEN),  # granted for another report only
        ({"sent": "success"}, heard(5), True, (listed(9, ended="success"),), ("adopt", 9, None)),
        ({"sent": "in_progress"}, heard(5), True, (listed(9),), WAIT),  # the run of an earlier attempt
        ({"sent": "in_progress"}, heard(SETTLED), True, (listed(9),), ABSENT),
        ({"sent": "success"}, heard(5), True, (listed(9),), WAIT),
        ({"sent": "success"}, heard(5), True, (listed(10), listed(9, ended="success")), ("adopt", 9, None)),
        # one that fits under a newer one that ended with something else
        ({"sent": "failure"}, heard(5), True, (listed(10, ended="success"), listed(9, ended="failure")), WAIT),
        (  # also where the newer one ended long before it was sent
            {"sent": "failure"},
            heard(5),
            True,
            (listed(10, ago=6 + SKEW, ended="success"), listed(9, ended="failure")),
            WAIT,
        ),
        ({"sent": "failure"}, heard(SETTLED), True, (listed(10, ended="success"), listed(9, ended="failure")), ABSENT),
        *(  # one that ended just now under a newer one that says the same and ended long before: it is no new one
            (
                {"sent": "success", "report": report},
                heard(seconds),
                True,
                (listed(13, ago=600, ended="success"), listed(12, ago=300), listed(11, ended="success")),
                decision,
            )
            for report in ("success", "failure")
            for seconds, decision in ((5, WAIT), (SETTLED, ABSENT))
        ),
        ({}, heard(5), True, (listed(11), listed(10, ended="success"), listed(9)), ("adopt", 11, None)),
        ({}, heard(5), True, (listed(10, ended="success"), listed(9)), WAIT),
        ({}, heard(5), True, (listed(10, "agent/ci", ended="success"), listed(9)), ("adopt", 9, None)),
        ({"sent": None, "report": "in_progress"}, heard(5), True, (listed(9),), ("adopt", 9, None)),  # nobody knows
        ({"sent": "failure"}, heard(5), True, (listed(9, ended="success"),), WAIT),  # not the one that was sent
        ({"sent": "failure"}, heard(SETTLED), True, (listed(9, ended="success"),), ABSENT),
        ({"sent": None}, heard(5), True, (listed(9, ended="success"),), WAIT),
        ({"sent": None, "report": "success"}, heard(5), True, (listed(9, ended="success"),), ("adopt", 9, None)),
        ({}, heard(5, granted=2, attempts=2), True, (listed(9),), WAIT),  # an older file: the hub's number first
        ({}, heard(SETTLED, granted=2, attempts=2), True, (), WAIT),
        ({}, heard(SETTLED, granted=2, reason="unproven", unproven=True), True, (), ABSENT),
        ({}, heard(5, granted=2, reason="absent", unproven=True), False, (), ABSENT),  # proven when it was granted
        ({"given_up": True}, heard(SETTLED - 1), True, (listed(9),), WAIT),
        ({"given_up": True}, heard(SETTLED), True, (listed(9),), DONE),  # the controller ends what the record names
        ({"given_up": True}, heard(GIVEN_UP), False, (), WAIT),
        ({"given_up": True}, heard(DAY), False, (), DONE),
    ],
)
def test_the_decision(
    change: dict[str, Any],
    row: cireports.Heard,
    current: bool,
    runs: tuple[Any, ...],
    decision: tuple[str, int | None, str | None],
) -> None:
    asked = cireports.Asked(**{**creation(), "id": UUID(new_id()), **change})
    assert cireports.decide(asked, row, cireports.Record(True, current, runs), NOW) == decision


CONFLICT, NOT_SERVED = ("status", None, "id_conflict"), ("status", None, "not_served")


def owners(scene: Reports) -> list[str]:
    return [str(row[0]) for row in scene.owner.execute("SELECT device_id FROM hub.ci_creation").fetchall()]


def test_an_id_stands_for_one_creation_of_one_organization(scene: Reports) -> None:
    asked = creation()
    assert scene.decided(asked) == [WAIT]
    assert scene.decided({**asked, "name": "agent/ci"}) == [CONFLICT]
    assert scene.decided(asked, head_sha=NEXT_HEAD) == [CONFLICT]
    assert rows(scene) == [(1, 1, None, [])]
    # what is told is what the device said, never the other row, and the rest of the question is decided
    assert scene.decided({**asked, "attempts": 5}, creation(), head_sha=NEXT_HEAD) == [CONFLICT, WAIT]
    assert rows(scene) == [(1, 1, None, [])] * 2
    scene.write("UPDATE hub.ci_creation SET org_id = gen_random_uuid()")
    [told] = scene.post({**asked, "report": "success"}).json()["creations"]
    assert (told["decision"], told["reason"], told["report"]) == ("status", "id_conflict", "success")
    assert set(owners(scene)) == {str(scene.ops.device.id)}


def test_a_new_enrollment_over_the_same_file_goes_on_with_the_creation(scene: Reports) -> None:
    """The device that asks owns it from then on, with the attempts and the grants it had. Red on the old state: every
    question about the commit was a `409`, and the controller waited for good."""
    scene.write("UPDATE hub.gh_position SET checks_since = 1 WHERE name = 'projector'")
    asked, first = creation(), scene.client
    assert scene.decided(asked) == [WAIT]
    scene.later(GIVEN_UP)
    assert scene.decided(asked) == [UNPROVEN]
    second = scene.ops.scene.other_device
    scene.client = scene.ops.fleet.client(second)
    assert scene.decided(asked) == [UNPROVEN]  # the same grant, not another one
    assert (owners(scene), rows(scene)) == ([str(second.id)], [(1, 2, "unproven", ["queued"])])
    again = {**asked, "attempts": 2}
    assert scene.decided(again) == [WAIT]
    scene.later(GIVEN_UP)
    assert scene.decided(again) == [STOP]
    scene.client = first  # the device before asks once more: it gets no spent grant either
    assert scene.decided({**asked, "attempts": 2}) == [STOP]
    kept = scene.owner.execute("SELECT count(*) FROM hub.row_history WHERE table_name = 'ci_creation'").fetchone()
    assert kept is not None
    assert kept[0] >= 3


def foreign(scene: Reports, *, assigned: bool) -> Any:
    """The client of a device that has nothing to do with the repository: `assigned` to a workgroup of an organization
    of its own, or to none at all."""
    fleet = scene.ops.fleet
    device = fleet.org_device(stored_org(fleet.world)) if assigned else fleet.platform_device()[0]
    return fleet.client(device)


@pytest.mark.parametrize(
    "why",
    ["no_workgroup", "its_own_organization", "taken_over", "overview_only", "no_longer_listed", "unknown_repository"],
)
def test_a_device_that_does_not_serve_the_repository_gets_nothing_and_leaves_nothing(scene: Reports, why: str) -> None:
    """Security: red on the first state, where only the read was bound to the device's organizations, so that each of
    these was stored and granted a creation after ten minutes. The hub says what the controller does then (KONZEPT
    E-76), the same for a repository it does not know."""
    name = NAME
    if why in ("no_workgroup", "its_own_organization"):
        scene.client = foreign(scene, assigned=why == "its_own_organization")
    elif why == "taken_over":  # the repository is one of another organization
        scene.write("UPDATE hub.core_repo SET org_id = gen_random_uuid() WHERE id = %s", scene.repo_id)
    elif why == "overview_only":
        scene.repository(coordinated=False)
    elif why == "no_longer_listed":
        scene.repository(unlisted_at=scene.now)
    else:
        name = "invented-org/unknown"
    asked, refused = creation(attempts=3), {"name": "agent/ci", "report": "success"}
    told = {"id": asked["id"], "attempts": 3, "decision": "status", "run": None, "reason": "not_served"}
    nothing: dict[str, Any] = {"kept": False, "settled": False, "creations": [], "refused": None}
    for wait in (0, GIVEN_UP, cireports.LATE.total_seconds()):
        scene.later(wait)
        body = error(scene.post(asked, name=name, age=SETTLED))
        assert body == (200, {**nothing, "creations": [{**told, "report": "queued"}]})
    assert error(scene.post(name=name)) == (200, nothing)  # also a question without a creation
    as_status = {**refused, "decision": "status", "reason": "github_refused"}
    assert error(scene.post(name=name, refused=refused)) == (200, {**nothing, "refused": as_status})
    assert rows(scene) == []


@pytest.mark.parametrize("report", cireports.REPORTS)
def test_the_hub_says_what_becomes_of_a_report_github_refused(scene: Reports, report: str) -> None:
    refused = {"name": "agent/lint", "report": report}
    asked = creation()
    body = scene.post(asked, refused=refused).json()
    assert body["refused"] == {**refused, "decision": "status", "reason": "github_refused"}
    assert [one["decision"] for one in body["creations"]] == ["wait"]
    assert scene.post(asked).json()["refused"] is None


@pytest.mark.parametrize("assigned", [True, False])
def test_a_creation_is_not_taken_over_by_a_device_without_the_right(scene: Reports, assigned: bool) -> None:
    asked = creation()
    assert scene.decided(asked) == [WAIT]
    first, scene.client = scene.client, foreign(scene, assigned=assigned)
    scene.later(GIVEN_UP)
    assert scene.decided({**asked, "attempts": 3}) == [NOT_SERVED]
    assert (owners(scene), rows(scene)) == ([str(scene.ops.device.id)], [(1, 1, None, [])])
    scene.client = first
    assert scene.decided(asked) == [ABSENT]


@pytest.mark.parametrize(
    "change",
    [
        {"head_sha": "x"},
        {"age": -1},
        {"creations": [{**creation(), "name": "test"}]},
        {"creations": [{**creation(), "attempts": 0}]},
        {"creations": [{**creation(), "report": "completed"}]},
        {"creations": [{**creation(), "report": None}]},
        {"creations": [creation(id="01a2c799-91c2-7f6d-a505-a03c691cf5f3")] * 2},
        {"creations": [creation() for _ in range(cireports.CREATIONS_MAX + 1)]},
        {"refused": {"name": "test", "report": "queued"}},
        {"refused": {"name": "agent/lint", "report": "completed"}},
        {"refused": {"name": "agent/lint"}},
    ],
)
def test_a_question_out_of_form_keeps_nothing(scene: Reports, change: dict[str, Any]) -> None:
    body = {"head_sha": HEAD, "age": 0, "creations": [], "refused": None, **change}
    answer = scene.client.post(f"/v1/device/github-mirror/{NAME}/ci-reports", json=body, extensions=NOT_CONTRACT)
    assert answer.status_code == 400, answer.text
    assert rows(scene) == []
