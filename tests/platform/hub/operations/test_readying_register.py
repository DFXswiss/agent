"""U-HUB-operations (WP-29b of ADR-1932, ADR-1939): check H3e of `POST /v1/device/operations` - the hub decides Ready
of a `github.update_pull_request` from its own facts and records its own `ready` intent of the mode `hub`; the device
writes nothing. The hub's facts of the head are the assessor's (`prflow.facts.FactsAssessor`, its own tests), replaced
here by a fixed assessment; links, the reader's rows, the intent and the answers are the real ones."""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import UTC, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import hubdecide, hubfacts
from agent_hub.automerge.rules.policy import GATE_WORK_MINIMUM
from agent_hub.device import runner_version
from agent_hub.operations import readying
from agent_hub.prflow import live, plan
from agent_hub.prflow import ready as ready_job
from agent_hub.prflow import store as pull_store
from agent_hub.prflow.plan import Assessment
from agent_hub.pulls.told import TOLD
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops, tag
from tests.platform.hub.orgs.support import new_id

TYPE = "github.update_pull_request"
REPO = "invented-org/invented-core"
HEAD = "a" * 40
LINKED = tag("pull-7")
CLEAN = Assessment(
    head_sha=HEAD, review1="clean", review2="clean", light="pending", ready_allowed=False, merge_allowed=False
)


class Fixed:
    """The hub's facts of the head, fixed: `assessment` for exactly the pull request's head, or none."""

    found: Assessment | None = CLEAN

    def assess(self, connection: Any, pull: Any) -> Assessment | None:
        return None if self.found is None else dataclasses.replace(self.found, head_sha=pull.view.head_sha)


class EveryOrg(live.OrgWriters):
    """A writer of the coordinator role for every organization (`on`), or for none."""

    def __init__(self, on: bool) -> None:
        super().__init__()
        self.on = on

    def writer_of(self, org: UUID | None) -> live.Writer | None:
        return live.GitHubWriter(lambda *_: (200, {}), {}) if self.on and org is not None else None

    def available(self) -> bool:
        return self.on


def set_writer(on: bool) -> None:
    """The hub has a writer of the coordinator role for every organization, or for none (`readying.writes_for`)."""
    live.WRITER[0] = EveryOrg(on)


@pytest.fixture
def facts(monkeypatch: pytest.MonkeyPatch) -> Any:
    Fixed.found = CLEAN
    monkeypatch.setattr(readying, "FactsAssessor", Fixed)
    monkeypatch.setattr(live, "WRITER", [EveryOrg(True)])  # the coordinator role's writer of every organization
    return Fixed


def seed(
    ops: Ops, task: str | None, session: str | None = None, *, draft: bool = True, head: str = HEAD, value: str = LINKED
) -> UUID:
    """A coordinated repository with pull request #7 at `head`, tied by the hub's own records to `task` and to the tag
    `value` (`hub.core_pull_task` and the involvement of `session` with that tag, `hub.pr_involvement`), none for `task`
    None."""
    repo = new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private, coordinated)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false, true)",
        repo,
        ops.desk.org,
        REPO,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
        " 'Invented change', 'dev-one', %s, 'open', 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        new_id(),
        ops.desk.org,
        repo,
        draft,
        head,
    )
    if task is not None:
        tie = new_id()
        ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role,"
            " source, at) VALUES (%s, %s, %s, 7, %s, %s, %s, 'created', 'operation', now())",
            tie,
            ops.desk.org,
            repo,
            task,
            session,
            new_id(),
        )
        ops.desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, now(), now())",
            tie,
            ops.desk.wg,
            value,
            task,
            session,
            "A" * 379,
        )
    return UUID(str(repo))


def link(ops: Ops, task: str, session: str, value: str = LINKED) -> None:
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        ops.scene.sessions[session][1],
        value,
        task,
        session,
    )


def target(value: str = LINKED, head: str = HEAD) -> dict[str, Any]:
    return {"wanted": True, "repo": REPO, "number": 7, "head_sha": head, "pull": {"epoch": 1, "tag": value}}


def intents(ops: Ops) -> list[tuple[Any, ...]]:
    return list(ops.desk.rows("SELECT kind, mode, head_sha, detail->>'origin' FROM hub.core_pull_intent"))


def test_a_ready_the_hubs_facts_allow_is_accepted_and_written_by_the_hub(ops: Ops, facts: Any) -> None:
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    found = ops.request(session, TYPE, ready_target=target())
    answer = ops.register(found).json()
    assert answer == {"state": "accepted", "ready_target": {"accepted": True}}
    assert intents(ops) == [("ready", "hub", HEAD, "session")]
    # a repetition answers the same and records nothing more
    assert ops.register(found).json() == {**answer, "replayed": True}
    assert len(intents(ops)) == 1


