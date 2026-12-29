"""U-HUB-automerge: the merge owner's exemption holds only while the hub's own record proves every head of the branch
since its creation to be the owner's and only while the owner's authority holds (ADR-695, addendum of 2026-12-29; the
three findings of Review 2 of #3829 and those of Review 1 of #4172).

- **Heads** (`agent_hub.automerge.heads`, `owners.HEAD_OWN`, `hub.core_head_chain`): only writes of the owner's tasks,
  reported through the platform's own path (the device's registration and its `succeeded` transition with `written`,
  each with the head before), prove the heads, back to the write that created the branch; a push of a task of anybody
  else to the head or the branch makes the pull request nobody's at once, before any involvement row names it; a head
  no recorded write published - a push that never reported its end, one that ended `failed` or `expired`, one of a
  runner from before, one made directly on GitHub - breaks the way for itself and every head on top of it, and a late
  report closes it, which the hub decides again by itself. Outside the core repositories the exemption never holds
  (`test_merge_outside_hub.py`).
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

from agent_hub.merging import executor, policy
from agent_hub.merging.policy import Assessment, Pinned
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import facts
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_owners import (
    PROTECTED,
    again,
    creator,
    fresh_told,
    held_rows,
    named,
    unlink,
)
from tests.platform.hub.automerge.test_selfmerge import OTHER, fresh_memory, pull_of, recorded, switched
from tests.platform.hub.contexts.support import Checkpoints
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


def owners_pull(checkpoints: Checkpoints, *, proved: bool = True) -> None:
    """A finished pull request of the named merge owner that changes a protected path; with `proved` a recorded push of
    the owner's task published its present head (`test_merge_owners.proof`)."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints), proved=proved)


def head_of(checkpoints: Checkpoints) -> tuple[str, str]:
    """The branch and head of the scene's pull request, as the hub's reader keeps them."""
    [(branch, sha)] = checkpoints.outbox.desk.rows("SELECT head, head_sha FROM hub.core_pull WHERE number = %s", NUMBER)
    return str(branch), str(sha)


def registered(checkpoints: Checkpoints, ops: Ops, session: str, who: str, kind: str = "github.push") -> str:
    """A write of the session (`kind`), registered through the device API while its task belongs to the scene's
    writer, who has write access to the workgroup; then the task belongs to `who` (`by`)."""
    operation, answer = ops.decide(session, kind)
    assert answer["state"] == "accepted", answer
    by(checkpoints, session, who)
    return operation


def pushed(checkpoints: Checkpoints, ops: Ops, session: str, who: str, kind: str = "github.push", **step: Any) -> str:
    """A write of the session's task of `who`, registered and finished through the device API (`step`: the fields of
    its `succeeded` transition beyond the result, `written` among them)."""
    operation = registered(checkpoints, ops, session, who, kind)
    ops.finish(operation, **step)
    return operation


def wrote(checkpoints: Checkpoints, ops: Ops, who: str, head: str, before: str | None, **options: Any) -> str:
    """A push of a new task of `who` through the platform that moved the scene's branch from `before` to `head` (None:
    it created the branch), named by its `succeeded` transition; the session."""
    branch, _sha = head_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    written = {"repo": OTHER, "branch": branch, "head_sha": head, "before_sha": before}
    pushed(checkpoints, ops, session, who, written=written, **options)
    return session


def opened_at_the_write(checkpoints: Checkpoints) -> None:
    """The scene's pull request was opened when the hub received its first write: the hub keeps both by its own clock,
    which is the test's clock for a write and the database's for the scene's pull request."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET created_at = (SELECT min(at) FROM hub.core_head_write)"
        " WHERE number = %s AND EXISTS (SELECT 1 FROM hub.core_head_write)",
        NUMBER,
    )


def by(checkpoints: Checkpoints, session: str, who: str) -> None:
    """The session's task belongs to a member (the scene's reader) or to the merge owner (the scene's writer, an admin
    whose task created the pull request)."""
    person = checkpoints.scene.reader.id if who == "member" else creator(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.task SET owner_id = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)", person, session
    )


def head_rows(checkpoints: Checkpoints, session: str) -> list[tuple[Any, ...]]:
    """The heads the hub keeps of the session's writes."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT branch, head_sha FROM hub.core_head_write"
        " WHERE task_id = (SELECT task_id FROM hub.session WHERE id = %s) ORDER BY at",
        session,
    )
    return [tuple(row) for row in rows]


# ------------------------------------------------------------------ heads written by somebody else (finding 1)


@pytest.mark.parametrize(
    ("who", "written", "proved", "merged"),
    [
        ("owner", "the head", False, 1),  # the owner's ordinary case: its task's push proves the head
        ("member", "the head", True, 0),
        ("member", "the branch", True, 0),  # another commit of the branch: the head may sit on top of it
        ("member", "elsewhere", True, 1),  # `{}`: a repository that is no listed core repository
    ],
)
def test_a_push_through_the_platform_counts_before_any_involvement_row(
    checkpoints: Checkpoints, ops: Ops, *, who: str, written: str, proved: bool, merged: int
) -> None:
    """Red on the state of #3829: only involvement rows counted, which a device sends for another task's push only after
    `RESOLVE_WINDOW`; until then the member's head still counted as the owner's."""
    owners_pull(checkpoints, proved=proved)
    branch, sha = head_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    body = {
        "the head": {"repo": OTHER, "branch": branch, "head_sha": sha, "before_sha": None},
        "the branch": {"repo": OTHER, "branch": branch, "head_sha": "e" * 40, "before_sha": None},
        "elsewhere": {},
    }[written]
    pushed(checkpoints, ops, session, who, written=body)
    opened_at_the_write(checkpoints)
    assert head_rows(checkpoints, session) == ([] if written == "elsewhere" else [(branch, body["head_sha"])])
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.core_pull_task WHERE role = 'pushed'") == []
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


