"""U-HUB-automerge: the merge owner's exemption holds only for heads nobody else wrote and only while the owner's
authority holds (ADR-695, addendum of 2026-12-29; the three findings of Review 2 of #3829).

- **Heads** (`agent_hub.automerge.heads`, `owners.HEAD_FREE`): a push of a task of anybody else, reported through the
  platform's own path (the device's registration and its `succeeded` transition with `written`), makes the pull
  request nobody's at once, before any involvement row names it; a write whose transition names no head (a runner from
  before) holds the exemption until its involvement row attributes it, and the hub then decides again by itself.
- **Without a link** (`unlinked`, `merging.requests.owner_hold`): a link's own conditions that outlived its task hold
  the pull request at the decision and at the executor's last check; a link that is open again takes precedence.
- **Live authority** (`merging.executor._owner_gone`): an assessment that lifted the exemption is written only while
  `owners.holds` still finds the pull request to be the owner's, right before the write and at each look in GitHub's
  merge queue; otherwise the request is assessed again under the rules of everybody else.

Every case also shows that a finished pull request of the owner still merges at once."""

from __future__ import annotations

import base64
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import owners
from agent_hub.merging import executor, policy
from agent_hub.merging.policy import Assessment, Pinned
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import facts
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_owners import PROTECTED, creator, fresh_told, held_rows, named, unlink
from tests.platform.hub.automerge.test_selfmerge import OTHER, fresh_memory, pull_of, recorded, switched
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.operations.support import Ops

__all__ = ["fresh_memory", "fresh_told", "recorded"]  # the fixtures this module takes from its neighbours


@pytest.fixture(autouse=True)
def engine_reset() -> Iterator[None]:
    yield
    policy.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@dataclass
class Owned(Engine):
    """The fake engine, whose passing verdict lifted a merge owner's exemption (`Assessment.owned`)."""

    def assess(self, request: Pinned) -> Assessment:
        return replace(super().assess(request), owned=True)


def owners_pull(checkpoints: Checkpoints) -> None:
    """A finished pull request of the named merge owner that changes a protected path."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))


def head_of(checkpoints: Checkpoints) -> tuple[str, str]:
    """The branch and head of the scene's pull request, as the hub's reader keeps them."""
    [(branch, sha)] = checkpoints.outbox.desk.rows("SELECT head, head_sha FROM hub.core_pull WHERE number = %s", NUMBER)
    return str(branch), str(sha)


def pushed(ops: Ops, session: str, **step: Any) -> str:
    """A `github.push` of the session, registered and finished through the device API (`step`: the fields of its
    `succeeded` transition beyond the result, `written` among them)."""
    operation, _answer = ops.decide(session, "github.push")
    ops.finish(operation, **step)
    return operation


def opened_at_the_write(checkpoints: Checkpoints) -> None:
    """The scene's pull request was opened when the hub received the write: the hub keeps both by its own clock, which
    is the test's clock for the write and the database's for the scene's pull request."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET created_at = (SELECT max(at) FROM hub.core_head_write)"
        " WHERE number = %s AND EXISTS (SELECT 1 FROM hub.core_head_write)",
        NUMBER,
    )


def by(checkpoints: Checkpoints, session: str, who: str) -> None:
    """The session's task belongs to a member (the scene's reader) or to the merge owner."""
    person = checkpoints.scene.reader.id if who == "member" else creator(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.task SET owner_id = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)", person, session
    )