def test_an_accepted_ready_begins_its_facts_and_its_write_after_the_commit(
    ops: Ops, facts: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5550: both jobs are woken, once the order can be read, and a repetition wakes nothing."""
    TOLD.clear()
    woken: list[tuple[str, int]] = []

    def wake(job: str) -> bool:
        woken.append((job, len(intents(ops))))
        return True

    monkeypatch.setattr(hubdecide, "wake", wake)
    task, session = ops.session()
    link(ops, task, session)
    repo = seed(ops, task, session)
    found = ops.request(session, TYPE, ready_target=target())
    assert ops.register(found).json()["state"] == "accepted"
    assert woken == [("pulls.ready", 1), ("prflow.ready", 1)]
    assert set(TOLD.known()) == {(repo, 7)}
    TOLD.clear()
    assert ops.register(found).json()["replayed"] is True
    assert len(woken) == 2
    assert TOLD.known() == {}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"found": None}, "facts_unavailable"),
        ({"found": dataclasses.replace(CLEAN, review1="missing")}, "review1_missing"),
        ({"found": dataclasses.replace(CLEAN, review2="defects")}, "review2_defects"),
        ({"found": dataclasses.replace(CLEAN, review2="missing")}, "review2_missing"),
        # a person's hold as ADR-1905 reads it (`ready_hold`)
        ({"found": dataclasses.replace(CLEAN, ready_hold="held")}, "draft_hold"),
        # a person's hold that did not read yet, or facts built before the fact, never pass (fail closed)
        ({"found": dataclasses.replace(CLEAN, ready_hold="unavailable")}, "facts_unavailable"),
        ({"found": dataclasses.replace(CLEAN, ready_hold=None)}, "facts_unavailable"),
        # the approval policy did not load: no Review 2 model was decided, so no Review 2 counts (develop's code)
        ({"found": dataclasses.replace(CLEAN, review2_model_read=False)}, "review_unreadable"),
        ({"found": dataclasses.replace(CLEAN, review2_model_read=None)}, "review_unreadable"),
    ],
)
def test_the_hubs_facts_refuse_with_their_reason(ops: Ops, facts: Any, change: dict[str, Any], reason: str) -> None:
    TOLD.clear()
    Fixed.found = change["found"]
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    found = ops.request(session, TYPE, ready_target=target())
    answer = ops.register(found).json()
    assert answer == {"state": "rejected", "error_code": "rights_denied", "ready_target": {"refused": reason}}
    assert intents(ops) == []
    assert TOLD.known() == {}  # a refusal causes no read of GitHub (KONZEPT E-93)
    # a repetition keeps the refusal; with facts that would pass now it says so, never accepts
    Fixed.found = CLEAN
    again = ops.register(found).json()
    assert (again["state"], again["ready_target"]) == ("rejected", {"refused": "replayed"})
    assert intents(ops) == []


def test_another_tasks_pull_request_is_refused(ops: Ops, facts: Any) -> None:
    """The pull request is another task's by the hub's records: `not_own`, whatever tag the runner names."""
    _task, session = ops.session()
    other_task, other_session = ops.session()
    seed(ops, other_task, other_session)
    refused = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert refused["ready_target"] == {"refused": "not_own"}
    assert intents(ops) == []


def test_a_head_the_pull_request_left_is_refused(ops: Ops, facts: Any) -> None:
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    moved = ops.register(ops.request(session, TYPE, ready_target=target(head="b" * 40))).json()
    assert moved["ready_target"] == {"refused": "stale_head"}
    assert intents(ops) == []


def test_without_the_hubs_writer_or_with_a_row_that_names_no_draft_nothing_is_accepted(ops: Ops, facts: Any) -> None:
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    set_writer(False)
    refused = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert refused["ready_target"] == {"refused": "hub_writer_unavailable"}
    set_writer(True)
    ops.desk.execute("UPDATE hub.core_pull SET draft = false")
    # the runner read a draft, the hub's row names none: nothing is decided on it, and nothing is answered accepted
    # without a recorded intent
    disagreed = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert disagreed == {
        "state": "rejected",
        "error_code": "rights_denied",
        "ready_target": {"refused": "facts_unavailable"},
    }
    assert intents(ops) == []


def announce(ops: Ops, *tokens: str) -> None:
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", list(tokens), ops.device.id)


@pytest.mark.parametrize("draft", [False, True])
def test_an_older_runner_without_the_feature_and_the_target_registers_as_before(
    ops: Ops, facts: Any, draft: bool
) -> None:
    """ADR-1932, ADR-1939: a hub release never needs a runner release. A runner of version `GATE_WORK_MINIMUM` or
    later (the fixture's device) without the raise file `ADR-1939.json` announces no `ready.hub` and names no
    `ready_target` - it still decides Ready with its own rule on the device, which takes the hub's Review 2 model - so
    its `github.update_pull_request` is accepted as before, never `runner_outdated`, whatever the pull request (a draft
    of the task's own link here, which the runner may take out of draft itself), and the hub records no Ready of its
    own for it."""
    announce(ops, "code.runner_outdated")
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session, draft=draft)
    body = ops.request(session, TYPE, ready_target=None)
    assert "ready_target" not in body
    answer = ops.register(body).json()
    assert answer == {"state": "accepted"}
    assert ops.operation(str(body["operation_id"]))[:2] == ("accepted", None)
    assert ops.register(body).json() == {**answer, "replayed": True}
    assert intents(ops) == []


def running(ops: Ops, version: int | None) -> None:
    """The runner version the device reported on its last connection (`hub.device.runner_version`; None: unknown)."""
    ops.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, ops.device.id)


@pytest.mark.parametrize("version", [GATE_WORK_MINIMUM - 1, None])
@pytest.mark.parametrize("knows", [True, False])
def test_a_runner_below_gate_work_is_refused_runner_outdated(
    ops: Ops, facts: Any, version: int | None, knows: bool
) -> None:
    """ADR-1932, amendment of 2026-12-22 point 3: a runner below `policy.GATE_WORK_MINIMUM` (version 6, whose own Ready
    rule takes the base's `review2_model`) or of an unknown version gets no gate work. Every
    `github.update_pull_request` of its sessions without `ready_target` is refused `runner_outdated` - also one that
    changes only a title or a text, because `draft` is sealed and the hub cannot tell them apart - and the hub records
    no Ready. A device that does not
    know the code reads its fallback of the type (`compat.fallback_for`: `params_invalid`); a repetition answers the
    same. Its VM work is untouched: `MINIMUM` stays 6."""
    assert runner_version.MINIMUM == 6
    announce(ops, *(["code.runner_outdated"] if knows else []))
    running(ops, version)
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    body = ops.request(session, TYPE, ready_target=None)
    answer = ops.register(body).json()
    assert answer == {"state": "rejected", "error_code": "runner_outdated" if knows else "params_invalid"}
    assert ops.operation(str(body["operation_id"]))[:2] == ("rejected", "runner_outdated")
    assert ops.register(body).json() == {**answer, "replayed": True}
    assert intents(ops) == []
    assert not runner_version.below(GATE_WORK_MINIMUM - 1)  # version 6 still meets the minimum of VM work


def test_a_local_rejection_is_not_decided_by_h3e(ops: Ops, facts: Any) -> None:
    """A registration the runner rejected itself (`local_check` `rejected`) names no target, so H3e decides nothing
    (`register._ready_decision`): also from a runner below `GATE_WORK_MINIMUM` it keeps the runner's own code, never
    `runner_outdated`, and the hub records no Ready."""
    announce(ops, "code.runner_outdated")
    running(ops, GATE_WORK_MINIMUM - 1)
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    body = ops.request(session, TYPE, local_check="rejected", error_code="rights_denied")
    assert "ready_target" not in body
    assert ops.register(body).json() == {"state": "rejected", "error_code": "rights_denied"}
    assert ops.operation(str(body["operation_id"]))[:2] == ("rejected", "rights_denied")
    assert intents(ops) == []


@pytest.mark.parametrize("version", [GATE_WORK_MINIMUM, 11])
def test_a_runner_from_gate_work_without_the_feature_registers_as_before(ops: Ops, facts: Any, version: int) -> None:
    """A runner of version 7 to 16 announces no `ready.hub` and names no `ready_target`; its own Ready rule takes the
    hub's Review 2 model (`review2_models`), so its update passes as before WP-29b and the hub records nothing."""
    announce(ops, "code.runner_outdated")
    running(ops, version)
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    assert ops.register(ops.request(session, TYPE, ready_target=None)).json() == {"state": "accepted"}
    assert intents(ops) == []


@pytest.mark.parametrize("version", [GATE_WORK_MINIMUM - 1, None, GATE_WORK_MINIMUM])
def test_a_device_with_the_feature_keeps_its_path_whatever_its_version(
    ops: Ops, facts: Any, version: int | None
) -> None:
    """A device that announced `ready.hub` is decided by H3e from the hub's facts, never by its reported version: its
    update without a target is `params_invalid`, one that wants nothing passes, and a Ready of its own draft is
    accepted and written by the hub."""
    announce(ops, "ready.hub", "code.runner_outdated")
    running(ops, version)
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    refused = ops.register(ops.request(session, TYPE, ready_target=None)).json()
    assert refused == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.register(ops.request(session, TYPE)).json() == {"state": "accepted"}
    accepted = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert accepted == {"state": "accepted", "ready_target": {"accepted": True}}
    assert intents(ops) == [("ready", "hub", HEAD, "session")]


def test_a_runner_with_the_feature_must_name_the_target(ops: Ops, facts: Any) -> None:
    """A runner that announced `ready.hub` decides and writes no Ready, so its update without `ready_target` is refused
    fail closed with the check's own `params_invalid` (also when it knows `runner_outdated`); with a target that wants
    nothing it passes."""
    announce(ops, "ready.hub", "code.runner_outdated")
    _task, session = ops.session()
    refused = ops.request(session, TYPE, ready_target=None)
    assert ops.register(refused).json() == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.register(ops.request(session, TYPE)).json() == {"state": "accepted"}
    assert intents(ops) == []


def test_the_pull_request_is_the_tasks_own_by_the_hubs_records(ops: Ops, facts: Any) -> None:
    """Review 2 of #1939: the pull request is the task's own by the hub's records (`readying.OWN`, as H3d), never by
    the runner's pairing: another pull request's number, or another repository, is refused."""
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session)
    foreign = {**target(), "number": 8}  # a pull request the task does not work on
    assert ops.register(ops.request(session, TYPE, ready_target=foreign)).json()["ready_target"] == {
        "refused": "not_own"
    }
    other = {**target(), "repo": "invented-org/elsewhere"}  # a repository the hub does not keep
    assert ops.register(ops.request(session, TYPE, ready_target=other)).json()["ready_target"] == {
        "refused": "not_coordinated"
    }
    assert intents(ops) == []
    assert ops.register(ops.request(session, TYPE, ready_target=target())).json()["ready_target"] == {"accepted": True}


def test_a_repository_named_as_github_writes_it_is_found(ops: Ops, facts: Any) -> None:
    """The runner names the repository as GitHub writes it (`DFXswiss/agent`), the hub keeps it in lower case (the
    CHECK of `hub.core_repo.full_name`): the Ready of the task's own pull request is accepted, never
    `not_coordinated`."""
    task, session = ops.session()
    link(ops, task, session)
    repo = seed(ops, task, session)
    ops.desk.execute("UPDATE hub.core_repo SET full_name = 'dfxswiss/agent' WHERE id = %s", repo)
    named = {**target(), "repo": "DFXswiss/agent"}
    answer = ops.register(ops.request(session, TYPE, ready_target=named)).json()
    assert answer == {"state": "accepted", "ready_target": {"accepted": True}}
    assert intents(ops) == [("ready", "hub", HEAD, "session")]
    # where the name enters the hub, it is lowered once: every statement compares the stored form by its index
    assert readying.ReadyFacts.model_validate(named).repo == "dfxswiss/agent"


def test_a_key_rotation_refuses_no_pull_request_linked_before(ops: Ops, facts: Any) -> None:
    """Review 2 of #1939: after a rotation of the workgroup key the runner tags the target under the new epoch, while
    the hub's links of the pull request keep the old one; H3e reads the task's pull request under every epoch (as H3d),
    so the Ready is accepted and the auto-merge state of the link tagged before is marked readied."""
    task, session = ops.session()
    link(ops, task, session)
    repo = seed(ops, task, session)  # linked and tied under epoch 1
    ops.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, refusals, updated_at)"
        " VALUES (%s, 1, %s, 'waiting', 0, now())",
        ops.desk.wg,
        LINKED,
    )
    rotated = {**target(), "pull": {"epoch": 2, "tag": tag("pull-7-epoch-2")}}
    assert ops.register(ops.request(session, TYPE, ready_target=rotated)).json()["ready_target"] == {"accepted": True}
    assert ops.desk.rows("SELECT readied FROM hub.auto_merge_state") == [(hubfacts.head_key(repo, 7, HEAD),)]


@pytest.mark.parametrize(
    ("actor", "reason"),
    [
        ({"id": 4242, "login": "agent-account"}, None),  # the session's own account set it back to draft
        ({"id": 77, "login": "other-account"}, "draft_hold"),  # a person's hold for another account's request
        (None, "draft_hold"),  # no account named: every person's event holds
    ],
)
def test_a_session_takes_its_own_pull_request_out_of_draft_again(
    ops: Ops, facts: Any, actor: dict[str, Any] | None, reason: str | None
) -> None:
    """ADR-1905 section 1, restored by Review 2 of #1939: the draft events of the account the operation acts as hold
    nothing; the runner names that account in `ready_target` (`actor`), and the hub reads the kept hold for it. The
    intent keeps the account for the job's revalidation."""
    Fixed.found = dataclasses.replace(CLEAN, ready_hold={"state": "held", "holder": 4242, "else": "none"})
    task, session = ops.session()
    seed(ops, task, session)
    named = target() if actor is None else {**target(), "actor": actor}
    answer = ops.register(ops.request(session, TYPE, ready_target=named)).json()
    if reason is None:
        assert answer["ready_target"] == {"accepted": True}
        assert ops.desk.rows("SELECT detail->>'actor' FROM hub.core_pull_intent") == [("4242",)]
    else:
        assert answer["ready_target"] == {"refused": reason}
        assert intents(ops) == []


def test_a_link_of_the_own_task_in_a_repository_the_hub_does_not_coordinate_is_not_coordinated(
    ops: Ops, facts: Any
) -> None:
    """Review 2 of #1939: the hub ties pull requests to tasks only in coordinated repositories, so a link of the own
    task in a repository it does not keep - unknown, or listed and not coordinated - has no tie and is refused
    `not_coordinated`, as the runner's sentence says; in a coordinated repository a missing tie stays `not_own`."""
    task, session = ops.session()
    untied = tag("pull-11")
    link(ops, task, session, untied)
    unknown = {**target(untied), "repo": "invented-org/never-listed"}
    assert ops.register(ops.request(session, TYPE, ready_target=unknown)).json()["ready_target"] == {
        "refused": "not_coordinated"
    }
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private, coordinated)"
        " VALUES (%s, %s, 'invented-org/listed-only', now(), 'ok', 60, false, false)",
        new_id(),
        ops.desk.org,
    )
    listed = {**target(untied), "repo": "Invented-Org/Listed-Only"}
    assert ops.register(ops.request(session, TYPE, ready_target=listed)).json()["ready_target"] == {
        "refused": "not_coordinated"
    }
    seed(ops, None)  # the coordinated repository, its pull request tied to no task
    assert ops.register(ops.request(session, TYPE, ready_target=target(untied))).json()["ready_target"] == {
        "refused": "not_own"
    }
    assert intents(ops) == []


