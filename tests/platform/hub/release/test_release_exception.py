"""U-HUB-release (ADR-1821 section 12): a release with red checks passes only with a person's deliberate exception that
names exactly the checks the hub holds as red for exactly the approved head, given with the verified passkey approval,
stored and audited in its transaction; the executor lets the checks pass for that release, head and names alone.

Red on the old state: the route knew no exception and took an approval of a red head, and the merge assessment refused
every release (`person`: an ordered release was no person's act for it)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import MAX_DETAIL_TEXT
from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy import constraints, engine
from agent_hub.merging import executor
from agent_hub.merging.policy import Assessment, Pinned
from agent_hub.release import exception, gate
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.merging.support import Writer, grant, local_client, session_client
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
    overview_row,
    pull_facts,
    red_checks,
    release_pull,
    release_text,
    scene_release,
)
from tests.platform.hub.tasks.support import audit_rows

OTHER = "1" * 40


class Release:
    """The release pull request with red checks, a person with a grant and two keys, and the device's proposal."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.checkpoints = checkpoints
        scene_release(checkpoints)
        red_checks(checkpoints)
        self.writer = checkpoints.scene.writer
        assert grant(checkpoints, self.writer.id, base="main", release=True)[0] == 200
        _mailbox, self.device = configure_mailbox(checkpoints)
        self.keys = [enroll(checkpoints, self.writer.id) for _ in range(2)]
        self.text = release_text(checkpoints.outbox.hub.clock())
        self.seq, self.signed = self.device.propose(self.text)

    def give(self, key: int = 0, exception: list[str] | None = None, **extra: Any) -> tuple[int, Any]:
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

    def order(self, names: tuple[str, ...] | None = RED) -> None:
        """Every approval the release needs, each with the exception `names`."""
        for index in range(2):
            status, body = self.give(index, None if names is None else list(names))
            assert status == 200, body
            if body["state"] == "ordered":
                return
        raise AssertionError(body)

    def reason(self, answer: tuple[int, Any]) -> str:
        assert answer[0] == 409, answer
        assert self.stored() == []
        return str(answer[1]["detail"]["reason"])

    def stored(self) -> list[tuple[Any, ...]]:
        return self.checkpoints.outbox.desk.rows(
            "SELECT a.person_id::text, e.person_id::text, e.number, e.head, e.checks FROM hub.release_exception e"
            " JOIN hub.release_approval a ON a.id = e.approval_id AND a.release_id = e.release_id ORDER BY e.at, e.id"
        )

    def run(self) -> tuple[Writer, list[tuple[Any, ...]]]:
        """One pass of the executor with the hub's own assessment and the workgroup's kept criteria."""
        hub, writer = self.checkpoints.outbox.hub, Writer()
        gate.relying(hub.config)
        assessor = engine.HubAssessor(
            hub.pool, hub.clock, criteria_on_hub=True, criteria=constraints.KeptCriteria(hub.clock)
        )
        executor.run_pass(hub.pool, hub.clock, assessor=assessor, writer=writer)
        rows = self.checkpoints.outbox.desk.rows("SELECT state, reason, blockers FROM hub.merge_request")
        return writer, rows


@pytest.fixture
def release(checkpoints: Checkpoints) -> Release:
    return Release(checkpoints)


def test_red_checks_take_no_approval_without_an_exception(release: Release) -> None:
    assert release.reason(release.give()) == "checks_red"
    assert release.checkpoints.outbox.desk.rows("SELECT 1 FROM hub.release_approval") == []


def test_the_exception_is_stored_and_audited_with_the_verified_approval(release: Release) -> None:
    status, body = release.give(exception=list(reversed(RED)))  # any order
    assert status == 200, body
    writer = release.writer.id
    assert release.stored() == [(writer, writer, NUMBER, HEAD, list(RED))]
    [row] = audit_rows(release.checkpoints.outbox.desk, exception.AUDIT)
    assert (row[0], str(row[1])) == ("user", writer)
    assert row[3] == {
        "pull": NUMBER,
        "head": HEAD,
        "count": 2,
        "checks": json.dumps(list(RED)),
        "part": 1,
        "parts": 1,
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
        [*RED, "platform / lint"],
        [RED[0], RED[0]],
        ["platform / UNIT", RED[1]],
    ],
    ids=["one missing", "a green one more", "one twice", "another spelling"],
)
def test_a_wrong_list_is_refused(release: Release, names: list[str]) -> None:
    assert release.reason(release.give(exception=names)) == exception.MISMATCH


@pytest.mark.parametrize("names", [[], [""], ["x"] * 51], ids=["empty", "no name", "too many"])
def test_a_list_out_of_form_is_refused(release: Release, names: list[str]) -> None:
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