def head_rows(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = checkpoints.outbox.desk.rows("SELECT open, branch, head_sha FROM hub.core_head_write ORDER BY at")
    return [tuple(row) for row in rows]


# ------------------------------------------------------------------ heads written by somebody else (finding 1)


@pytest.mark.parametrize(
    ("who", "written", "merged"),
    [
        ("member", "the head", 0),
        ("member", "the branch", 0),  # another commit of the branch: the head may sit on top of it
        ("member", "elsewhere", 1),  # `{}`: a repository that is no listed core repository
        ("owner", "the head", 1),  # the owner's own second task
    ],
)
def test_a_push_through_the_platform_counts_before_any_involvement_row(
    checkpoints: Checkpoints, ops: Ops, who: str, written: str, merged: int
) -> None:
    """Red on the state of #3829: only involvement rows counted, which a device sends for another task's push only after
    `RESOLVE_WINDOW`; until then the member's head still counted as the owner's."""
    owners_pull(checkpoints)
    branch, sha = head_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    body = {
        "the head": {"repo": OTHER, "branch": branch, "head_sha": sha},
        "the branch": {"repo": OTHER, "branch": branch, "head_sha": "e" * 40},
        "elsewhere": {},
    }[written]
    pushed(ops, session, written=body)
    opened_at_the_write(checkpoints)
    by(checkpoints, session, who)
    assert head_rows(checkpoints) == ([] if written == "elsewhere" else [(False, branch, body["head_sha"])])
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.core_pull_task WHERE role = 'pushed'") == []
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


def test_a_write_that_names_no_head_holds_until_its_involvement_attributes_it(
    checkpoints: Checkpoints, ops: Ops
) -> None:
    """A runner from before names no `written`: the hub cannot know which pull request the member's push changed, so the
    owner's pull request falls back to the rules of everybody else (`protected_path`). The involvement row that then
    names another pull request ends the open write, and the hub decides again by itself - without a new process."""
    owners_pull(checkpoints)
    _task, session = checkpoints.outbox.session()
    operation = pushed(ops, session)
    opened_at_the_write(checkpoints)
    by(checkpoints, session, "member")
    assert head_rows(checkpoints) == [(True, None, None)]
    assert hub_pass(checkpoints) == 0
    assert involve(ops, session, operation, "pushed") == (200, {"replayed": False})
    assert head_rows(checkpoints) == []
    assert hub_pass(checkpoints) == 1  # decided again at once (`hubdecide.again` of the route)
    assert requests(checkpoints) == 1


def test_the_owners_own_write_without_a_head_holds_nothing(checkpoints: Checkpoints, ops: Ops) -> None:
    owners_pull(checkpoints)
    _task, session = checkpoints.outbox.session()
    pushed(ops, session)
    opened_at_the_write(checkpoints)
    by(checkpoints, session, "owner")
    assert head_rows(checkpoints) == [(True, None, None)]
    assert hub_pass(checkpoints) == 1


@pytest.mark.parametrize(("before", "merged"), [("1 day", 0), ("3 days", 1)])
def test_an_open_write_holds_only_pull_requests_opened_within_the_window_after_it(
    checkpoints: Checkpoints, before: str, merged: int
) -> None:
    """An open write counts only for pull requests opened up to `RESOLVE_WINDOW` after it: a device never names a
    later one for a write."""
    owners_pull(checkpoints)
    task, _session = checkpoints.outbox.session()
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", checkpoints.scene.reader.id, task)
    desk.execute(
        "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, open, at)"
        " SELECT gen_random_uuid(), %s, %s, true, created_at - %s::interval FROM hub.core_pull WHERE number = %s",
        desk.org,
        task,
        before,
        NUMBER,
    )
    assert owners.RESOLVE_WINDOW == "interval '2 days'"
    assert hub_pass(checkpoints) == merged


@pytest.mark.parametrize(("count", "merged"), [(owners.OPEN_MAX, 1), (owners.OPEN_MAX + 1, 0)])
def test_more_open_writes_than_the_hub_asks_hold_the_exemption(
    checkpoints: Checkpoints, count: int, merged: int
) -> None:
    """Open writes of the owner's own task hold nothing, as long as the hub can read each of them within the bound of
    the statement (`owners.OPEN_MAX`), also many of one task; beyond it, it cannot tell, and the rules of everybody else
    hold."""
    owners_pull(checkpoints)
    desk = checkpoints.outbox.desk
    assert f"count(*) <= {owners.OPEN_MAX} " in owners.HEAD_FREE
    assert f" LIMIT {owners.OPEN_MAX + 1}) o)" in owners.HEAD_FREE
    task, _session = checkpoints.outbox.session()
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", creator(checkpoints), task)
    for _ in range(count):
        desk.execute(
            "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, open, at)"
            " VALUES (gen_random_uuid(), %s, %s, true, now())",
            desk.org,
            task,
        )
    assert hub_pass(checkpoints) == merged


# ------------------------------------------------------------------ without a link (finding 2)


def conditioned(checkpoints: Checkpoints, conditions: dict[str, Any]) -> None:
    """A link of the pull request, set `inherit` with `conditions`, of the task that created it."""
    desk = checkpoints.outbox.desk
    [(task,)] = desk.rows("SELECT task_id::text FROM hub.core_pull_task WHERE number = %s AND role = 'created'", NUMBER)
    repo, number = pull_of(checkpoints)
    tag = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, gen_random_uuid(), now())",
        desk.wg,
        tag,
        task,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'inherit', %s, %s, now(), %s, %s)",
        desk.wg,
        tag,
        Jsonb(conditions),
        checkpoints.scene.writer.id,
        str(repo),
        number,
    )


@pytest.mark.parametrize(
    ("conditions", "merged"),
    [({"github_approvals": 1}, 0), ({"checks": ["tests"]}, 0), ({"quiet_minutes": 30}, 0), ({}, 1)],
)
def test_a_links_conditions_survive_its_task_on_the_path_without_a_link(
    checkpoints: Checkpoints, conditions: dict[str, Any], merged: int
) -> None:
    """Red on the state of #3829: the path without a link read no link's conditions and merged at once."""
    owners_pull(checkpoints)
    unlink(checkpoints)
    conditioned(checkpoints, conditions)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged
    if not merged:
        assert held_rows(checkpoints)[-1] == ("link_conditions", "person", "pull")