def test_an_accepted_ready_marks_the_links_auto_merge_state(ops: Ops, facts: Any) -> None:
    """A session's accepted Ready marks the head `readied` in the link's auto-merge state, so a Ready that ends without
    the write is told and wanted again like auto-merge's own (Review 2 of #1939)."""
    task, session = ops.session()
    link(ops, task, session)
    repo = seed(ops, task, session)
    ops.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, refusals, updated_at)"
        " VALUES (%s, 1, %s, 'waiting', 0, now())",
        ops.desk.wg,
        LINKED,
    )
    assert ops.register(ops.request(session, TYPE, ready_target=target())).json()["ready_target"] == {"accepted": True}
    assert ops.desk.rows("SELECT readied FROM hub.auto_merge_state") == [(hubfacts.head_key(repo, 7, HEAD),)]


@pytest.mark.parametrize(
    ("runs", "age", "found"),
    [
        ([], timedelta(0), None),  # still waits
        ([], timedelta(hours=2), "expired"),  # never ran within the window
        (["claimed"], timedelta(hours=2), None),  # claimed just now, its write may still run (`CLAIM_WINDOW`)
        (["claimed", "done"], timedelta(0), None),
        (["stale"], timedelta(0), "stale"),
        (["claimed", "refused:github_403"], timedelta(0), "refused:github_403"),
        (["claimed", "failed"], timedelta(0), "failed"),
    ],
)
def test_a_ready_that_ended_without_the_write_is_found(
    ops: Ops, facts: Any, runs: list[str], age: timedelta, found: str | None
) -> None:
    """`readying.failed`: the newest hub Ready of the head and why it ended without the write (Review 2 of #1939)."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now - age) == readying.RECORDED
        key = connection.execute("SELECT org_id, key FROM hub.core_pull_intent").fetchone()
        assert key is not None
        for outcome in runs:
            connection.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
                (new_id(), key[0], key[1], outcome, now),
            )
        assert readying.failed(connection, repo, 7, HEAD, now) == found
        # a new attempt of auto-merge is a new intent of the same head (its attempt counts the ones before)
        assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now) == readying.RECORDED
        assert connection.execute("SELECT count(*) FROM hub.core_pull_intent").fetchone() == (2,)


@pytest.mark.parametrize(
    ("change", "outcome", "reason"),
    [
        ({}, readying.RECORDED, None),
        ({"found": dataclasses.replace(CLEAN, ready_hold="held")}, readying.HELD, "draft_hold"),
        ({"found": dataclasses.replace(CLEAN, ready_hold="unavailable")}, readying.NOT_NOW, "facts_unavailable"),
        ({"found": dataclasses.replace(CLEAN, review2_model_read=False)}, readying.NOT_NOW, "review_unreadable"),
        ({"found": None}, readying.NOT_NOW, "facts_unavailable"),
        ({"writer": False}, readying.NO_WRITER, "hub_writer_unavailable"),
        ({"draft": False}, readying.NOT_NOW, "no_draft"),
        ({"state": "closed"}, readying.NOT_NOW, "not_open"),
        ({"head_sha": "b" * 40}, readying.NOT_NOW, "stale_head"),
    ],
)
def test_auto_merges_ready_is_recorded_only_where_the_hubs_rule_allows_it(
    ops: Ops,
    facts: Any,
    caplog: pytest.LogCaptureFixture,
    *,
    change: dict[str, Any],
    outcome: str,
    reason: str | None,
) -> None:
    """`readying.ordered` (auto-merge's Ready): the same rule as H3e - a person's hold exactly `none` (`HELD` when one
    stands, so auto-merge tells the task), fresh facts, an open draft at the head - and `NO_WRITER` where the hub cannot
    write (auto-merge then keeps the order of an older runner). One that is not recorded names its reason in the log
    (ADR-3487)."""
    task, session = ops.session()
    repo = seed(ops, task, session, draft=change.get("draft", True))
    Fixed.found = change.get("found", CLEAN)
    if change.get("writer") is False:
        set_writer(False)
    with ops.hub.pool.connection() as connection:
        for name in change.keys() & {"state", "head_sha"}:
            connection.execute(f"UPDATE hub.core_pull SET {name} = %s", (change[name],))
        with caplog.at_level(logging.INFO, logger=readying.LOG.name):
            found = readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=ops.hub.clock())
    assert found == outcome
    assert intents(ops) == ([("ready", "hub", HEAD, "auto_merge")] if outcome == readying.RECORDED else [])
    logged = [record.getMessage() for record in caplog.records if record.name == readying.LOG.name]
    wanted = f"ready not recorded pull={repo}#7 head={HEAD} reason={reason}"
    assert logged == ([] if reason is None else [wanted])


def test_a_ready_that_is_not_recorded_is_logged_again_only_for_another_reason(
    ops: Ops, facts: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every report asks for the Ready again; at the bound the memory is emptied, which costs only a line again."""
    monkeypatch.setattr(readying, "_LOGGED", {})
    task, session = ops.session()
    repo = seed(ops, task, session)
    unread = dataclasses.replace(CLEAN, review2_model_read=False)
    with ops.hub.pool.connection() as connection, caplog.at_level(logging.INFO, logger=readying.LOG.name):

        def reasons(*asked: tuple[int, Assessment | None]) -> list[str]:
            caplog.clear()
            for number, found in asked:
                Fixed.found = found
                readying.ordered(connection, repo, number, HEAD, head_key="k" * 43, now=ops.hub.clock())
            lines = [record.getMessage() for record in caplog.records if record.name == readying.LOG.name]
            return [line.rpartition("reason=")[2] for line in lines]

        changed = ["facts_unavailable", "review_unreadable", "facts_unavailable"]
        assert reasons((7, None), (7, None), (7, unread), (7, None)) == changed
        assert reasons((8, None), (7, None), (8, None)) == ["not_open"]  # the hub keeps no pull request #8
        monkeypatch.setattr(readying, "LOGGED_MAX", 1)
        monkeypatch.setattr(readying, "_LOGGED", {})
        assert reasons((7, None), (8, None), (7, None)) == ["facts_unavailable", "not_open", "facts_unavailable"]


@pytest.mark.parametrize(
    ("claimed", "draft", "found"),
    [
        (timedelta(minutes=1), True, None),  # its write may still run
        (timedelta(minutes=11), True, readying.UNSETTLED),  # the hub stopped between the claim and the outcome
        (timedelta(minutes=11), False, None),  # the reader's row shows it written: settled by that row
    ],
)
def test_a_claim_without_an_outcome_counts_as_failed_after_the_claim_window(
    ops: Ops, facts: Any, claimed: timedelta, draft: bool, found: str | None
) -> None:
    """Review 2 of #1939: a claimed Ready whose outcome never came (the hub stopped between the claim and the write, or
    the transaction of the outcome failed) is not taken as carried out: after `CLAIM_WINDOW`, while the reader's row
    still shows the draft at that head, it counts as failed, so auto-merge tells the task and wants it again."""
    task, session = ops.session()
    repo = seed(ops, task, session, draft=draft)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.core_pull SET draft = true")  # recorded while it was a draft
        assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now - claimed) == readying.RECORDED
        connection.execute("UPDATE hub.core_pull SET draft = %s", (draft,))
        key = connection.execute("SELECT org_id, key FROM hub.core_pull_intent").fetchone()
        assert key is not None
        connection.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
            " VALUES (%s, %s, %s, 'claimed', %s)",
            (new_id(), key[0], key[1], now - claimed),
        )
        assert readying.failed(connection, repo, 7, HEAD, now) == found


@pytest.mark.parametrize(
    ("draft", "writer", "found"), [(True, True, readying.ORPHANED), (True, False, None), (False, True, None)]
)
def test_a_readied_head_without_any_hub_ready_is_wanted_again_where_the_hub_can_write(
    ops: Ops, facts: Any, draft: bool, writer: bool, found: str | None
) -> None:
    """Review 2 of #1939: no hub Ready of the head at all - an older hub's order a runner of WP-29b ignored, or a Ready
    the hub had no writer for - is `ORPHANED` while the reader's row shows the draft at that head and the hub can write
    for the organization now; auto-merge then wants it again."""
    task, session = ops.session()
    repo = seed(ops, task, session, draft=draft)
    set_writer(writer)
    with ops.hub.pool.connection() as connection:
        assert readying.failed(connection, repo, 7, HEAD, ops.hub.clock()) == found


