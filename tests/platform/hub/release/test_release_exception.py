"""U-HUB-release (ADR-1821 section 12 with its amendment of 2026-12-24): a release whose checks did not all pass goes on
only with the deliberate exception of an admin of the organization that names every open check - failed, missing or
running - of exactly the approved head, none of which GitHub itself requires, given with the verified passkey approval,
stored and audited in its transaction; the executor lets the checks pass for that release, head and names alone, and
asks the role and GitHub's rules again right before it writes.

Red on the old state: any person with a release grant could except red checks, whatever GitHub requires, and nobody a
missing or running one."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import MAX_DETAIL_TEXT
from agent_hub.automerge import release_hold
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy import constraints, engine
from agent_hub.mergepolicy.inputs import GATE_ASKED, KEY
from agent_hub.merging import executor
from agent_hub.merging.policy import FACTS_PENDING, REVIEW_PENDING, Assessment, Pinned
from agent_hub.pulls import derive
from agent_hub.release import exception, gate
from agent_hub.release import facts as release_facts
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import Writer, grant, local_client, manage, session_client
from tests.platform.hub.merging.test_merge_constraints import keep
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    RED,
    Authenticator,
    approve,
    check,
    configure_mailbox,
    enroll,
    facts,
    org_role,
    overview_row,
    pull_facts,
    red_checks,
    release_pull,
    release_text,
    scene_release,
)
from tests.platform.hub.tasks.support import audit_rows

OTHER = "1" * 40
RED_FACTS: dict[str, Any] = {"gate": "failure", "checks": "failure", "red_checks": True}


class Release:
    """The release pull request with red checks, a person with a grant and two keys who is an admin of the organization
    on the platform, and the device's proposal."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.checkpoints = checkpoints
        scene_release(checkpoints)
        red_checks(checkpoints)
        self.writer = checkpoints.scene.writer
        org_role(checkpoints, self.writer.id, "admin")
        assert grant(checkpoints, self.writer.id, base="main", release=True)[0] == 200
        _mailbox, self.device = configure_mailbox(checkpoints)
        self.keys = [enroll(checkpoints, self.writer.id) for _ in range(2)]
        self.text = release_text(checkpoints.outbox.hub.clock())
        self.seq, self.signed = self.device.propose(self.text)

    def give(
        self, key: int = 0, exception: Mapping[str, str] | Sequence[str] | None = None, **extra: Any
    ) -> tuple[int, Any]:
        return approve(
            self.checkpoints,
            extra.pop("actor", self.writer),
            self.device,
            self.keys[key],
            self.text,
            seq=self.seq,
            proposal_sig=self.signed,
            exception=exception,
            **extra,
        )

    def order(self, names: Mapping[str, str] | Sequence[str] | None = RED) -> None:
        """Every approval the release needs, each with the exception `names`."""
        for index in range(2):
            status, body = self.give(index, names)
            assert status == 200, body
            if body["state"] == "ordered":
                return
        raise AssertionError(body)

    def reason(self, answer: tuple[int, Any]) -> str:
        assert answer[0] == 409, answer
        assert self.stored() == []
        return str(answer[1]["detail"]["reason"])

    def page(self) -> dict[str, Any]:
        """What the page shows the person (`GET .../release-overview`)."""
        wg = self.checkpoints.scene.wg
        asked = {"repo": "DFXswiss/agent", "number": NUMBER}
        status, body = error(self.writer.browser.get(f"/v1/workgroups/{wg}/release-overview", params=asked))
        assert status == 200, body
        return dict(body)

    def stored(self) -> list[tuple[Any, ...]]:
        return self.checkpoints.outbox.desk.rows(
            "SELECT a.person_id::text, e.person_id::text, e.number, e.head, e.checks FROM hub.release_exception e"
            " JOIN (SELECT id, release_id, person_id FROM hub.release_approval UNION ALL"
            " SELECT id, release_id, person_id FROM hub.release_approval_again) a"
            " ON a.id = e.approval_id AND a.release_id = e.release_id"
            " ORDER BY e.at, e.id"
        )

    def run(self) -> tuple[Writer, list[tuple[Any, ...]]]:
        """One pass of the executor with the hub's own assessment and the workgroup's kept criteria."""
        hub, writer = self.checkpoints.outbox.hub, Writer()
        gate.relying(hub.config)
        assessor = engine.HubAssessor(
            hub.pool, hub.clock, criteria_on_hub=True, criteria=constraints.KeptCriteria(hub.clock)
        )
        executor.run_pass(hub.pool, hub.clock, assessor=assessor, writer=writer)
        rows = self.checkpoints.outbox.desk.rows(
            "SELECT state, reason, blockers FROM hub.merge_request ORDER BY created_at, id"
        )
        return writer, rows


@pytest.fixture
def release(checkpoints: Checkpoints) -> Release:
    return Release(checkpoints)


def _green(checkpoints: Checkpoints) -> None:
    """The red checks of `red_checks` passed since."""
    check(checkpoints, "unit", "success")
    check(checkpoints, "release gate", "success", kind="status", workflow="", status="success")
    pull_facts(checkpoints)


def test_red_checks_take_no_approval_without_an_exception(release: Release) -> None:
    assert release.reason(release.give()) == "checks_red"
    assert release.checkpoints.outbox.desk.rows("SELECT 1 FROM hub.release_approval") == []


def test_the_exception_is_stored_and_audited_with_the_verified_approval(release: Release) -> None:
    """Red without the change: neither the states of the checks nor the role and the read that justified it."""
    read_at = release.checkpoints.outbox.hub.clock()
    status, body = release.give(exception=list(reversed(RED)))  # any order
    assert status == 200, body
    writer = release.writer.id
    assert release.stored() == [(writer, writer, NUMBER, HEAD, [{"name": name, "state": "failed"} for name in RED])]
    desk = release.checkpoints.outbox.desk
    assert desk.rows("SELECT role, rules_read_at FROM hub.release_exception") == [("admin", read_at)]
    [row] = audit_rows(desk, exception.AUDIT)
    assert (row[0], str(row[1])) == ("user", writer)
    assert row[3] == {
        "pull": NUMBER,
        "head": HEAD,
        "count": 2,
        "checks": json.dumps([f"failed: {name}" for name in RED]),
        "part": 1,
        "parts": 1,
        "role": "admin",
        "rules_read_at": format_time(read_at),
    }