FOREIGN = "f" * 40
"""A head of the scene's branch that no write through the platform published."""
FIRST = "a" * 40
"""The head the owner's task created the scene's branch with."""


@pytest.mark.parametrize("how", ["never reported", "failed", "expired", "an older runner", "directly on GitHub"])
def test_a_head_no_recorded_write_published_carries_no_exemption_also_under_the_owners_next_head(
    checkpoints: Checkpoints, ops: Ops, how: str
) -> None:
    """Review 1 of #4172 at 983641ed, finding 2: the owner's next push proved its head although a commit nobody
    recorded lay below it, so a foreign commit rode on it. The way back from the present head now has to reach the
    write that created the branch over recorded writes: a head that a push published without a report - an offline
    device, a stalled outbox, an operation that ended `failed` or `expired`, a runner from before, a push directly on
    GitHub by anybody with write access - breaks it for itself and every head on top of it (`protected_path`)."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", FIRST, None)
    if how != "directly on GitHub":  # a write through the platform that published FOREIGN, without a row
        _task, session = checkpoints.outbox.session()
        operation = registered(checkpoints, ops, session, "owner" if how == "an older runner" else "member")
        if how in ("failed", "expired"):
            ops.finish(operation, how)
        elif how == "an older runner":
            ops.finish(operation)  # no `written`
        assert head_rows(checkpoints, session) == []
    wrote(checkpoints, ops, "owner", sha, FOREIGN)  # the owner's task commits on top and pushes the present head
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_the_owners_own_writes_of_a_branch_merge_at_once(checkpoints: Checkpoints, ops: Ops) -> None:
    """The owner's ordinary pull request: the task created the branch (`github.create_branch`), pushed, merged the
    base branch in (a merge commit, pushed from the head before) and pushed again; a repeated push that found the
    branch at its commit names no head before and changes nothing. Every head is the owner's, so it merges at once."""
    owners_pull(checkpoints, proved=False)
    branch, sha = head_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    created = {"repo": OTHER, "branch": branch, "head_sha": "b" * 40, "before_sha": None}
    pushed(checkpoints, ops, session, "owner", "github.create_branch", written=created)
    wrote(checkpoints, ops, "owner", FIRST, "b" * 40)
    wrote(checkpoints, ops, "owner", "c" * 40, FIRST)  # the merge commit of the base branch
    wrote(checkpoints, ops, "owner", sha, "c" * 40)
    wrote(checkpoints, ops, "owner", sha, sha)  # at the commit already
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


def test_a_late_report_closes_the_way_and_is_decided_at_once(checkpoints: Checkpoints, ops: Ops) -> None:
    """An offline device reports its push only later: until then the head it published breaks the way, so the present
    head on top of it waits; its report arrives, the hub keeps the row and decides again at once
    (`heads.decide_again`), with no person and no further push."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", FIRST, None)
    wrote(checkpoints, ops, "owner", sha, "d" * 40)
    opened_at_the_write(checkpoints)
    assert hub_pass(checkpoints) == 0
    wrote(checkpoints, ops, "owner", "d" * 40, FIRST)  # the late report
    assert hub_pass(checkpoints) == 1  # decided again at once, on the same build of its facts
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("before", ["absent", "the head itself"])
def test_a_write_that_names_no_head_before_breaks_the_way(checkpoints: Checkpoints, ops: Ops, before: str) -> None:
    """A row without a head before (a device that cannot name it), or with the head itself (a repeated push after a
    restart of the runner found the branch at its commit), links nothing: the present head it alone names waits."""
    owners_pull(checkpoints, proved=False)
    branch, sha = head_of(checkpoints)
    _task, session = checkpoints.outbox.session()
    written: dict[str, Any] = {"repo": OTHER, "branch": branch, "head_sha": sha}
    if before == "the head itself":
        written["before_sha"] = sha
    pushed(checkpoints, ops, session, "owner", written=written)
    opened_at_the_write(checkpoints)
    assert head_rows(checkpoints, session) == [(branch, sha)]
    assert hub_pass(checkpoints) == 0


def test_the_hub_asks_the_way_by_its_own_records_after_a_restart(checkpoints: Checkpoints, ops: Ops) -> None:
    """A restart of the hub forgets the sweep's memory; the rows stay, so the new process decides the same."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", sha, None)
    opened_at_the_write(checkpoints)
    again()
    assert hub_pass(checkpoints) == 1


def test_a_write_that_names_no_head_holds_no_other_head(checkpoints: Checkpoints, ops: Ops) -> None:
    """Red on 17649965: a write whose transition named no head left an open row, which held the exemption of every
    pull request of the organization opened in its window for ever when its involvement row was skipped
    (`no_pull_request`, `params`). Now such a write keeps no row: it can only leave its own head unproven, and a head
    the owner's task proved is merged at once."""
    owners_pull(checkpoints)
    _task, session = checkpoints.outbox.session()
    pushed(checkpoints, ops, session, "member")  # a runner from before: no `written`, its involvement row skipped
    opened_at_the_write(checkpoints)
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.core_head_write") == [(1,)]  # the owner's proof
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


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
            "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, at)"
            " VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, now())",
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