def test_auto_merge_records_at_most_the_bound_of_hub_readies_per_head(ops: Ops, facts: Any) -> None:
    """Review 2 of #1939: as merges (`MAX_REFUSALS`), auto-merge records at most `MAX_ATTEMPTS` hub Ready intents of
    one head; a session's counts as well, and a new head starts afresh."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        for _ in range(readying.MAX_ATTEMPTS):
            assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now) == readying.RECORDED
        assert readying.attempts(connection, repo, 7, HEAD) == readying.MAX_ATTEMPTS
        assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now) == readying.EXHAUSTED
        assert readying.attempts(connection, repo, 7, HEAD) == readying.MAX_ATTEMPTS
        connection.execute("UPDATE hub.core_pull SET head_sha = %s", ("b" * 40,))
        assert readying.ordered(connection, repo, 7, "b" * 40, head_key="j" * 43, now=now) == readying.RECORDED


@pytest.mark.parametrize(
    "outcome",
    [
        "refused:unsent_timeout",
        "refused:limited_github_403",
        "refused:github_502",
        "refused:github_429",
        "refused:timeout",
        "refused:unreachable",
    ],
)
def test_a_ready_that_fails_in_passing_uses_up_no_attempt_and_waits_longer_each_time(
    ops: Ops, facts: Any, outcome: str
) -> None:
    """During an outage every Ready ends with a failure that passes by itself - it never left the hub, a rate limit, a
    server error, no answer. None of them counts for `MAX_ATTEMPTS`, each has a key of its own, and the next one is
    wanted only after `plan.unsent_wait`; an attempt GitHub refused counts as before (red before: only the unsent ones
    waited, three others within minutes used the head's attempts up)."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()

    def end(connection: Any, ended: str, at: Any) -> None:
        """The newest hub Ready ended with `ended`."""
        org, key = connection.execute(
            "SELECT org_id, key FROM hub.core_pull_intent ORDER BY recorded_at DESC, id DESC LIMIT 1"
        ).fetchone()
        for found in ("claimed", ended):
            connection.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
                (new_id(), org, key, found, at),
            )

    with ops.hub.pool.connection() as connection:
        outage = 2 * readying.MAX_ATTEMPTS
        for passed in range(1, outage + 1):
            assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now) == readying.RECORDED
            end(connection, outcome, now)
            wait = plan.unsent_wait(passed)
            assert readying.failed(connection, repo, 7, HEAD, now + wait - timedelta(seconds=1)) is None
            now += wait
            assert readying.failed(connection, repo, 7, HEAD, now) == outcome
            assert readying.attempts(connection, repo, 7, HEAD) == 0
        assert connection.execute("SELECT count(*) FROM hub.core_pull_intent").fetchone() == (outage,)
        for attempt in range(1, readying.MAX_ATTEMPTS + 1):
            assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now) == readying.RECORDED
            end(connection, "refused:github_403", now)
            assert readying.failed(connection, repo, 7, HEAD, now) == "refused:github_403"  # told at once
            assert readying.attempts(connection, repo, 7, HEAD) == attempt
            now += timedelta(seconds=1)
        assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now) == readying.EXHAUSTED


@pytest.mark.parametrize("written", ["older_done", "not_a_draft"])
def test_a_ready_that_happened_is_never_told_as_failed(ops: Ops, facts: Any, written: str) -> None:
    """Review 1 of #1939: `failed` looks past the newest hub Ready of the head - when an older one of the head was
    written (`done`) or the reader's row no longer shows a draft at that head (a person marked it ready meanwhile), a
    newer one that ended without the write is no failure, and the task is told nothing."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        for age in (timedelta(minutes=5), timedelta(0)):
            assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now - age) == readying.RECORDED
        keys = connection.execute("SELECT org_id, key FROM hub.core_pull_intent ORDER BY recorded_at").fetchall()
        outcomes = ["done", "stale"] if written == "older_done" else ["stale", "stale"]
        for (org, key), outcome in zip(keys, outcomes, strict=True):
            connection.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
                (new_id(), org, key, outcome, now),
            )
        if written == "not_a_draft":
            assert readying.failed(connection, repo, 7, HEAD, now) == "stale"  # still a draft: a real failure
            connection.execute("UPDATE hub.core_pull SET draft = false")
        assert readying.failed(connection, repo, 7, HEAD, now) is None


def test_a_target_that_is_not_the_tie_is_refused_before_any_fact_is_read(
    ops: Ops, facts: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1939: the plaintext is compared with the hub's tie right after the reader's row is read, so a
    mismatched target is `not_own` without the assessor running."""

    class Unasked:
        def assess(self, connection: Any, pull: Any) -> Assessment | None:
            raise AssertionError("the assessor ran for a target that is not the tie")

    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, session, draft=False)  # a reason `_reason` would answer otherwise (`facts_unavailable`)
    monkeypatch.setattr(readying, "FactsAssessor", Unasked)
    foreign = {**target(), "number": 8}
    assert ops.register(ops.request(session, TYPE, ready_target=foreign)).json()["ready_target"] == {
        "refused": "not_own"
    }


def test_the_record_of_a_decision_and_its_reason_without_a_row(ops: Ops, facts: Any) -> None:
    """`readying.record` records once per operation (a second call records nothing) and marks no link without the
    task; `_reason` without the reader's row is `not_coordinated`; a repetition the facts would pass now answers
    `replayed` (`replayed_reason`)."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    facts_of = readying.ReadyFacts.model_validate(target())
    now = ops.hub.clock()
    org, wg = UUID(ops.desk.org), UUID(ops.scene.sessions[session][1])
    with ops.hub.pool.connection() as connection:
        decided = readying.decide(connection, TYPE, facts_of, org=org, wg_id=wg, task_id=UUID(task))
        assert decided is not None
        assert decided.pull is not None
        operation = UUID(new_id())
        assert readying.record(connection, decided, operation, now)
        assert not readying.record(connection, decided, operation, now)  # the same operation: nothing new
        untied = dataclasses.replace(decided, task=None)
        assert readying.record(connection, untied, UUID(new_id()), now)
        assert readying._reason(connection, None, HEAD, None) == "not_coordinated"
        found = readying.replayed_reason(
            connection, TYPE, facts_of, ("rejected", readying.CODE), org=org, wg_id=wg, task_id=UUID(task)
        )
        assert found == readying.Decision(code=readying.CODE, reason=readying.REPLAYED)
        Fixed.found = dataclasses.replace(CLEAN, review1="missing")  # the facts refuse now: that reason stands
        stands = readying.replayed_reason(
            connection, TYPE, facts_of, ("rejected", readying.CODE), org=org, wg_id=wg, task_id=UUID(task)
        )
        assert stands is not None
        assert stands.reason == "review1_missing"
    assert len(intents(ops)) == 2
    assert repo is not None


def test_a_reader_row_of_another_organization_is_never_the_tasks(
    ops: Ops, facts: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_same` right after the reader's row (Review 1 of #1939): a row that names another organization than the task's
    is `not_own` before any fact is read."""
    task, session = ops.session()
    seed(ops, task, session)
    real = pull_store.read_pull

    def elsewhere(connection: Any, repo_id: UUID, number: int) -> Any:
        found = real(connection, repo_id, number)
        return None if found is None else dataclasses.replace(found, org_id=UUID(int=1))

    monkeypatch.setattr(pull_store, "read_pull", elsewhere)
    answer = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert answer["ready_target"] == {"refused": "not_own"}
    assert intents(ops) == []


@pytest.mark.parametrize(
    ("op_type", "change"),
    [
        ("github.comment", {}),  # another type names no target
        (TYPE, {"repo": None}),  # a target that wants Ready without the whole pull request
        (TYPE, {"wanted": False, "repo": REPO}),  # a target that wants nothing names nothing
    ],
)
def test_a_target_out_of_its_form_is_request_invalid(
    ops: Ops, facts: Any, op_type: str, change: dict[str, Any]
) -> None:
    """Review 1 of #1939: `ready_target` only on a checked `github.update_pull_request`, complete when it wants Ready
    and empty when it does not (`RegistrationRequest`, `/ready_target`); nothing is recorded."""
    task, session = ops.session()
    seed(ops, task, session)
    named = {key: value for key, value in {**target(), **change}.items() if value is not None}
    if named.get("wanted") is False:
        named = {"wanted": False, "repo": REPO}
    response = ops.register(ops.request(session, op_type, ready_target=named), extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"
    assert response.json()["detail"]["pointers"] == ["/ready_target"]
    assert intents(ops) == []


def test_auto_merges_ready_without_kept_facts_or_head_records_nothing(ops: Ops, facts: Any) -> None:
    """Review 1 of #1939: `automerge.store._readied` without the link's kept facts, or without the head in the clear,
    asks no Ready, forgets the wanted Ready and keeps the readied head of before."""
    from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

    with ops.hub.pool.connection() as connection:
        for kept, head in ((None, HEAD), ("kept", None)):
            before = automerge_store.State("waiting", readied="before")
            state = automerge_store.State("waiting", reason="draft", head_key="k" * 43, readied="k" * 43)
            decision = automerge_store.Decision(
                dataclasses.replace(state, head_sha=head), [("readied", None, "draft", None)]
            )
            decision.ready = "k" * 43
            facts_of = None if kept is None else hubfacts.Kept(UUID(int=1), 7, HEAD, {}, True, ())
            report = automerge_store.Prefetched({}, {})
            automerge_store._readied(
                connection, decision, before, facts_of, ops.hub.clock(), device=UUID(int=2), prefetched=report
            )
            assert cast(str | None, decision.ready) is None
            assert decision.events == []
            assert decision.state is not None
            assert decision.state.readied == "before"
    assert intents(ops) == []


def _change(ops: Ops, repo: UUID, kind: str, *, old: str, new: str, at: Any) -> None:
    ops.desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, 7, %s, %s, %s, %s, 'read')",
        new_id(),
        ops.desk.org,
        repo,
        at,
        kind,
        old,
        new,
    )


