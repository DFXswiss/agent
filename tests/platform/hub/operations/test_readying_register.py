"""U-HUB-operations (WP-29b of ADR-1932, ADR-1939): check H3e of `POST /v1/device/operations` - the hub decides Ready
of a `github.update_pull_request` from its own facts and records its own `ready` intent of the mode `hub`; the device
writes nothing. The hub's facts of the head are the assessor's (`prflow.facts.FactsAssessor`, its own tests), replaced
here by a fixed assessment; links, the reader's rows, the intent and the answers are the real ones."""

from __future__ import annotations

import dataclasses
from typing import Any
from uuid import UUID

import pytest

from agent_hub.merging import policy
from agent_hub.operations import readying
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.operations.support import Ops, tag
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


@pytest.fixture
def facts(monkeypatch: pytest.MonkeyPatch) -> Any:
    Fixed.found = CLEAN
    monkeypatch.setattr(readying, "FactsAssessor", Fixed)
    policy.set_hand_over(True)  # the merge executor's writer is handed over for every organization
    yield Fixed
    policy.set_hand_over(False)


def seed(ops: Ops, task: str | None, *, draft: bool = True, head: str = HEAD) -> UUID:
    """A coordinated repository with pull request #7 at `head`, linked to `task` by the hub's own record
    (`hub.core_pull_task`), none for `task` None."""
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
        ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
            " VALUES (%s, %s, %s, 7, %s, 'title', now())",
            new_id(),
            ops.desk.org,
            repo,
            task,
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
    seed(ops, task)
    found = ops.request(session, TYPE, ready_target=target())
    answer = ops.register(found).json()
    assert answer == {"state": "accepted", "ready_target": {"accepted": True}}
    assert intents(ops) == [("ready", "hub", HEAD, "session")]
    # a repetition answers the same and records nothing more
    assert ops.register(found).json() == {**answer, "replayed": True}
    assert len(intents(ops)) == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"found": None}, "facts_unavailable"),
        ({"found": dataclasses.replace(CLEAN, review1="missing")}, "review1_missing"),
        ({"found": dataclasses.replace(CLEAN, review2="defects")}, "review2_defects"),
        ({"found": dataclasses.replace(CLEAN, review2="missing")}, "review2_missing"),
        ({"found": dataclasses.replace(CLEAN, holds=("draft_hold:held",))}, "draft_hold"),
        ({"found": dataclasses.replace(CLEAN, draft_hold="held")}, "draft_hold"),
        # a person's hold that did not read yet never passes (fail closed, as auto-merge's `draft_hold` exactly none)
        ({"found": dataclasses.replace(CLEAN, draft_hold="pending")}, "facts_unavailable"),
        ({"found": dataclasses.replace(CLEAN, draft_hold="unavailable")}, "facts_unavailable"),
        # ADR-1298 point 1 as develop keeps it: the trusted guard file gives Ready to the A38 guard
        ({"found": dataclasses.replace(CLEAN, guard_owns_ready=True)}, "guard_owns_ready"),
        ({"found": dataclasses.replace(CLEAN, guard_owns_ready=None)}, "guard_unreadable"),
    ],
)
def test_the_hubs_facts_refuse_with_their_reason(ops: Ops, facts: Any, change: dict[str, Any], reason: str) -> None:
    Fixed.found = change["found"]
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task)
    found = ops.request(session, TYPE, ready_target=target())
    answer = ops.register(found).json()
    assert answer == {"state": "rejected", "error_code": "rights_denied", "ready_target": {"refused": reason}}
    assert intents(ops) == []
    # a repetition keeps the refusal; with facts that would pass now it says so, never accepts
    Fixed.found = CLEAN
    again = ops.register(found).json()
    assert (again["state"], again["ready_target"]) == ("rejected", {"refused": "replayed"})
    assert intents(ops) == []