def handed(checkpoints: Checkpoints) -> None:
    """The owner's pull request without a link handed to the executor, pinned to the fake engine's version."""
    policy.configure(assessor=Engine())
    owners_pull(checkpoints)
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 1


def request_row(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows("SELECT state, reason, owner_exempt FROM hub.merge_request")
    return tuple(row)


def run(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> None:
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("conditions", "link_conditions"),
        ("link open again", "link_opened"),
        ("no merge account", "no_merge_account"),
    ],
)
def test_the_executor_asks_the_coordinators_probes_for_an_owners_request(
    checkpoints: Checkpoints, change: str, reason: str
) -> None:
    handed(checkpoints)
    desk = checkpoints.outbox.desk
    if change == "conditions":
        conditioned(checkpoints, {"github_approvals": 1})
    elif change == "link open again":
        unlink(checkpoints, closed=False)
    else:
        desk.execute("DELETE FROM hub.github_enablement WHERE wg_id = %s", desk.wg)
    writer = Writer()
    run(checkpoints, Owned(), writer)
    assert request_row(checkpoints) == ("refused", reason, False)
    assert writer.calls == []


def test_conditions_set_during_the_assessment_hold_before_the_write(checkpoints: Checkpoints) -> None:
    handed(checkpoints)
    writer = Writer()
    run(checkpoints, Owned(during=lambda: conditioned(checkpoints, {"quiet_minutes": 5})), writer)
    assert request_row(checkpoints) == ("refused", "link_conditions", False)
    assert writer.calls == []


# ------------------------------------------------------------------ the live authority (finding 3)


def revoke(checkpoints: Checkpoints, how: str) -> None:
    """The merge owner's authority over the pull request ends: the admin ends the row, the person is no admin any more,
    or a member's push to its head is published (the row `heads.published` writes)."""
    desk = checkpoints.outbox.desk
    if how == "ended":
        desk.execute("UPDATE hub.org_merge_owner SET ended_at = set_at WHERE person_id = %s", creator(checkpoints))
    elif how == "demoted":
        desk.execute("UPDATE hub.org_member SET role = 'member' WHERE principal_id = %s", creator(checkpoints))
    else:
        branch, sha = head_of(checkpoints)
        task, _session = checkpoints.outbox.session()
        desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", checkpoints.scene.reader.id, task)
        repo, _number = pull_of(checkpoints)
        desk.execute(
            "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, open, at)"
            " VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, false, now())",
            desk.org,
            task,
            str(repo),
            branch,
            sha,
        )


def test_an_owners_request_is_written_at_once(checkpoints: Checkpoints) -> None:
    """The control: nothing changed, so the exemption it rests on still holds right before the write."""
    handed(checkpoints)
    writer = Writer()
    run(checkpoints, Owned(), writer)
    assert request_row(checkpoints) == ("merged", None, True)
    assert len(writer.calls) == 1


@pytest.mark.parametrize("how", ["ended", "demoted", "a members push"])
def test_a_revocation_during_the_assessment_is_never_written(checkpoints: Checkpoints, how: str) -> None:
    """Red on the state of #3829: the final clearance did not ask the owner's authority again, so an assessment that
    lifted the exemption was written after the admin had ended it."""
    handed(checkpoints)
    writer = Writer()
    run(checkpoints, Owned(during=lambda: revoke(checkpoints, how)), writer)
    assert writer.calls == []
    assert request_row(checkpoints) == ("queued", "owner_changed", False)
    run(checkpoints, Engine(refuse=("protected_path",)), writer)  # assessed again under everybody's rules
    assert request_row(checkpoints) == ("refused", executor.FAILED, False)  # its blocker: `protected_path`
    assert writer.calls == []


@pytest.mark.parametrize("revoked", [True, False])
def test_a_queued_request_on_a_revoked_exemption_leaves_the_merge_queue(
    checkpoints: Checkpoints, revoked: bool
) -> None:
    """A request GitHub holds in the merge queue rests on the exemption it was enqueued with (`owner_exempt`): each look
    asks it again and takes the request out when it no longer holds; while it holds, the request stays."""
    handed(checkpoints)
    writer = Writer(answer="enqueued")
    run(checkpoints, Owned(), writer)
    assert request_row(checkpoints) == ("queued", executor.ENQUEUED, True)
    if revoked:
        revoke(checkpoints, "ended")
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, Owned(), writer)
    if revoked:
        assert len(writer.dequeued) == 1
        assert request_row(checkpoints) == ("queued", "owner_changed", False)
    else:
        assert writer.dequeued == []
        assert request_row(checkpoints) == ("queued", executor.ENQUEUED, True)
    assert len(writer.calls) == 1