def READIED(repo: UUID) -> str:
    """The head key the link's state marks readied in these tests: `HEAD` (`hubfacts.head_key`)."""
    return hubfacts.head_key(repo, 7, HEAD)


READS: dict[str, tuple[tuple[str, int], ...]] = {
    "one_read": (("false", 30),),
    "delivered_after_the_head": (("false", 35),),
    "seen_before_the_head": (("false", 10),),
    "a_persons_ready_after_a_draft": (("false", 35), ("true", 60), ("false", 90)),
    "a_ready_after_the_claim": (("false", 30 + int(readying.CLAIM_WINDOW.total_seconds())),),
}
"""The reader's draft changes (to, seconds after the hub's run) of each case; the newer head comes at 30 s."""


@pytest.mark.parametrize("case", list(READS))
def test_a_ready_that_may_have_reached_a_newer_head_is_compensated_once(ops: Ops, facts: Any, case: str) -> None:
    """Review 1 of #1939 (ADR-1298: no unreviewed head may leave draft): `markPullRequestReadyForReview` takes no
    expected head. When the hub's Ready of `HEAD` may have written - a claim older than `CLAIM_WINDOW` the job has not
    closed yet (Review 1 of c8ead03: a Ready the job closed has its compensation recorded by the job, or none) - and
    the reader's row then shows a newer head out of draft without the reader ever having seen `HEAD` out of draft
    before the newer head - one read saw both, or the delivery of the Ready came right after the head's -, the hub
    records one `draft_hold` intent of the mode `hub` for the newer head (`readying.revert`), once. When the reader saw
    `HEAD` out of draft first, the newer head is a later push; when a draft change back to draft or a Ready later than
    the hub's claim followed the newer head (Review 1 of c1d150c), it is a person's or a session's Ready: nothing is
    recorded."""
    recorded = case in ("one_read", "delivered_after_the_head")
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    _readied(ops, repo, now, "claimed")
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    for to, seconds in READS[case]:
        old = "true" if to == "false" else "false"
        _change(ops, repo, "draft", old=old, new=to, at=now + timedelta(seconds=seconds))
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=30))
    later = now + readying.CLAIM_WINDOW + timedelta(seconds=30)  # the claim is stuck: it may have written
    found = readying.OPEN if recorded else readying.SETTLED  # recorded now, told only once it is written
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=later) == found
        assert (
            readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=later) == found
        )  # recorded once, answered alike
        assert (
            readying.revert(connection, repo, 7, HEAD, readied=READIED(repo), now=later) == readying.SETTLED
        )  # no Ready of another head
    reverts = [row for row in intents(ops) if row[0] == "draft_hold"]
    assert reverts == ([("draft_hold", "hub", newer, "revert")] if recorded else [])


@pytest.mark.parametrize("outcome", ["done", "failed", "refused:github_502"])
@pytest.mark.parametrize("case", ["one_read", "delivered_after_the_head"])
def test_a_ready_the_job_closed_without_a_compensation_is_settled(
    ops: Ops, facts: Any, case: str, outcome: str
) -> None:
    """Review 1 of c8ead03, defect 2: the job records in the outcome's transaction the compensation of every hub Ready
    GitHub answered with another head or none and of every unclear outcome (`prflow.ready._reverted`, Review 1 of
    3879e59). So a Ready of the marked head the job closed, whose compensation `REVERT_RECORDED` finds under neither
    key, was answered with exactly its own head: a push 20 s later, read together with the draft change, is the
    task's own and legitimate Ready - `SETTLED`, and no compensation is recorded for a pass to write."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    _readied(ops, repo, now, "claimed", outcome)
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    for to, seconds in READS[case]:
        _change(ops, repo, "draft", old="true", new=to, at=now + timedelta(seconds=seconds - 10))
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=20))
    later = now + timedelta(seconds=30)
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=later) == readying.SETTLED
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=later) == readying.SETTLED
    assert [row for row in intents(ops) if row[0] == "draft_hold"] == []


def _readied(ops: Ops, repo: UUID, now: Any, *outcomes: str) -> tuple[Any, Any]:
    """The hub's Ready of `HEAD` recorded with the run rows `outcomes` at `now` (`claimed`, then its outcome)."""
    with ops.hub.pool.connection() as connection:
        assert readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=now) == readying.RECORDED
        key = connection.execute("SELECT org_id, key FROM hub.core_pull_intent").fetchone()
        assert key is not None
        for outcome in outcomes:
            connection.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
                (new_id(), key[0], key[1], outcome, now),
            )
    return key[0], key[1]


class Counted:
    """A connection that counts its statements (`readying.Looks`: one per kind for a whole report)."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, statement: str, params: Any = None) -> Any:
        self.statements.append(statement)
        return self.connection.execute(statement, params)


def test_a_reports_looks_record_a_compensation_only_in_the_links_own_look(ops: Ops, facts: Any) -> None:
    """ADR-1191, #1939: a report reads the compensation looks of all its marked heads at once (`readying.Looks`) and
    records nothing ahead of a link's own look: a mark whose answer needs the reader's draft changes and a record (a
    claim the hub stopped after, the newer head out of draft) is looked at on its own when its link asks, recorded once,
    and the pull request's other looks are read again after that record (`Looks.forget`)."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    _readied(ops, repo, now, "claimed")
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    _change(ops, repo, "draft", old="true", new="false", at=now + timedelta(seconds=30))
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=30))
    later = now + readying.CLAIM_WINDOW + timedelta(seconds=30)  # the claim is stuck: it may have written
    raced, other = (repo, 7, newer, READIED(repo)), (repo, 7, HEAD, READIED(repo))
    looks = readying.Looks(marks=[raced, other])
    with ops.hub.pool.connection() as connection:
        counted = Counted(connection)
        found = readying.revert(counted, repo, 7, HEAD, readied=READIED(repo), now=later, looks=looks)  # type: ignore[arg-type]
        assert found == readying.SETTLED  # no Ready of another head than the reader's
        assert counted.statements == [readying.SHOWN, readying.READIED_BEFORE, readying.REVERT_RECORDED]
        assert [row for row in intents(ops) if row[0] == "draft_hold"] == []  # nothing recorded ahead of its look
        assert (
            readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=later, looks=looks) == readying.OPEN
        )
        assert (
            readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=later, looks=looks) == readying.OPEN
        )
        assert (
            readying.revert(connection, repo, 7, HEAD, readied=READIED(repo), now=later, looks=looks)
            == readying.SETTLED
        )
    assert [row for row in intents(ops) if row[0] == "draft_hold"] == [("draft_hold", "hub", newer, "revert")]


def test_a_reports_looks_read_the_failed_heads_and_their_attempts_once(ops: Ops, facts: Any) -> None:
    """ADR-1191, #1939: `readying.Looks` reads `failed` of every registered head and the attempts of those that failed
    with one statement per kind; a head the report did not register, or after `forget`, is read on its own."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    _readied(ops, repo, now, "claimed", "stale")
    looks = readying.Looks(heads=[(repo, 7, HEAD)])
    with ops.hub.pool.connection() as connection:
        counted = Counted(connection)
        assert readying.failed(counted, repo, 7, HEAD, now, looks=looks) == "stale"  # type: ignore[arg-type]
        assert readying.attempts(counted, repo, 7, HEAD, looks=looks) == 1  # type: ignore[arg-type]
        assert counted.statements == [readying.NEWEST, readying.SHOWN, readying.COUNTS]
        assert readying.failed(connection, repo, 7, "b" * 40, now, looks=looks) is None  # not registered
        assert readying.attempts(connection, repo, 7, "b" * 40, looks=looks) == 0
        looks.forget(repo, 8)  # another pull request: kept
        assert readying.failed(counted, repo, 7, HEAD, now, looks=looks) == "stale"  # type: ignore[arg-type]
        assert len(counted.statements) == 3
        looks.forget(repo, 7)
        assert readying.failed(connection, repo, 7, HEAD, now, looks=looks) == "stale"  # read again
        quiet = readying.Looks(heads=[(repo, 7, "b" * 40)])
        assert readying.failed(connection, repo, 7, "b" * 40, now, looks=quiet) is None  # nothing failed: no counts
        readying.Looks().forget(repo, 7)  # nothing read yet


def test_the_fallback_keeps_looking_while_the_reader_cannot_tell(ops: Ops, facts: Any) -> None:
    """Review 1 of 8340779, defect 1: the reader may process the push's delivery before the Ready's, so its row shows
    the newer head still a draft. `revert` answers `OPEN` then (auto-merge keeps its mark) while the compensation the
    job recorded for its Ready answered without the head has no outcome, also once the reader shows the head out of
    draft, and records none of its own (Review 1 of c8ead03); a Ready still in flight (claimed without an outcome) is
    `OPEN` as well, and a look older than `store.LIVE_WINDOW` ends `SETTLED`."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    _, readied_key = _readied(ops, repo, now, "claimed")
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = true", newer)
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=1))
    soon, late = now + timedelta(seconds=5), now + pull_store.LIVE_WINDOW + timedelta(seconds=10)
    with ops.hub.pool.connection() as connection:
        assert (
            readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=soon) == readying.OPEN
        )  # the write is in flight
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=late) == readying.SETTLED
    _readied_outcome(ops, "done", now + timedelta(seconds=2))
    _job_compensated(ops, repo, str(readied_key), now + timedelta(seconds=2))  # answered without the head
    with ops.hub.pool.connection() as connection:
        assert (
            readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=soon) == readying.OPEN
        )  # the reader shows the draft
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=late) == readying.SETTLED
    ops.desk.execute("UPDATE hub.core_pull SET draft = false")
    _change(ops, repo, "draft", old="true", new="false", at=now + timedelta(seconds=3))
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=soon) == readying.OPEN
    assert [row for row in intents(ops) if row[0] == "draft_hold"] == [("draft_hold", "hub", HEAD, "revert")]