def test_green_checks_take_no_exception(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    check(checkpoints, "unit", "success")
    check(checkpoints, "release gate", "success", kind="status", workflow="", status="success")
    pull_facts(checkpoints)
    assert release.reason(release.give(exception=list(RED))) == exception.MISMATCH
    assert release.give()[0] == 200
    assert release.stored() == []


def test_a_running_check_takes_no_exception(release: Release) -> None:
    check(release.checkpoints, "e2e", None, status="in_progress", id=9)
    assert release.reason(release.give(exception=list(RED))) == "checks_running"
    assert release.reason(release.give(exception=[*RED, "platform / e2e"])) == "checks_running"


def test_another_blocker_is_never_excepted(release: Release) -> None:
    red: dict[str, Any] = {"gate": "failure", "checks": "failure", "red_checks": True}
    for change, reason in (
        ({"changes_requested": True}, "changes_requested"),
        ({"draft": True}, "draft"),
        ({"migrations": "failure"}, "migrations"),
    ):
        pull_facts(release.checkpoints, **red, **change)
        assert release.reason(release.give(exception=list(RED))) == reason


def test_a_missing_gate_and_unread_checks_take_no_exception(release: Release) -> None:
    pull_facts(release.checkpoints, gate="missing", checks="failure", red_checks=True)
    assert release.reason(release.give(exception=list(RED))) == "checks_missing"
    release.checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET checks_read = false")
    assert release.reason(release.give(exception=list(RED))) == "checks_unread"


def test_red_facts_without_a_named_check_are_unclear(checkpoints: Checkpoints) -> None:
    release = Release(checkpoints)
    check(checkpoints, "unit", "success")
    check(checkpoints, "release gate", "success", kind="status", workflow="", status="success")
    assert release.reason(release.give(exception=list(RED))) == "checks_unclear"


def test_more_red_checks_than_one_exception_names_are_unclear(release: Release) -> None:
    for index in range(exception.MAX_RED):
        check(release.checkpoints, f"part {index}", "failure", id=100 + index)
    names = [RED[0], RED[1], *(f"platform / part {index}" for index in range(exception.MAX_RED - 2))]
    assert release.reason(release.give(exception=names)) == "checks_unclear"


# --- the executor ---


def test_a_green_release_two_people_ordered_passes_the_real_assessment(checkpoints: Checkpoints) -> None:
    """Red on the old state: `person` was no origin `release`, so the hub refused every approved release."""
    release = Release(checkpoints)
    check(checkpoints, "unit", "success")
    check(checkpoints, "release gate", "success", kind="status", workflow="", status="success")
    pull_facts(checkpoints)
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
    pull_facts(release.checkpoints, gate="failure", checks="failure", red_checks=True)
    assert "checks" in _refused(release)[1]


def test_a_check_that_runs_again_voids_the_exception(release: Release) -> None:
    release.order()
    check(release.checkpoints, "unit", None, status="in_progress")
    assert "checks" in _refused(release)[1]


def test_a_further_blocker_is_refused_in_spite_of_the_exception(release: Release) -> None:
    release.order()
    red: dict[str, Any] = {"gate": "failure", "checks": "failure", "red_checks": True}
    pull_facts(release.checkpoints, **red, changes_requested=True)
    assert "changes_requested" in _refused(release)[1]


def test_an_exception_whose_check_turned_green_still_holds_for_the_others(release: Release) -> None:
    release.order()
    check(release.checkpoints, "unit", "success")
    pull_facts(release.checkpoints, gate="failure", checks="failure", red_checks=True)
    keep(release.checkpoints)
    assert [row[0] for row in release.run()[1]] == ["merged"]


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


def _excepted(release: Release, pinned: Pinned, *blockers: str) -> bool:
    hub = release.checkpoints.outbox.hub
    refused = Assessment(False, "", engine.VERSION, None, (blockers[0],), blockers=blockers)
    with hub.pool.connection() as connection:
        found = exception.excepted(connection, pinned, refused, hub.clock())
    assert found.passes or found is refused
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


def test_old_facts_are_no_exception(release: Release) -> None:
    release.order()
    keep(release.checkpoints)
    release.checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET built_at = %s", release.checkpoints.outbox.hub.clock() - timedelta(hours=2)
    )
    assert not _excepted(release, _pinned(release), "checks")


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


def test_the_audited_names_fit_the_audit_in_parts() -> None:
    names = [f"workflow / check number {index}" for index in range(40)]
    texts = exception.audited(names)
    assert [name for text in texts for name in json.loads(text)] == names
    long = exception.audited(["ü" * 500, "short"])
    assert all(len(text) <= MAX_DETAIL_TEXT and text.isascii() for text in [*texts, *long])
    assert json.loads(long[0])[0].endswith("...")
    assert exception.audited([]) == []