def test_a_stored_exception_never_changes(release: Release, owner: psycopg.Connection[Any]) -> None:
    assert release.give(exception=list(RED))[0] == 200
    for statement in ("UPDATE hub.release_exception SET number = 1", "DELETE FROM hub.release_exception"):
        with pytest.raises(psycopg.Error):
            owner.execute(statement)


def test_a_repeated_approval_stores_and_audits_its_exception_once(release: Release) -> None:
    signature = release.keys[0].approve(release.text)
    for _ in range(2):
        assert release.give(exception=list(RED), signature=signature)[0] == 200
    assert len(release.stored()) == 1
    assert len(audit_rows(release.checkpoints.outbox.desk, exception.AUDIT)) == 1


@pytest.mark.parametrize(
    "names",
    [
        [RED[0]],
        [RED[0], RED[0]],
        ["platform / UNIT", RED[1]],
    ],
    ids=["one missing", "one twice", "another spelling"],
)
def test_a_wrong_list_is_refused(release: Release, names: list[str]) -> None:
    assert release.reason(release.give(exception=names)) == exception.MISMATCH


def test_a_check_that_passed_since_the_page_was_read_is_not_stored(release: Release) -> None:
    status, body = release.give(exception=[*RED, "platform / lint"])
    assert status == 200, body
    assert [item["name"] for item in release.stored()[0][4]] == list(RED)


# --- who may except, and what GitHub lets through ---


def _denied(release: Release) -> str:
    """The reason why the person may not except, the same on the page, where nothing is offered, and at the route."""
    status, body = release.give(exception=list(RED))
    assert release.stored() == []
    assert release.checkpoints.outbox.desk.rows("SELECT 1 FROM hub.release_approval") == []
    reason = str(body["detail"]["reason"])
    assert status == (403 if reason == exception.NOT_ADMIN else 409), body
    page = release.page()
    assert (page["lock"], page["exception"]["reason"]) == ("checks_red", reason)
    return reason


def test_only_an_admin_of_the_organization_gives_an_exception(release: Release) -> None:
    """Red without the change: the grant alone was enough. A person who is an admin on GitHub alone is a member here:
    the hub reads no role of GitHub."""
    assert release.page()["exception"] == {"reason": None, "checks": []}
    org_role(release.checkpoints, release.writer.id, "member")
    assert _denied(release) == exception.NOT_ADMIN


def test_no_other_role_of_the_platform_stands_for_the_admin(release: Release) -> None:
    """A merge manager who is a platform operator, but no admin of the organization."""
    writer = release.writer.id
    manage(release.checkpoints, writer)
    release.checkpoints.outbox.desk.execute(
        "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'operator', 1)", writer
    )
    org_role(release.checkpoints, writer, "member")
    assert _denied(release) == exception.NOT_ADMIN