def _readied_outcome(ops: Ops, outcome: str, at: Any) -> None:
    """The outcome row of the one hub Ready recorded (`_readied`)."""
    key = ops.desk.rows("SELECT org_id, key FROM hub.core_pull_intent WHERE kind = 'ready'")[0]
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
        new_id(),
        key[0],
        key[1],
        outcome,
        at,
    )


def _job_compensated(ops: Ops, repo: UUID, readied_key: str, at: Any) -> str:
    """The unclear compensation the job records in the outcome's transaction of a hub Ready of `HEAD` answered without
    the head, `failed` or `refused:github_5xx` (`prflow.ready._reverted` with `unsure`, Review 1 of 3879e59): one
    `draft_hold` intent of the mode `hub` for the readied head, keyed per Ready, without a run yet. Its key."""
    key, detail = ready_job.compensation(REPO, 7, HEAD, readied_key, unclear=True)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'draft_hold', %s, 'hub', %s, %s)",
        new_id(),
        ops.desk.org,
        repo,
        HEAD,
        key,
        json.dumps(detail),
        at,
    )
    return key


def _ready_of_head(ops: Ops, repo: UUID, key: str, at: Any, *runs: tuple[str, int]) -> None:
    """A hub Ready of `HEAD` with the key `key` recorded at `at`, with its run rows (outcome, seconds after `at`)."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'ready', %s, 'hub', '{}'::jsonb, %s)",
        new_id(),
        ops.desk.org,
        repo,
        HEAD,
        key,
        at,
    )
    for outcome, seconds in runs:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            new_id(),
            ops.desk.org,
            key,
            outcome,
            at + timedelta(seconds=seconds),
        )


def _compensation_of(ops: Ops, repo: UUID, ready_key: str, head: str, at: Any, *, unclear: bool) -> str:
    """The job's compensation of the hub Ready `ready_key` of `HEAD` for `head`, recorded at `at`; its key."""
    key, detail = ready_job.compensation(REPO, 7, HEAD, ready_key, unclear=unclear)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'draft_hold', %s, 'hub', %s, %s)",
        new_id(),
        ops.desk.org,
        repo,
        head,
        key,
        json.dumps(detail),
        at,
    )
    return key


@pytest.mark.parametrize("first", ["raced", "own_head"])
@pytest.mark.parametrize("second", ["claimed", "failed", "refused:github_502", "recorded"])
def test_a_later_ready_of_the_same_head_is_judged_on_its_own(ops: Ops, facts: Any, first: str, second: str) -> None:
    """Review 1 of 3a898eb: R1 of `HEAD` is settled - it raced to `NEXT1` and its compensation C1 was written, or GitHub
    answered it with `HEAD` itself - and a second Ready R2 of `HEAD` follows, recorded only, in flight, `failed` or
    `refused:github_5xx` (with the job's unclear compensation C2). The fallback judges R2, not R1: `OPEN` - never
    `REVERTED` from C1 or `SETTLED` from R1's own head - so auto-merge keeps its mark. Once R2 ends and C2 is written,
    it answers `REVERTED`, and no compensation of its own is recorded."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    r1, r2 = "1" * 64, "2" * 64
    _ready_of_head(ops, repo, r1, now, ("claimed", 0), ("done", 2))
    if first == "raced":
        c1 = _compensation_of(ops, repo, r1, "1" * 40, now + timedelta(seconds=2), unclear=False)
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'done', %s)",
            new_id(),
            ops.desk.org,
            c1,
            now + timedelta(seconds=20),
        )
    at = now + timedelta(seconds=60)  # the session brought HEAD back and asked Ready again
    runs = {"claimed": (("claimed", 1),), "recorded": ()}.get(second, (("claimed", 1), (second, 3)))
    _ready_of_head(ops, repo, r2, at, *runs)
    c2 = None
    if second in ("failed", "refused:github_502"):
        c2 = _compensation_of(ops, repo, r2, HEAD, at + timedelta(seconds=3), unclear=True)
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    _change(ops, repo, "head", old=HEAD, new=newer, at=at + timedelta(seconds=2))
    _change(ops, repo, "draft", old="true", new="false", at=at + timedelta(seconds=3))
    look = at + timedelta(seconds=10)
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=look) == readying.OPEN
    if c2 is None:  # R2 ends: written, GitHub answered the newer head, the job compensates it
        if second == "recorded":
            _readied_runs(ops, r2, ("claimed", at + timedelta(seconds=11)))
        _readied_runs(ops, r2, ("done", at + timedelta(seconds=12)))
        c2 = _compensation_of(ops, repo, r2, newer, at + timedelta(seconds=12), unclear=False)
    _readied_runs(ops, c2, ("done", at + timedelta(seconds=15)))  # C2 written back to draft
    later = at + timedelta(seconds=20)
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=later) == readying.REVERTED
    reverts = ops.desk.rows("SELECT key FROM hub.core_pull_intent WHERE kind = 'draft_hold' ORDER BY recorded_at")
    assert [row[0] for row in reverts][-1] == c2
    assert len(reverts) == (2 if first == "raced" else 1)  # the fallback recorded none of its own


class _Marked:
    """Auto-merge's link whose state marks `HEAD` readied while its current head is `newer`, looked at as
    `automerge.store._reverted` looks at it on each report: the mark stays while `revert` answers `OPEN` and is dropped
    on a conclusive answer, telling `ready_reverted` only for `REVERTED` (so a test counts the tells)."""

    def __init__(self, repo: UUID, newer: str) -> None:
        from agent_hub.automerge import store as automerge_store  # noqa: PLC0415

        self.store = automerge_store
        self.kept = hubfacts.Kept(repo, 7, newer, {}, True, ())
        self.state: Any = automerge_store.State(
            "waiting", reason="draft", head_key=hubfacts.head_key(repo, 7, newer), readied=READIED(repo)
        )
        self.state = dataclasses.replace(self.state, head_sha=newer)
        self.told: list[tuple[Any, ...]] = []

    def look(self, ops: Ops, now: Any) -> bool:
        """One report; whether the mark is still kept."""
        decision = self.store.Decision(self.state, [])
        with ops.hub.pool.connection() as connection:
            self.store._reverted(connection, decision, self.kept, now)
        self.state = decision.state
        self.told += decision.events
        return bool(self.state is not None and self.state.readied is not None)


class _Racing:
    """The coordinator role's writer of the job (`live.Writer`): every Ready is answered with `answered` (the race's
    newer head), every compensation written; it records each write."""

    def __init__(self, answered: str) -> None:
        self.answered = answered
        self.written: list[live.Write] = []

    def available(self) -> bool:
        return True

    def write(self, write: live.Write) -> str | None:
        self.written.append(write)
        return self.answered if write.kind == "ready" else None


def test_two_readies_of_the_head_in_flight_together_are_told_reverted_once_through_the_job(
    ops: Ops, facts: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of 07edfac and of 5b8c774, through the real job (`prflow.ready.run_pass`): auto-merge's Ready R1 and a
    session's Ready R2 of `HEAD`, recorded a second apart, are both carried out in one pass and both answered with the
    race's newer head, so the job records C1 and C2. The look stays `OPEN` while they wait; the next pass writes the
    newer head back once (C1 `done`, C2 `stale`: the pull request is a draft again after R2's write); the fallback then
    answers `REVERTED` and auto-merge tells `ready_reverted` exactly once."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    ops.desk.execute("UPDATE hub.core_pull SET node_id = 'PR_node' WHERE repo_id = %s", repo)
    now = ops.hub.clock()
    newer = "b" * 40
    r1, r2 = "1" * 64, "2" * 64
    _ready_of_head(ops, repo, r1, now)
    _ready_of_head(ops, repo, r2, now + timedelta(seconds=1))
    writer = _Racing(newer)
    orgs = live.OrgWriters({UUID(ops.desk.org): writer})
    monkeypatch.setattr(ready_job, "FactsAssessor", Fixed)
    ended = now + timedelta(seconds=3)
    assert ready_job.run_pass(ops.hub.pool, now + timedelta(seconds=1), orgs, lambda: ended) == {"done": 2}
    c1, c2 = (ready_job.compensation(REPO, 7, HEAD, key)[0] for key in (r1, r2))
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    _change(ops, repo, "head", old=HEAD, new=newer, at=ended + timedelta(seconds=2))
    _change(ops, repo, "draft", old="true", new="false", at=ended + timedelta(seconds=2))
    marked = _Marked(repo, newer)
    assert marked.look(ops, ended + timedelta(seconds=4))  # both compensations wait for their run
    hold = {"state": "none", "holder": None, "else": "none", "ready": {"by": "hub", "at": _github_time(ended)}}
    Fixed.found = dataclasses.replace(CLEAN, review2="missing", ready_hold=hold)  # the App's event of the race
    look = ended + timedelta(seconds=10)
    assert ready_job.run_pass(ops.hub.pool, look, orgs) == {"done": 1, "stale": 1}
    assert [(write.kind, write.head_sha) for write in writer.written if write.kind == "draft_hold"] == [
        ("draft_hold", newer)
    ]
    runs = dict(ops.desk.rows("SELECT key, outcome FROM hub.core_pull_intent_run WHERE outcome <> 'claimed'"))
    assert sorted(runs[key] for key in (c1, c2)) == ["done", "stale"]
    assert not marked.look(ops, look)  # told and dropped
    assert not marked.look(ops, look + timedelta(seconds=1))
    assert marked.told == [(marked.store.NOT_READY, None, marked.store.READY_REVERTED, None)]


def _github_time(at: Any) -> str:
    """A time as GitHub's REST timeline writes `created_at`: whole seconds, UTC, `Z`."""
    return str(at.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ"))


@pytest.mark.parametrize("second", ["failed", "refused:github_502"])
def test_two_readies_of_the_head_in_flight_together_are_told_reverted_once(ops: Ops, facts: Any, second: str) -> None:
    """Review 1 of 07edfac: auto-merge's Ready R1 and a session's Ready R2 of `HEAD` are recorded a second apart and
    are in flight together. R1 is answered with the race's newer head (the job's compensation C1); R2 ends `failed` or
    `refused:github_5xx` (the job's unclear compensation C2); C1 is written back to draft, and C2 then ends `stale`. R2
    was recorded before R1 was settled, so the two are judged together: the look stays `OPEN` until C2 ended and then
    answers `REVERTED` - never `SETTLED` from C2 - and auto-merge tells `ready_reverted` exactly once; the fallback
    records no compensation of its own. R2 answered with the newer head as well runs through the job
    (`..._through_the_job`, Review 1 of 5b8c774)."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    r1, r2 = "1" * 64, "2" * 64
    _ready_of_head(ops, repo, r1, now, ("claimed", 0))
    _ready_of_head(ops, repo, r2, now + timedelta(seconds=1), ("claimed", 0))
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=2))
    _change(ops, repo, "draft", old="true", new="false", at=now + timedelta(seconds=3))
    marked = _Marked(repo, newer)
    assert marked.look(ops, now + timedelta(seconds=4))  # both in flight
    _readied_runs(ops, r1, ("done", now + timedelta(seconds=5)))
    c1 = _compensation_of(ops, repo, r1, newer, now + timedelta(seconds=5), unclear=False)
    assert marked.look(ops, now + timedelta(seconds=6))  # C1 waits for its run
    _readied_runs(ops, r2, (second, now + timedelta(seconds=6)))
    c2 = _compensation_of(ops, repo, r2, HEAD, now + timedelta(seconds=6), unclear=True)  # in the outcome's transaction
    assert marked.look(ops, now + timedelta(seconds=7))
    _readied_runs(ops, c1, ("claimed", now + timedelta(seconds=8)), ("done", now + timedelta(seconds=9)))
    ops.desk.execute("UPDATE hub.core_pull SET draft = true")  # C1 set the newer head back to draft
    _change(ops, repo, "draft", old="false", new="true", at=now + timedelta(seconds=10))
    assert marked.look(ops, now + timedelta(seconds=11))  # C2 has not ended yet
    assert marked.told == []
    _readied_runs(ops, c2, ("claimed", now + timedelta(seconds=12)), ("stale", now + timedelta(seconds=13)))
    with ops.hub.pool.connection() as connection:
        found = readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now + timedelta(seconds=14))
    assert found == readying.REVERTED
    assert not marked.look(ops, now + timedelta(seconds=14))  # told and dropped
    assert not marked.look(ops, now + timedelta(seconds=15))  # nothing more to tell
    assert marked.told == [(marked.store.NOT_READY, None, marked.store.READY_REVERTED, None)]
    reverts = ops.desk.rows("SELECT key FROM hub.core_pull_intent WHERE kind = 'draft_hold' ORDER BY recorded_at")
    assert sorted(row[0] for row in reverts) == sorted([c1, c2])


def test_a_ready_never_claimed_within_the_window_never_joins_a_later_one(ops: Ops, facts: Any) -> None:
    """Review 1 of 07edfac: a Ready of `HEAD` that was recorded but never claimed within `store.LIVE_WINDOW` is settled
    at the window's end, so a Ready of the same head recorded later is judged on its own: its compensation that ended
    `stale` is `SETTLED`, never `REVERTED` from an older Ready's written compensation."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    r0, r1, r2 = "0" * 64, "1" * 64, "2" * 64
    start = now - pull_store.LIVE_WINDOW - timedelta(minutes=5)
    _ready_of_head(ops, repo, r0, start)  # never claimed: expired
    _ready_of_head(ops, repo, r1, start + timedelta(seconds=1), ("claimed", 0), ("done", 2))
    c1 = _compensation_of(ops, repo, r1, newer, start + timedelta(seconds=3), unclear=False)
    _readied_runs(ops, c1, ("done", start + timedelta(seconds=5)))
    at = now - timedelta(seconds=30)  # asked again after the window: R0 expired, R1 settled
    _ready_of_head(ops, repo, r2, at, ("claimed", 0), ("done", 2))
    c2 = _compensation_of(ops, repo, r2, newer, at + timedelta(seconds=2), unclear=False)
    _readied_runs(ops, c2, ("stale", at + timedelta(seconds=4)))
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now) == readying.SETTLED