def test_another_tasks_pull_request_an_unknown_repository_and_a_moved_head_are_refused(ops: Ops, facts: Any) -> None:
    task, session = ops.session()
    other_task, other_session = ops.session()
    link(ops, other_task, other_session)
    seed(ops, task)
    refused = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert refused["ready_target"] == {"refused": "not_own"}
    link(ops, task, session, tag("pull-8"))
    moved = ops.register(ops.request(session, TYPE, ready_target=target(tag("pull-8"), "b" * 40))).json()
    assert moved["ready_target"] == {"refused": "stale_head"}
    unknown = {**target(tag("pull-8")), "repo": "invented-org/elsewhere"}
    assert ops.register(ops.request(session, TYPE, ready_target=unknown)).json()["ready_target"] == {
        "refused": "not_coordinated"
    }
    assert intents(ops) == []


def test_without_the_hubs_writer_or_with_a_row_that_names_no_draft_nothing_is_accepted(ops: Ops, facts: Any) -> None:
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task)
    policy.set_hand_over(False)
    refused = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert refused["ready_target"] == {"refused": "hub_writer_unavailable"}
    policy.set_hand_over(True)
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
    """ADR-1932, ADR-1939: a hub release never needs a runner release. A runner of version 6 or 7 announces no
    `ready.hub` and names no `ready_target` - it still decides Ready with its own rule on the device, the state before
    this change - so its `github.update_pull_request` is accepted as before, never `runner_outdated`, whatever the
    pull request (a draft of the task's own link here, which the runner may take out of draft itself), and the hub
    records no Ready of its own for it."""
    announce(ops, "code.runner_outdated")
    task, session = ops.session()
    link(ops, task, session)
    seed(ops, task, draft=draft)
    body = ops.request(session, TYPE, ready_target=None)
    assert "ready_target" not in body
    answer = ops.register(body).json()
    assert answer == {"state": "accepted"}
    assert ops.operation(str(body["operation_id"]))[:2] == ("accepted", None)
    assert ops.register(body).json() == {**answer, "replayed": True}
    assert intents(ops) == []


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


def test_a_pull_request_the_hubs_own_record_does_not_link_to_the_task_is_refused(ops: Ops, facts: Any) -> None:
    """The hub checks itself that the plaintext repository and number belong to the session's task
    (`hub.core_pull_task`), not only by the tag the runner paired with them: a tag of the task with the number of
    another task's pull request is refused."""
    task, session = ops.session()
    other_task, _other_session = ops.session()
    link(ops, task, session)
    seed(ops, other_task)
    refused = ops.register(ops.request(session, TYPE, ready_target=target())).json()
    assert refused["ready_target"] == {"refused": "not_own"}
    assert intents(ops) == []


@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        ({}, readying.RECORDED),
        ({"found": dataclasses.replace(CLEAN, guard_owns_ready=True)}, readying.NOT_NOW),
        ({"found": dataclasses.replace(CLEAN, guard_owns_ready=None)}, readying.NOT_NOW),
        ({"found": dataclasses.replace(CLEAN, draft_hold="unavailable")}, readying.NOT_NOW),
        ({"found": None}, readying.NOT_NOW),
        ({"writer": False}, readying.NO_WRITER),
        ({"draft": False}, readying.NOT_NOW),
    ],
)
def test_auto_merges_ready_is_recorded_only_where_the_hubs_rule_allows_it(
    ops: Ops, facts: Any, change: dict[str, Any], outcome: str
) -> None:
    """`readying.ordered` (auto-merge's Ready): the same rule as H3e - the guard's ownership of Ready, a person's hold
    exactly `none`, fresh facts, an open draft at the head - and `NO_WRITER` where the hub cannot write (auto-merge then
    keeps the order of an older runner)."""
    task, _session = ops.session()
    repo = seed(ops, task, draft=change.get("draft", True))
    Fixed.found = change.get("found", CLEAN)
    if change.get("writer") is False:
        policy.set_hand_over(False)
    with ops.hub.pool.connection() as connection:
        found = readying.ordered(connection, repo, 7, HEAD, head_key="k" * 43, now=ops.hub.clock())
    assert found == outcome
    assert intents(ops) == ([("ready", "hub", HEAD, "auto_merge")] if outcome == readying.RECORDED else [])