def test_a_member_approves_a_green_release(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    org_role(checkpoints, release.writer.id, "member")
    _green(checkpoints)
    assert release.give()[0] == 200


@pytest.mark.parametrize("name", ["unit", "release gate"])
def test_a_check_github_requires_takes_no_exception(release: Release, name: str) -> None:
    overview_row(release.checkpoints, required=(name, "lint"))
    assert _denied(release) == exception.REQUIRED
    shown = {"unit": RED[0], "release gate": RED[1]}[name]
    assert release.give(exception=list(RED))[1]["detail"]["checks"] == [shown]
    assert release.page()["exception"]["checks"] == [shown]


def test_a_required_check_that_never_ran_on_the_head_is_named(release: Release) -> None:
    overview_row(release.checkpoints, required=("sealed",))
    names = [*RED, "sealed"]
    status, body = release.give(exception=names)
    assert (status, body["detail"]) == (409, {"reason": exception.REQUIRED, "checks": ["sealed"]})
    assert {item["name"]: item["state"] for item in release.page()["checks"]}["sealed"] == "missing"


def test_a_required_check_that_passed_or_was_skipped_holds_nothing(release: Release) -> None:
    """GitHub takes a skipped required check as passed."""
    check(release.checkpoints, "docs", "skipped", id=9)
    overview_row(release.checkpoints, required=("lint", "docs"))
    status, body = release.give(exception=[*RED, "platform / docs"])
    assert status == 200, body


@pytest.mark.parametrize("unread", ["never", "stale"])
def test_without_a_fresh_read_of_githubs_rules_there_is_no_exception(release: Release, unread: str) -> None:
    old = release.checkpoints.outbox.hub.clock() - release_facts.MAX_AGE - timedelta(seconds=1)
    release.checkpoints.outbox.desk.execute(
        "UPDATE hub.release_overview SET rules_read_at = %s, required = %s::text[]",
        None if unread == "never" else old,
        None if unread == "never" else [],
    )
    assert _denied(release) == exception.RULES_UNREAD


@pytest.mark.parametrize(
    "names",
    [[], [""], ["x"] * 51, {RED[0]: "passed"}],
    ids=["empty", "no name", "too many", "a state nobody excepts"],
)
def test_a_list_out_of_form_is_refused(release: Release, names: Mapping[str, str] | Sequence[str]) -> None:
    status, body = release.give(exception=names, extensions=NOT_CONTRACT)
    assert (status, body["error"]) == (400, "request_invalid")
    assert release.stored() == []


def test_an_exception_without_a_verified_passkey_stores_nothing(release: Release) -> None:
    foreign = Authenticator(release.keys[0].rp, "https://elsewhere.example")
    foreign.key, foreign.point, foreign.credential = (
        release.keys[0].key,
        release.keys[0].point,
        release.keys[0].credential,
    )
    status, body = release.give(exception=list(RED), signature=foreign.approve(release.text))
    assert (status, body["error"]) == (401, "signature_invalid")
    assert release.stored() == []
    assert audit_rows(release.checkpoints.outbox.desk, exception.AUDIT) == []


def test_no_session_and_no_agent_gives_an_exception(release: Release) -> None:
    writer = release.writer.id
    for client in (session_client(release.checkpoints, writer), local_client(release.checkpoints, writer)):
        status, _body = release.give(exception=list(RED), actor=client)
        assert status in (401, 403)
    assert release.stored() == []


def test_an_exception_holds_for_its_head_alone(release: Release) -> None:
    """A new head voids the proposal and its exception: the old text is refused for the new head, whose facts and
    overview are read already."""
    checkpoints = release.checkpoints
    release_pull(checkpoints, head=OTHER)
    facts(checkpoints, head=OTHER, parents=(BASE, OTHER))
    pull_facts(checkpoints, head=OTHER, gate="failure", checks="failure", red_checks=True)
    overview_row(checkpoints, head=OTHER)
    assert release.reason(release.give(exception=list(RED))) in ("stale_head", "request_void")


def test_checks_that_turned_green_need_no_exception(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    _green(checkpoints)
    status, body = release.give(exception=list(RED))
    assert status == 200, body
    assert release.stored() == []
    assert audit_rows(checkpoints.outbox.desk, exception.AUDIT) == []


def test_a_running_check_is_excepted_by_its_name(release: Release) -> None:
    """Red without the change: `checks_running`, stricter than GitHub."""
    check(release.checkpoints, "e2e", None, status="in_progress", id=9)
    assert release.page()["open"] == [*RED, "platform / e2e"]
    assert release.reason(release.give()) == "checks_running"
    assert release.reason(release.give(exception=list(RED))) == exception.MISMATCH
    status, body = release.give(exception=[*RED, "platform / e2e"])
    assert status == 200, body
    assert release.stored()[0][4][-1] == {"name": "platform / e2e", "state": "running"}


def test_a_missing_check_is_excepted_by_its_name(release: Release, owner: psycopg.Connection[Any]) -> None:
    """Red without the change: `checks_missing`, stricter than GitHub. The release gate and a check of the trusted
    lifecycle never ran, and a workflow of it still runs."""
    checkpoints = release.checkpoints
    owner.execute("DELETE FROM hub.core_check WHERE name = 'release gate'")
    pull_facts(checkpoints, gate="missing", checks="failure", red_checks=True)
    assert release.page()["checks_state"] == "missing"
    assert release.reason(release.give()) == "checks_missing"
    lifecycle = {"missing": ["browser", "lint"], "running": [".github/workflows/e2e.yml"], "read": True}
    pull_facts(checkpoints, lifecycle=lifecycle, gate="missing", checks="failure", red_checks=True, light_missing=True)
    states = {item["name"]: item["state"] for item in release.page()["checks"]}
    assert states == {
        "platform / unit": "failed",
        "browser": "missing",
        "release gate": "missing",
        ".github/workflows/e2e.yml": "running",
        "platform / lint": "passed",  # it ran since the facts were built
    }
    names = [name for name, state in states.items() if state != "passed"]
    assert release.reason(release.give(exception=names[:-1])) == exception.MISMATCH
    status, body = release.give(exception=names)
    assert status == 200, body
    assert {item["name"]: item["state"] for item in release.stored()[0][4]} == {name: states[name] for name in names}


@pytest.mark.parametrize(
    "change",
    [
        {"lifecycle": {"missing": [], "running": [], "read": False}},
        {"light_missing": True},
        {"gate": "pending"},
        {"gate": "missing"},
    ],
    ids=["workflow runs unread", "a workflow without a name", "a wait nobody shows", "a gap nobody shows"],
)
def test_what_the_hub_cannot_name_takes_no_exception(release: Release, change: dict[str, Any]) -> None:
    pull_facts(release.checkpoints, **{**RED_FACTS, **change})
    page = release.page()
    assert (page["checks_state"], page["open"], page["exception"]) == ("unclear", [], None)
    assert release.reason(release.give(exception=list(RED))) == "checks_unclear"


def test_another_blocker_is_never_excepted(release: Release) -> None:
    for change, reason in (
        ({"changes_requested": True}, "changes_requested"),
        ({"draft": True}, "draft"),
        ({"migrations": "failure"}, "migrations"),
        ({"github": (False, "dirty")}, "not_mergeable"),
    ):
        pull_facts(release.checkpoints, **RED_FACTS, **change)
        assert release.reason(release.give(exception=list(RED))) == reason
        assert release.page()["exception"] is None


def test_unread_checks_take_no_exception(release: Release) -> None:
    release.checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET checks_read = false")
    assert release.reason(release.give(exception=list(RED))) == "checks_unread"


def test_red_facts_without_a_named_check_are_unclear(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    check(checkpoints, "unit", "success")
    check(checkpoints, "release gate", "success", kind="status", workflow="", status="success")
    assert release.reason(release.give(exception=list(RED))) == "checks_unclear"


@pytest.mark.parametrize(("red", "state"), [(True, "unclear"), (False, "red")])
def test_a_skipped_check_explains_no_red_one(checkpoints: Checkpoints, red: bool, state: str) -> None:
    """`red_checks` counts no skipped check: some check of the head failed that the hub cannot name. Red without the
    change: the exception named the skipped check, and the failed one was merged unseen."""
    release = Release(checkpoints)
    _green(checkpoints)
    check(checkpoints, "docs", "skipped", id=9)
    pull_facts(checkpoints, checks="failure", red_checks=red)
    page = release.page()
    assert (page["checks_state"], page["lock"]) == (state, f"checks_{state}")
    assert page["open"] == ([] if red else ["platform / docs"])
    if red:
        assert release.reason(release.give(exception={"platform / docs": "skipped"})) == "checks_unclear"
    else:
        assert release.give(exception={"platform / docs": "skipped"})[0] == 200


def test_skipped_checks_neither_need_a_name_nor_count_toward_the_limit(release: Release) -> None:
    """GitHub takes them as passed. Red without the change: more than 50 of them allowed no exception."""
    for index in range(exception.MAX_OPEN + 1):
        check(release.checkpoints, f"part {index}", "skipped", id=100 + index)
    page = release.page()
    assert (page["checks_state"], page["open"]) == ("red", list(RED))
    release.order()
    assert [item["name"] for item in release.stored()[0][4]] == list(RED)
    keep(release.checkpoints)
    assert [row[0] for row in release.run()[1]] == ["merged"]


def test_an_exception_holds_when_only_skipped_checks_are_left_of_it(release: Release) -> None:
    """The excepted checks passed since, and the skipped one GitHub takes as passed was never named."""
    release.order()
    _green(release.checkpoints)
    check(release.checkpoints, "docs", "skipped", id=9)
    pull_facts(release.checkpoints, checks="failure")
    assert release.page()["open"] == ["platform / docs"]
    keep(release.checkpoints)
    assert [row[0] for row in release.run()[1]] == ["merged"]


def test_the_workgroups_own_constraints_are_never_excepted(release: Release) -> None:
    """Red without the change: the page offered the box, and the executor refused the order."""
    keep(release.checkpoints, protected_branches=["main"])
    page = release.page()
    assert (page["lock"], page["exception"]) == (constraints.PROTECTED, None)
    assert release.reason(release.give(exception=list(RED))) == constraints.PROTECTED
    # its criterion on the checks alone gives way to the exception, as at the executor
    keep(release.checkpoints, merge_criteria={"checks_green": True})
    assert (release.page()["lock"], release.page()["exception"]) == ("checks_red", {"reason": None, "checks": []})


def test_more_open_checks_than_one_exception_names_are_unclear(release: Release) -> None:
    for index in range(exception.MAX_OPEN):
        check(release.checkpoints, f"part {index}", "failure", id=100 + index)
    names = [RED[0], RED[1], *(f"platform / part {index}" for index in range(exception.MAX_OPEN - 2))]
    assert release.reason(release.give(exception=names)) == "checks_unclear"


# --- the executor ---


def test_a_green_release_a_person_ordered_passes_the_real_assessment(checkpoints: Checkpoints) -> None:
    """Red on the old state: `person` was no origin `release`, so the hub refused every approved release."""
    release = Release(checkpoints)
    _green(checkpoints)
    release.order(None)
    keep(checkpoints, merge_criteria={"checks_green": True})
    writer, rows = release.run()
    assert [(head, method) for _id, head, method in writer.calls] == [(HEAD, "merge")]
    assert [row[0] for row in rows] == ["merged"]


@pytest.mark.parametrize("green", [False, True], ids=["defaults", "the workgroup asks for green checks"])
def test_the_executor_merges_a_red_head_with_its_exception(release: Release, green: bool) -> None:
    release.order()
    keep(release.checkpoints, merge_criteria={"checks_green": green})
    writer, rows = release.run()
    assert [(head, method) for _id, head, method in writer.calls] == [(HEAD, "merge")]
    assert [row[0] for row in rows] == ["merged"]


def _refused(release: Release) -> tuple[str, list[str]]:
    keep(release.checkpoints)
    writer, [(state, reason, blockers)] = release.run()
    assert writer.calls == []
    assert state == "refused"
    return reason, list(blockers or [])


def test_a_further_red_check_voids_the_exception(release: Release) -> None:
    release.order()
    check(release.checkpoints, "e2e", "failure", id=9)
    pull_facts(release.checkpoints, **RED_FACTS)
    blockers = _refused(release)[1]
    assert blockers[0] == exception.MISMATCH  # the page says this one first
    assert "checks" in blockers


@pytest.mark.parametrize("change", ["unit", "sealed"])
def test_a_check_github_requires_since_voids_the_exception(release: Release, change: str) -> None:
    release.order()
    overview_row(release.checkpoints, required=(change,))
    assert _refused(release)[1][0] == exception.REQUIRED


def test_rules_that_no_longer_read_void_the_exception(release: Release) -> None:
    release.order()
    old = release.checkpoints.outbox.hub.clock() - release_facts.MAX_AGE - timedelta(seconds=1)
    release.checkpoints.outbox.desk.execute("UPDATE hub.release_overview SET rules_read_at = %s", old)
    assert _refused(release)[1][0] == exception.RULES_UNREAD


def test_an_approver_who_is_no_admin_any_more_voids_the_exception(release: Release) -> None:
    release.order()
    org_role(release.checkpoints, release.writer.id, "member")
    assert _refused(release)[1][0] == exception.NOT_ADMIN


def test_the_exception_is_judged_again_right_before_the_write(
    release: Release, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The role is removed after the first judgement of the exception and before the write's own transaction."""
    release.order()
    judged: list[bool] = []
    first = executor._with_exception

    def then_removed(*args: Any) -> Assessment:
        found = first(*args)
        judged.append(found.passes)
        org_role(release.checkpoints, release.writer.id, "member")
        return found

    monkeypatch.setattr(executor, "_with_exception", then_removed)
    assert _refused(release)[1][0] == exception.NOT_ADMIN
    assert judged == [True]


def test_a_check_that_passed_between_the_two_looks_sends_the_release_back_to_the_queue(
    release: Release, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first look refuses for a check nobody excepted; it passes before the write's own transaction. Nothing holds
    the release then, so nothing refuses it and nothing is written on that look: the next claim merges it. Red without
    the change: `refused` with `assessment_failed`, although every check passed or was excepted."""
    release.order()
    keep(release.checkpoints)
    check(release.checkpoints, "e2e", "failure", id=9)
    judged: list[bool] = []
    first = executor._with_exception

    def then_passed(*args: Any) -> Assessment:
        found = first(*args)
        if not judged:
            check(release.checkpoints, "e2e", "success", id=9)
        judged.append(found.passes)
        return found

    monkeypatch.setattr(executor, "_with_exception", then_passed)
    writer, rows = release.run()
    assert (writer.calls, rows) == ([], [("queued", FACTS_PENDING, None)])
    assert owner.execute("SELECT attempts, claim_id FROM hub.merge_request").fetchone() == (0, None)
    release.checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    writer, rows = release.run()
    assert (len(writer.calls), [row[0] for row in rows], judged) == (1, ["merged"], [False, True])


def test_an_excepted_check_that_runs_again_stays_excepted(release: Release) -> None:
    """GitHub would let the merge through whether the check it does not require failed or runs."""
    release.order()
    check(release.checkpoints, "unit", None, status="in_progress")
    keep(release.checkpoints)
    assert [row[0] for row in release.run()[1]] == ["merged"]


def test_a_gate_the_setting_took_back_is_no_missing_check() -> None:
    """ADR-1153, amendment of 2026-12-28: the gate is owed by the setting alone, so the state `none` of the facts adds
    nothing, while a gate that did not pass, or whose state did not read, is missing without its status."""
    owed = {
        gate: [(item.name, item.state) for item in exception.completed([], [], HEAD, {}, gate=gate, required=())]
        for gate in ("success", "none", "missing", None)
    }
    missing = [("release gate", "missing")]
    assert owed == {"success": [], "none": [], "missing": missing, None: missing}


@pytest.mark.parametrize("gate", ["missing", "pending", "failure", None])
def test_a_check_only_a_ruleset_requires_names_no_missing_gate(gate: str | None) -> None:
    """Red before: with the gate taken back, a check of a ruleset that did not pass named a missing release gate that
    nobody asks for. Facts kept before the hub said whether the gate is asked for name it as before."""
    named = {
        asked: [
            item.name
            for item in exception.completed(
                [], [], HEAD, {KEY: {"release_gate": gate, **kept}}, gate=gate, required=("another gate",)
            )
        ]
        for asked, kept in ((False, {GATE_ASKED: False}), (True, {GATE_ASKED: True}), (None, {}))
    }
    assert named[False] == ["another gate"]
    assert sorted(named[True]) == sorted(named[None]) == ["another gate", "release gate"]


def _missing_gate(release: Release, owner: psycopg.Connection[Any]) -> None:
    """The release gate never ran, and `platform / e2e` runs."""
    owner.execute("DELETE FROM hub.core_check WHERE name = 'release gate'")
    check(release.checkpoints, "e2e", None, status="in_progress", id=9)
    pull_facts(release.checkpoints, gate="missing", checks="failure", red_checks=True)


@pytest.mark.parametrize("since", ["the running check failed", "the missing gate failed", "another gate failed"])
def test_a_check_that_got_worse_since_voids_the_exception(
    release: Release, owner: psycopg.Connection[Any], since: str
) -> None:
    """The person decided on a check that runs or never ran, not on one that failed. Red without the change: names
    alone were compared, so the later failure was merged."""
    _missing_gate(release, owner)
    release.order({"platform / unit": "failed", "release gate": "missing", "platform / e2e": "running"})
    if since == "the running check failed":
        check(release.checkpoints, "e2e", "failure", id=9)
    elif since == "the missing gate failed":
        check(release.checkpoints, "release gate", "failure", kind="status", workflow="", status="failure")
    else:
        check(release.checkpoints, "release gate", "failure", id=10)
    assert _refused(release)[1][0] == exception.MISMATCH


def test_a_missing_check_that_runs_since_stays_excepted(release: Release, owner: psycopg.Connection[Any]) -> None:
    """GitHub names a check that never ran by its context alone; its run has the workflow's name in front."""
    _missing_gate(release, owner)
    release.order({"platform / unit": "failed", "release gate": "missing", "platform / e2e": "running"})
    check(release.checkpoints, "release gate", None, status="in_progress", id=10)
    pull_facts(release.checkpoints, gate="pending", checks="failure", red_checks=True)  # the reader keeps both at once
    keep(release.checkpoints)
    assert [row[0] for row in release.run()[1]] == ["merged"]


def test_a_failed_name_covers_no_check_of_the_same_name_in_a_workflow(release: Release) -> None:
    """Red without the change: the excepted commit status `release gate` covered `platform / release gate` too."""
    release.order()
    check(release.checkpoints, "release gate", "failure", id=10)
    assert _refused(release)[1][0] == exception.MISMATCH


def test_a_check_the_person_saw_running_is_not_excepted_once_it_failed(release: Release) -> None:
    given = {RED[0]: "running", RED[1]: "failed"}
    assert release.reason(release.give(exception=given)) == exception.MISMATCH


@pytest.mark.parametrize("name", ["agent/hub", "agent/light-checks"])
def test_a_red_status_of_the_hub_is_named_when_github_requires_it(release: Release, name: str) -> None:
    """The hub's own status explains the head and is no check of it - unless GitHub requires it on `main`."""
    checkpoints = release.checkpoints
    _green(checkpoints)
    check(checkpoints, name, "failure", kind="status", workflow="", status="failure", id=11)
    pull_facts(checkpoints, github=(True, "unstable"))
    page = release.page()
    assert (page["open"], page["lock"]) == ([], None)
    overview_row(checkpoints, required=(name,))
    pull_facts(checkpoints, github=(True, "blocked"))
    page = release.page()
    assert (page["open"], page["lock"]) == ([name], "checks_red")
    assert page["exception"] == {"reason": exception.REQUIRED, "checks": [name]}
    status, body = release.give(exception=[name])
    assert (status, body["detail"]) == (409, {"reason": exception.REQUIRED, "checks": [name]})


def test_a_name_given_twice_counts_with_its_better_state() -> None:
    assert exception.confirmed([("a", "failed"), ("a", "running"), ("b", "missing"), ("b", "failed")]) == {
        "a": "running",
        "b": "missing",
    }


def test_a_further_blocker_is_refused_in_spite_of_the_exception(release: Release) -> None:
    release.order()
    pull_facts(release.checkpoints, **RED_FACTS, changes_requested=True)
    assert "changes_requested" in _refused(release)[1]


def test_a_conflict_since_the_approval_is_refused_in_spite_of_the_exception(release: Release) -> None:
    """GitHub's `unstable` alone is the open checks' own word (`red_checks` keeps it, as the reader does); red without
    the change: every head with a red check was `not_mergeable`, so no exception could ever be given."""
    release.order()
    pull_facts(release.checkpoints, **RED_FACTS, github=(False, "dirty"))
    # the excepted checks hold nothing (GitHub requires none of them): its other word on the merge is all that is named
    assert _refused(release) == ("assessment_failed", ["not_mergeable"])


def test_an_exception_whose_check_turned_green_still_holds_for_the_others(release: Release) -> None:
    release.order()
    check(release.checkpoints, "unit", "success")
    pull_facts(release.checkpoints, **RED_FACTS)
    keep(release.checkpoints)
    assert [row[0] for row in release.run()[1]] == ["merged"]


def test_the_executor_merges_with_missing_and_running_checks_excepted(
    release: Release, owner: psycopg.Connection[Any]
) -> None:
    checkpoints = release.checkpoints
    owner.execute("DELETE FROM hub.core_check WHERE name = 'release gate'")
    check(checkpoints, "e2e", None, status="queued", id=9)
    pull_facts(checkpoints, gate="missing", checks="failure", red_checks=True)
    release.order({"platform / unit": "failed", "release gate": "missing", "platform / e2e": "running"})
    keep(checkpoints)
    writer, rows = release.run()
    assert [(head, method) for _id, head, method in writer.calls] == [(HEAD, "merge")]
    assert [row[0] for row in rows] == ["merged"]


def test_a_release_without_an_exception_meets_the_workgroups_own_criterion_on_the_checks(release: Release) -> None:
    """The workgroup asks for green checks and counts a failed run that a newer one of its name replaced; the hub names
    no open check, so nothing is excepted. Red without the change: GitHub's `unstable` lifted that criterion as well."""
    checkpoints = release.checkpoints
    _green(checkpoints)
    pull_facts(checkpoints, github=(True, "unstable"))
    release.order(None)
    check(checkpoints, "unit", "failure", workflow="", id=1)
    assert (release.page()["open"], release.page()["lock"]) == ([], None)
    keep(checkpoints, merge_criteria={"checks_green": True})
    assert release.page()["lock"] == constraints.NOT_GREEN  # the page names it before a click as well
    writer, [(state, _reason, blockers)] = release.run()
    assert (writer.calls, state) == ([], "refused")
    assert constraints.NOT_GREEN in blockers


# --- the missing review beside the exception (section 7) ---


def _unreviewed(release: Release) -> None:
    """The red head without its approving review, as the reader builds its facts after the next step of the clock."""
    release.checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    pull_facts(release.checkpoints, **RED_FACTS, github=(True, "blocked"), approvals=0, hold=release_hold.REVIEW)


def test_an_exception_with_a_missing_review_waits_and_then_merges(release: Release) -> None:
    """Red without the change: the click was locked with `review_missing`, and the order was refused at once."""
    keep(release.checkpoints, merge_criteria={"github_approvals": 1})
    _unreviewed(release)
    page = release.page()
    assert (page["lock"], page["exception"]) == ("checks_red", {"reason": None, "checks": []})
    release.order()
    for _ in range(2):
        writer, rows = release.run()
        assert (writer.calls, rows) == ([], [("queued", REVIEW_PENDING, None)])
        _unreviewed(release)
    release.checkpoints.outbox.hub.clock.advance(executor.FACTS_RECHECK_SECONDS + 1)
    pull_facts(release.checkpoints, **RED_FACTS)  # the review counts, and GitHub names only the open checks
    writer, rows = release.run()
    assert [(head, method) for _id, head, method in writer.calls] == [(HEAD, "merge")]
    assert [row[0] for row in rows] == ["merged"]


SINCE: dict[str, Any] = {
    exception.NOT_ADMIN: lambda r: org_role(r.checkpoints, r.writer.id, "member"),
    exception.MISMATCH: lambda r: check(r.checkpoints, "e2e", "failure", id=9),
    exception.REQUIRED: lambda r: overview_row(r.checkpoints, required=("unit",)),
    "changes_requested": None,
}


@pytest.mark.parametrize("reason", SINCE)
def test_the_exception_is_judged_anew_while_the_release_waits_for_its_review(release: Release, reason: str) -> None:
    _unreviewed(release)
    release.order()
    keep(release.checkpoints)
    assert [row[:2] for row in release.run()[1]] == [("queued", REVIEW_PENDING)]
    _unreviewed(release)
    if SINCE[reason] is None:
        pull_facts(
            release.checkpoints,
            **RED_FACTS,
            github=(True, "blocked"),
            approvals=0,
            hold=release_hold.REVIEW,
            changes_requested=True,
        )
    else:
        SINCE[reason](release)
    writer, [(state, _reason, blockers)] = release.run()
    assert (writer.calls, state) == ([], "refused")
    assert reason in blockers


# --- approved again after a refusal (section 7) ---


def _further(release: Release) -> None:
    """The ordered release is refused for one more red check."""
    release.order()
    check(release.checkpoints, "e2e", "failure", id=9)
    pull_facts(release.checkpoints, **RED_FACTS)
    assert _refused(release)[0] == "assessment_failed"
    release.checkpoints.outbox.hub.clock.advance(1)


def test_a_release_refused_for_a_red_check_is_approved_again_with_its_own_exception(release: Release) -> None:
    """The same text and the same key. Red without the change: `key_used` until the text expired."""
    _further(release)
    for names in (None, list(RED)):  # the first approval's exception is none of this one
        status, body = release.give(exception=names)
        assert (status, body["detail"]["reason"]) == (409, "checks_red" if names is None else exception.MISMATCH)
    status, body = release.give(exception=[*RED, "platform / e2e"])
    assert (status, body["state"]) == (200, "ordered"), body
    assert [len(row[4]) for row in release.stored()] == [2, 3]
    writer, rows = release.run()
    assert [row[0] for row in rows] == ["refused", "merged"]
    assert len(writer.calls) == 1


def test_only_the_exception_of_the_newest_approval_counts(release: Release) -> None:
    _further(release)
    check(release.checkpoints, "e2e", "success", id=9)
    _green(release.checkpoints)
    release.order(None)  # the head is green: approved again without an exception
    assert len(release.stored()) == 1
    red_checks(release.checkpoints)  # the very checks the first approval excepted fail again
    writer, rows = release.run()
    assert (writer.calls, rows[-1][0]) == ([], "refused")
    assert "checks" in rows[-1][2]


def _pinned(release: Release, **changes: Any) -> Pinned:
    [(ident, attempts)] = release.checkpoints.outbox.desk.rows("SELECT id::text, attempts FROM hub.merge_request")
    values = {
        "id": ident,
        "repo": "dfxswiss/agent",
        "number": NUMBER,
        "base": "main",
        "head_sha": HEAD,
        "policy_version": engine.VERSION,
        "attempts": attempts,
        "origin": "release",
        "person": True,
        "org": str(release.checkpoints.outbox.desk.org),
        **changes,
    }
    return Pinned(**values)


def _judged(release: Release, pinned: Pinned, *blockers: str) -> Assessment:
    hub = release.checkpoints.outbox.hub
    refused = Assessment(False, "", engine.VERSION, None, (blockers[0],), blockers=blockers)
    with hub.pool.connection() as connection:
        return exception.excepted(connection, pinned, refused, hub.clock())


def _excepted(release: Release, pinned: Pinned, *blockers: str) -> bool:
    found = _judged(release, pinned, *blockers)
    assert found.passes or found.blockers == blockers
    return found.passes


def test_only_this_release_and_nothing_but_the_checks_is_excepted(release: Release) -> None:
    release.order()
    keep(release.checkpoints)
    assert _excepted(release, _pinned(release), "checks", "release_gate")
    assert _excepted(release, _pinned(release), constraints.NOT_GREEN, "checks")
    for change in (
        {"origin": "api"},
        {"origin": "merge_order"},
        {"base": "staging"},
        {"base": "develop"},
        {"repo": "dfxswiss/app"},
        {"head_sha": OTHER},
        {"number": NUMBER + 1},
        {"id": str(uuid7())},
        {"org": str(uuid7())},
    ):
        assert not _excepted(release, _pinned(release, **change), "checks"), change
    for blocker in ("changes_requested", "draft", "migrations", "person", constraints.DUTIES):
        assert not _excepted(release, _pinned(release), blocker, "checks"), blocker


@pytest.mark.usefixtures("two_keys")
def test_every_approval_of_a_release_excepts_the_same_checks(release: Release) -> None:
    """With a threshold of two keys: a later approval cannot except a check the first one did not."""
    status, body = release.give(exception=list(RED))
    assert (status, body["state"]) == (200, "open"), body
    check(release.checkpoints, "e2e", "failure", id=9)
    pull_facts(release.checkpoints, **RED_FACTS)
    status, body = release.give(1, exception=[*RED, "platform / e2e"])
    assert (status, body["detail"]) == (409, {"reason": exception.MISMATCH})
    assert len(release.stored()) == 1


def test_an_approval_without_the_exception_takes_it_away(release: Release) -> None:
    """Every approval of a release must name the same checks: a stored one without them leaves nothing excepted."""
    release.order()
    keep(release.checkpoints)
    assert _excepted(release, _pinned(release), "checks")
    desk = release.checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.release_approval (id, release_id, org_id, wg_id, person_id, credential_id, fingerprint,"
        " signature, at) SELECT %s, release_id, org_id, wg_id, person_id, credential_id,"
        " 'SHA256:' || repeat('Z', 43), signature, at FROM hub.release_approval LIMIT 1",
        uuid7(),
    )
    assert not _excepted(release, _pinned(release), "checks")


def test_old_facts_make_the_release_wait(release: Release) -> None:
    """Nothing can be judged on them: the request waits for the next build, as every request does."""
    release.order()
    keep(release.checkpoints)
    release.checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET built_at = %s", release.checkpoints.outbox.hub.clock() - timedelta(hours=2)
    )
    found = _judged(release, _pinned(release), "checks")
    assert (found.passes, found.reasons, found.blockers) == (False, (FACTS_PENDING,), ())


# --- the checks by name ---


def _row(name: str, conclusion: str | None, **row: Any) -> tuple[Any, ...]:
    values = {"sha": HEAD, "kind": "check_run", "workflow": "ci", "status": "completed", "id": 1, **row}
    return (values["sha"], values["kind"], values["workflow"], name, values["status"], conclusion, values["id"])


def test_the_checks_are_listed_by_name_with_their_worst_state() -> None:
    rows = [
        _row("a", "success"),
        _row("a", "failure", sha="c" * 40, id=2),  # the same check of GitHub's merge commit
        _row("b", "neutral"),
        _row("c", None, status="queued"),
        _row("d", "success", id=5),
        _row("d", "failure", id=4, workflow=""),  # an older run a newer one of its name replaced
        _row("legacy", "pending", kind="status", workflow="", status="pending"),
        _row("done", "success", kind="status", workflow="", status="success"),
        _row("bad", "error", kind="status", workflow="", status="error"),
        _row("suite", None, kind="check_suite"),
        _row("", "startup_failure", kind="check_suite", workflow="never started"),
        _row("", "failure", kind="check_suite", workflow="ci"),  # its failed job names it already
    ]
    assert [(item.name, item.state, item.run) for item in exception.listed(rows)] == [
        ("bad", "failed", None),
        ("ci / a", "failed", 2),
        ("never started", "failed", None),
        ("ci / c", "running", 1),
        ("legacy", "running", None),
        ("ci / b", "skipped", 1),
        ("ci / d", "passed", 5),
        ("done", "passed", None),
    ]


@pytest.mark.parametrize("workflow", ["", "ci"])
@pytest.mark.parametrize("doubted", [40, 41])
def test_a_run_whose_app_contradicts_itself_hides_no_failure_and_is_not_hidden(doubted: int, workflow: str) -> None:
    """Review 1 of #4560: of two runs of one name the page named the newer alone, so the failure of 40 had no name."""
    ended = {40: "failure", 41: "success"}
    flows = dict.fromkeys(ended, workflow) | {doubted: derive.apart(doubted)}
    rows = [_row("build", ended[ident], id=ident, workflow=flows[ident]) for ident in ended]
    names = {ident: exception.label(flows[ident], "build") for ident in ended}
    for order in (rows, rows[::-1]):
        assert [(item.name, item.state, item.run) for item in exception.listed(order)] == [
            (names[40], "failed", 40),
            (names[41], "passed", 41),
        ]
    alone = [row for row in rows if row[6] == doubted]
    assert [item.run for item in exception.listed(alone)] == [doubted]


IGNORED: dict[str, Any] = {"runs": [21], "suites": [31], "red_checks": False}
"""What the build keeps of a workflow the lifecycle ignores: its check run and its check suite; the rest is green."""


def _ignored_red(checkpoints: Checkpoints) -> None:
    """A failed run of an ignored workflow and its suite, which the hub keeps too; the fact `red_checks` counts the run
    and `checks` not."""
    scene_release(checkpoints)
    check(checkpoints, "cancel", "failure", workflow="canceller", id=21)
    check(checkpoints, "canceller", "failure", workflow="canceller", kind="check_suite", id=31)


def _page(checkpoints: Checkpoints) -> dict[str, Any]:
    asked = {"repo": "DFXswiss/agent", "number": NUMBER}
    url = f"/v1/workgroups/{checkpoints.scene.wg}/release-overview"
    status, body = error(checkpoints.scene.writer.browser.get(url, params=asked))
    assert status == 200, body
    return dict(body)


def test_a_red_run_of_an_ignored_workflow_holds_nothing_as_it_holds_no_merge(checkpoints: Checkpoints) -> None:
    """Red without the change: `checks_red` with checks the merge never asks for."""
    _ignored_red(checkpoints)
    pull_facts(checkpoints, red_checks=True, ignored=IGNORED)
    body = _page(checkpoints)
    assert (body["checks_state"], body["open"], body["checks"], body["lock"]) == ("green", [], [], None)


def test_an_ignored_run_never_hides_another_failure(checkpoints: Checkpoints) -> None:
    """Another red check stays red, and a red fact that is not the ignored one's stays without a name."""
    _ignored_red(checkpoints)
    check(checkpoints, "unit", "failure")
    red = {**IGNORED, "red_checks": True}
    pull_facts(checkpoints, checks="failure", red_checks=True, ignored=red)
    assert (_page(checkpoints)["checks_state"], _page(checkpoints)["open"]) == ("red", ["platform / unit"])
    check(checkpoints, "unit", "neutral")  # nothing failed that has a name, and the facts still say so
    assert _page(checkpoints)["lock"] == "checks_unclear"


def test_an_ignored_check_github_requires_still_counts(checkpoints: Checkpoints) -> None:
    """GitHub would refuse the merge for it, whatever the lifecycle ignores."""
    _ignored_red(checkpoints)
    overview_row(checkpoints, required=("cancel",))
    pull_facts(checkpoints, red_checks=True, ignored=IGNORED)
    body = _page(checkpoints)
    assert "canceller / cancel" in body["open"]
    assert body["lock"] == "checks_red"


def test_an_ignored_run_replaces_no_other_run_of_its_name() -> None:
    rows = [_row("a", "failure", id=4), _row("a", "success", id=5, workflow="")]
    assert [item.state for item in exception.listed(rows)] == ["passed"]  # a newer run without a workflow's name
    assert [item.state for item in exception.listed(rows, ignored={"runs": {5}})] == ["failed"]


def test_the_suite_of_an_ignored_workflow_names_no_failure() -> None:
    """Red without the change: with its runs left out, the suite of the workflow stood for a workflow that never
    started. The suite of every other workflow still does, and facts built before that name no suite."""
    suites = [_row(name, "failure", kind="check_suite", workflow=name, id=n) for name, n in (("a", 31), ("b", 32))]
    rows = [_row("cancel", "failure", workflow="a", id=21), *suites]
    assert [item.name for item in exception.listed(rows, ignored={"runs": {21}, "suites": {31}})] == ["b"]
    assert [item.name for item in exception.listed(suites, ignored={"runs": set(), "suites": {31}})] == ["b"]
    assert [item.name for item in exception.listed(rows, ignored={"runs": {21}})] == ["a", "b"]


DELETED: dict[str, Any] = {"runs": [], "suites": [], "red_checks": False, "skipped": [21]}
"""What the build keeps of a skipped run of a workflow the base deleted: its check run alone."""


@pytest.mark.parametrize(
    ("status", "run", "suite", "found"),
    [
        ("completed", "skipped", "skipped", []),
        ("completed", "skipped", "failure", [("canceller", "failed")]),
        ("completed", "failure", "failure", [("canceller / cancel", "failed")]),
        ("completed", "failure", "skipped", [("canceller / cancel", "failed")]),
        ("in_progress", None, None, [("canceller / cancel", "running")]),
    ],
    ids=["both skipped", "a failed suite", "both failed", "a failed run", "it runs again"],
)
def test_a_run_of_a_deleted_workflow_is_left_out_only_while_its_own_row_says_skipped(
    status: str, run: str | None, suite: str | None, found: list[tuple[str, str]]
) -> None:
    """The rows are synchronized apart from the facts, so the two may disagree. Before, the facts named the run and its
    suite like those of an ignored workflow, so all of these cases listed nothing."""
    rows = [
        _row("cancel", run, workflow="canceller", id=21, status=status),
        _row("canceller", suite, kind="check_suite", workflow="canceller", id=31, status=status),
    ]
    left = exception._ignored({"ignored_checks": DELETED})
    assert [(item.name, item.state) for item in exception.listed(rows, ignored=left)] == found


def test_a_skipped_run_of_a_deleted_workflow_github_requires_is_listed() -> None:
    rows = [_row("cancel", "skipped", workflow="canceller", id=21)]
    left = exception._ignored({"ignored_checks": DELETED})
    assert [item.state for item in exception.listed(rows, ("cancel",), left)] == ["skipped"]


@pytest.mark.parametrize(("suite", "state"), [("skipped", "green"), ("failure", "red")])
def test_a_failed_suite_of_a_deleted_workflow_holds_the_release(
    checkpoints: Checkpoints, suite: str, state: str
) -> None:
    scene_release(checkpoints)
    check(checkpoints, "cancel", "skipped", workflow="canceller", id=21)
    check(checkpoints, "canceller", suite, workflow="canceller", kind="check_suite", id=31)
    pull_facts(checkpoints, ignored=DELETED)
    assert _page(checkpoints)["checks_state"] == state


def test_many_checks_are_listed() -> None:
    """20,000 runs of 100 names on 200 commits. Before the change every run was compared with every other one, 400
    million steps, minutes instead of a fraction of a second; the time is printed and judged by no test (ADR-3753)."""
    rows = [_row(f"job {n % 100}", "failure", sha=f"{n // 100:040x}", id=n + 1) for n in range(20_000)]
    rows += [_row(f"job {n}", "success", sha=f"{199:040x}", id=30_000 + n) for n in range(100)]
    before = time.process_time()
    found = exception.listed(rows)
    print(f"listed 20,100 runs in {(time.process_time() - before) * 1000:.1f} ms of processor time")
    assert (len(found), {item.state for item in found}) == (100, {"failed"})
    last = [row for row in rows if row[0] == f"{199:040x}"]
    assert {item.state for item in exception.listed(last)} == {"passed"}  # the newer runs replaced the failed ones


def test_the_audited_names_fit_the_audit_in_parts() -> None:
    names = [f"workflow / check number {index}" for index in range(40)]
    texts = exception.audited(names)
    assert [name for text in texts for name in json.loads(text)] == names
    long = exception.audited(["ü" * 500, "short"])
    assert all(len(text) <= MAX_DETAIL_TEXT and text.isascii() for text in [*texts, *long])
    assert json.loads(long[0])[0].endswith("...")
    assert exception.audited([]) == []