def _readied_runs(ops: Ops, key: str, *runs: tuple[str, Any]) -> None:
    """Run rows (outcome, time) of the intent `key`."""
    for outcome, at in runs:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            new_id(),
            ops.desk.org,
            key,
            outcome,
            at,
        )


@pytest.mark.parametrize("later", ["stale", "failed"])
@pytest.mark.parametrize("path", ["fallback", "job"])
def test_a_second_ready_of_the_head_that_ended_after_the_write_never_hides_it(
    ops: Ops, facts: Any, later: str, path: str
) -> None:
    """Review 1 of f6fa9fe: auto-merge's Ready of `HEAD` wrote (the race reached the newer head), and a session's Ready
    of the same head, accepted meanwhile, ended `stale` or `failed` later. `READIED_BEFORE` takes the newest readied
    head and of it the Ready that wrote, so the fallback finds the job's unclear compensation of that Ready's key
    (`OPEN` until it is written) and a compensation the job recorded from GitHub's answer is told once written
    (`REVERTED`) - never `SETTLED` for the second Ready's outcome. A second Ready that ended `failed` has its own
    unclear compensation; it was recorded before the first one was settled, so both are judged together (Review 1 of
    07edfac): `OPEN` while its compensation has no outcome, and `REVERTED` from the first one's written compensation
    once its own ended `stale`."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    org, wrote = _readied(ops, repo, now, "claimed")
    _readied_outcome(ops, "done", now + timedelta(seconds=2))
    second = "f" * 64
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'ready', %s, 'hub', '{}'::jsonb, %s)",
        new_id(),
        org,
        repo,
        HEAD,
        second,
        now + timedelta(seconds=1),
    )
    for outcome, seconds in (("claimed", 8), (later, 10)):
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            new_id(),
            org,
            second,
            outcome,
            now + timedelta(seconds=seconds),
        )
    key, detail = ready_job.compensation(REPO, 7, HEAD, str(wrote))
    if path == "job":
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, 'draft_hold', %s, 'hub', %s, %s)",
            new_id(),
            org,
            repo,
            newer,
            key,
            json.dumps(detail),
            now + timedelta(seconds=2),
        )
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'done', %s)",
            new_id(),
            org,
            key,
            now + timedelta(seconds=20),
        )
    else:  # answered without the head: the job's unclear compensation, not written yet (Review 1 of c8ead03)
        _job_compensated(ops, repo, str(wrote), now + timedelta(seconds=2))
    unclear = None
    if later == "failed":  # the job's unclear compensation of the second Ready, in its outcome's transaction
        unclear = _job_compensated(ops, repo, second, now + timedelta(seconds=10))
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = %s", newer, path == "job")
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=1))
    _change(ops, repo, "draft", old="true", new="false", at=now + timedelta(seconds=3))
    with ops.hub.pool.connection() as connection:
        found = readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now + timedelta(seconds=30))
    # the second Ready was recorded before the first one was settled: the two are judged together (Review 1 of
    # 07edfac) - `OPEN` while a compensation of either has no outcome, `REVERTED` once the first one's was written
    assert found == (readying.REVERTED if (path, later) == ("job", "stale") else readying.OPEN)
    reverts = ops.desk.rows(
        "SELECT head_sha, detail FROM hub.core_pull_intent WHERE kind = 'draft_hold' ORDER BY recorded_at"
    )
    expected = [(newer if path == "job" else HEAD, str(wrote))] + ([(HEAD, second)] if later == "failed" else [])
    assert [(str(row[0]), row[1]["readied_key"]) for row in reverts] == expected
    if unclear is not None and path == "job":
        # the second Ready's compensation runs to its real end: the first one's already set the newer head back to
        # draft, so it ends `stale` - the first one's written compensation is still told, never hidden as `SETTLED`
        _readied_runs(ops, unclear, ("claimed", now + timedelta(seconds=31)), ("stale", now + timedelta(seconds=32)))
        with ops.hub.pool.connection() as connection:
            assert (
                readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now + timedelta(seconds=40))
                == readying.REVERTED
            )


def test_a_ready_still_writing_is_never_hidden_by_a_later_ended_ready_of_its_head(ops: Ops, facts: Any) -> None:
    """Review 1 of 7b80dee: auto-merge's Ready of `HEAD` is claimed and still being written while a session's Ready of
    the same head already ended `stale` with a newer run row. `READIED_BEFORE` takes the Ready that wrote, else one in
    flight, else the newest that ended: the fallback answers `OPEN` (auto-merge keeps its mark) instead of `SETTLED`;
    once the first one ends `done` answered without the head, the fallback finds the job's compensation of its key
    (`OPEN` until it is written)."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    org, writing = _readied(ops, repo, now, "claimed")
    second = "e" * 64
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'ready', %s, 'hub', '{}'::jsonb, %s)",
        new_id(),
        org,
        repo,
        HEAD,
        second,
        now + timedelta(seconds=1),
    )
    for key, outcome, seconds in ((second, "claimed", 5), (second, "stale", 8)):
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            new_id(),
            org,
            key,
            outcome,
            now + timedelta(seconds=seconds),
        )
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=1))
    with ops.hub.pool.connection() as connection:
        assert (
            readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now + timedelta(seconds=10))
            == readying.OPEN
        )
    assert [row for row in intents(ops) if row[0] == "draft_hold"] == []
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'done', %s)",
        new_id(),
        org,
        writing,
        now + timedelta(seconds=12),
    )
    _job_compensated(ops, repo, str(writing), now + timedelta(seconds=12))  # answered without the head
    _change(ops, repo, "draft", old="true", new="false", at=now + timedelta(seconds=13))  # the race's own
    with ops.hub.pool.connection() as connection:
        assert (
            readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now + timedelta(seconds=20))
            == readying.OPEN
        )
    reverts = ops.desk.rows("SELECT head_sha, detail FROM hub.core_pull_intent WHERE kind = 'draft_hold'")
    assert [(str(row[0]), row[1]["readied_key"]) for row in reverts] == [(HEAD, str(writing))]


UNCLEAR = {
    "failed": (("claimed", 0), ("failed", 3)),
    "refused:github_502": (("claimed", 0), ("refused:github_502", 3)),
    "refused:timeout": (("claimed", 0), ("refused:timeout", 3)),
    "refused:unreachable": (("claimed", 0), ("refused:unreachable", 3)),
    "refused:invalid_answer": (("claimed", 0), ("refused:invalid_answer", 3)),
    "refused:unsent_timeout": (("claimed", 0), ("refused:unsent_timeout", 3)),
    "refused:limited_github_403": (("claimed", 0), ("refused:limited_github_403", 3)),
    "claim_without_an_outcome": (("claimed", 0),),
    "refused:github_403": (("claimed", 0), ("refused:github_403", 3)),
    "refused:graphql_error": (("claimed", 0), ("refused:graphql_error", 3)),
    "stale": (("stale", 0),),
}
"""The run rows of the readied Ready of each case (outcome, seconds after its claim)."""


@pytest.mark.parametrize("case", list(UNCLEAR))
def test_a_ready_whose_outcome_does_not_say_whether_it_wrote_counts_as_one_without_the_head(
    ops: Ops, facts: Any, case: str
) -> None:
    """Review 1 of 72ab7f8 (ADR-1298): after `failed` (a timeout after the POST), `refused:github_5xx` (a gateway status
    after the mutation) or a claim older than `CLAIM_WINDOW` without an outcome (the hub stopped after the write)
    GitHub may have carried the Ready out. The job records the unclear compensation of `failed` and
    `refused:github_5xx` in the outcome's transaction, which the fallback finds; for a claim the job has not closed yet
    the fallback sends the Ready through the reader's checks like one that wrote without naming the head: the reader
    shows the newer head out of draft by the race, so the compensation is recorded (Review 1 of c8ead03). Either is
    `OPEN` until it is written, keyed for that Ready. No answer GitHub gave the hub (a timeout, a broken connection, an
    unreadable answer) counts like `refused:github_5xx`. A clear refusal (4xx, `graphql_error`), a rate limit, one that
    never left the hub or `stale` stays `SETTLED`, at once and later."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    org, readied_key = _readied(ops, repo, now)
    for outcome, seconds in UNCLEAR[case]:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            new_id(),
            org,
            readied_key,
            outcome,
            now + timedelta(seconds=seconds),
        )
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    _change(ops, repo, "head", old=HEAD, new=newer, at=now + timedelta(seconds=1))
    _change(ops, repo, "draft", old="true", new="false", at=now + timedelta(seconds=4))  # the race's own
    unanswered = ("refused:github_502", "refused:timeout", "refused:unreachable", "refused:invalid_answer")
    by_job = case in ("failed", *unanswered)
    written = by_job or case == "claim_without_an_outcome"
    if by_job:
        _job_compensated(ops, repo, str(readied_key), now + timedelta(seconds=3))
    at = now + readying.CLAIM_WINDOW + timedelta(seconds=10)  # the claim alone is older than the claim's window
    with ops.hub.pool.connection() as connection:
        found = readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=at)
    assert found == (readying.OPEN if written else readying.SETTLED)
    reverts = ops.desk.rows("SELECT head_sha, detail FROM hub.core_pull_intent WHERE kind = 'draft_hold'")
    expected = [(HEAD if by_job else newer, str(readied_key), True)] if written else []
    assert [(str(row[0]), row[1]["readied_key"], row[1].get("unclear")) for row in reverts] == expected
    key, _ = ready_job.compensation(REPO, 7, HEAD, str(readied_key), unclear=True)
    assert ops.desk.rows("SELECT count(*) FROM hub.core_pull_intent WHERE key = %s", key) == [(1 if written else 0,)]


def test_the_fallback_answers_only_for_the_head_the_link_marks_readied(ops: Ops, facts: Any) -> None:
    """Review 1 of 72ab7f8: the link marks `HEAD` readied, whose hub Ready is recorded but not claimed yet, while an
    older head's Ready and its compensation were written within twice `store.LIVE_WINDOW`. The fallback takes only
    the marked head's Ready: `OPEN` while it waits within `store.LIVE_WINDOW` (never a false `REVERTED` of the other
    head's compensation), `SETTLED` once that is past, and `SETTLED` for a head the link marks that has no Ready."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer, older = "b" * 40, "9" * 40
    org = UUID(ops.desk.org)
    older_key = "d" * 64
    for key, head, recorded in ((older_key, older, now - timedelta(minutes=30)), ("c" * 64, HEAD, now)):
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, 'ready', %s, 'hub', '{}'::jsonb, %s)",
            new_id(),
            org,
            repo,
            head,
            key,
            recorded,
        )
    for outcome, seconds in (("claimed", 0), ("done", 3)):
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            new_id(),
            org,
            older_key,
            outcome,
            now - timedelta(minutes=30) + timedelta(seconds=seconds),
        )
    compensated, detail = ready_job.compensation(REPO, 7, older, older_key)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'draft_hold', %s, 'hub', %s, %s)",
        new_id(),
        org,
        repo,
        newer,
        compensated,
        json.dumps(detail),
        now - timedelta(minutes=29),
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'done', %s)",
        new_id(),
        org,
        compensated,
        now - timedelta(minutes=28),
    )
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", newer)
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now) == readying.OPEN
        late = now + pull_store.LIVE_WINDOW + timedelta(seconds=1)
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=late) == readying.SETTLED
        unmarked = hubfacts.head_key(repo, 7, "8" * 40)
        assert readying.revert(connection, repo, 7, newer, readied=unmarked, now=now) == readying.SETTLED
    assert len([row for row in intents(ops) if row[0] == "draft_hold"]) == 1


def test_a_ready_that_ended_without_the_write_is_settled(ops: Ops, facts: Any) -> None:
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    _readied(ops, repo, now, "claimed", "stale")
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = false", "b" * 40)
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, "b" * 40, readied=READIED(repo), now=now) == readying.SETTLED


@pytest.mark.parametrize(
    ("runs", "found"),
    [
        ((), readying.OPEN),
        (("claimed",), readying.OPEN),
        (("claimed", "done"), readying.REVERTED),
        (("stale",), readying.SETTLED),
        (("claimed", "refused:github_403"), readying.SETTLED),
        (("claimed", "failed"), readying.SETTLED),
    ],
)
@pytest.mark.parametrize("unsure", [False, True])
def test_a_compensation_the_job_recorded_from_githubs_answer_is_told_only_once_it_was_written(
    ops: Ops, facts: Any, runs: tuple[str, ...], found: str, unsure: bool
) -> None:
    """Review 1 of 5e62e4d: the job recorded the compensation from GitHub's answer (`prflow.ready._reverted`, the key
    of `prflow.ready.compensation`) - for an answer that named the newer head, or (`unsure`, Review 1 of 3879e59) for
    one without a head, under the Ready's own key. The fallback finds either key, records nothing more and answers by
    the compensation's own run: `OPEN` while it has no outcome (auto-merge keeps its mark), `REVERTED` only once it was
    written back to draft (`done`: the task is told once), `SETTLED` when it ended without the write (`stale`,
    `refused:<code>`, `failed`: nothing is told)."""
    task, session = ops.session()
    repo = seed(ops, task, session)
    now = ops.hub.clock()
    newer = "b" * 40
    org, readied = _readied(ops, repo, now, "claimed", "done")
    key, detail = ready_job.compensation(REPO, 7, HEAD, str(readied), unclear=unsure)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'draft_hold', %s, 'hub', %s, %s)",
        new_id(),
        org,
        repo,
        newer,
        key,
        json.dumps(detail),
        now,
    )
    for outcome in runs:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            new_id(),
            org,
            key,
            outcome,
            now,
        )
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, draft = true", newer)
    with ops.hub.pool.connection() as connection:
        assert readying.revert(connection, repo, 7, newer, readied=READIED(repo), now=now) == found
    assert len([row for row in intents(ops) if row[0] == "draft_hold"]) == 1
