"""U-RUN-contexts (ADR-650): every succeeded operation of this device that touched a pull request is registered at
the hub once, with its role - those stored before (the back-fill) too; a push finds its pull request by its branch;
the failures and their retries."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.contexts import involvement, store
from agent_runner.crypto import context as crypto
from agent_runner.operations import records
from agent_runner.sync.http import HubRefusal

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import ORG, TASK, WG, session_id
from .develop_pull import develop_proof
from .kit import CKit, ckit, transport_error

REPO = "Owner/Repo"
OTHER_TASK = "01930004-0000-7000-8000-000000000002"
OTHER_ORG = "01930001-0000-7000-8000-0000000000ff"
"""Another organization the device serves (only its `runner.operation.org_id` matters here)."""
BRANCH = "feature/x"
COUNTER = iter(range(1, 10_000))
UP = 1001
"""GitHub's ID of the repository a write or a pull request's head lies in, unless a test names another (`op`)."""
FORK_ID = 3003
"""GitHub's ID of a fork of `REPO`."""
IDENTIFIED = frozenset(
    {"github.push", "github.rebase", "github.create_pull_request", "github.get_pull_request", "github.merge_base"}
)
"""The types whose plain result names `head_repo_id` (`operations.records.DEVICE_ONLY`)."""


async def op(
    ck: CKit,
    op_type: str,
    params: dict[str, Any],
    result: dict[str, Any] | None = None,
    *,
    session: int = 1,
    task: str = TASK,
    state: str = "succeeded",
    age: timedelta = timedelta(minutes=1),
    org: str = ORG,
    head: int | None = UP,
) -> str:
    """An operation of this device, made `age` before the clock of the contexts (later calls are newer); one of the
    `IDENTIFIED` types names `head` as its `head_repo_id`, as this runner stores it, none with `head=None` (a row stored
    before it, or a read GitHub's answer named no ID for)."""
    if op_type in IDENTIFIED and head is not None:
        result = {**(result or {}), "head_repo_id": head}
    n = next(COUNTER)
    op_id = f"01930007-0000-7000-8000-{n:012d}"
    at = ck.contexts.now() - age + timedelta(milliseconds=n)
    async with ck.contexts.sessions.transaction() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (op_id, session_id(session), task, WG, org, op_type, state, Jsonb(params), Jsonb(result), at),
        )
    return op_id


def pull(number: int = 544, **extra: Any) -> dict[str, Any]:
    return {"repo": REPO, "number": number, **extra}


def tag(number: int = 544) -> str:
    return crypto.pr_link_tag(crypto.pr_link_key(scope_key("wg", WG, 1)), REPO.lower(), number)


def roles(ck: CKit) -> dict[str, tuple[str, str, str]]:
    return {key: (body["session_id"], body["tag"], body["role"]) for key, body in ck.store.involved.items()}


async def states(ck: CKit) -> dict[str, str]:
    async with ck.contexts.sessions.transaction() as conn:
        cur = await conn.execute("SELECT operation_id::text, state FROM runner.context_pr_involvement")
        return {row[0]: row[1] for row in await cur.fetchall()}


def test_every_operation_that_touched_a_pull_request_is_registered_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        # task A: the initial push comes before the pull request; its subagents review it
        push = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "a" * 40}, {"commits": []})
        created = await op(
            ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH, "base": "develop"}, {"number": 544}
        )
        # the opener finds its own pull request open again: still its opener, no adoption (CI-02 D-12)
        refound = await op(
            ck,
            "github.create_pull_request",
            {"repo": REPO.lower(), "head": BRANCH, "base": "develop"},
            {"number": 544, "existing": True},
        )
        verdict = await op(ck, "review.verdict", pull(head_sha="b" * 40, outcome="passed", summary="ok"), session=2)
        a38 = await op(ck, "github.comment", pull(body="x", a38_review=True), session=3)
        # task B continues it on this device
        read = await op(
            ck,
            "github.get_pull_request",
            pull(),
            {"head": {"ref": BRANCH, "sha": "c" * 40}},
            session=4,
            task=OTHER_TASK,
        )
        again = await op(ck, "github.list_commits", pull(), session=4, task=OTHER_TASK)
        # asking for the pull request again only finds it open (CI-02): taken over, not opened; its head is the
        # branch of task B's fork, which task B rebases below
        adopted = await op(
            ck,
            "github.create_pull_request",
            {"repo": REPO, "head": BRANCH, "base": "develop"},
            {"number": 544, "existing": True, "fork": "fork/repo"},
            session=4,
            task=OTHER_TASK,
            head=FORK_ID,
        )
        merged_base = await op(
            ck, "github.merge_base", pull(), {"branch": BRANCH, "up_to_date": False}, session=4, task=OTHER_TASK
        )
        fresh = await op(
            ck, "github.merge_base", pull(), {"branch": BRANCH, "up_to_date": True}, session=4, task=OTHER_TASK
        )
        fixed = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "d" * 40}, session=4, task=OTHER_TASK
        )
        rebased = await op(
            ck,
            "github.rebase",
            {"repo": "fork/repo", "branch": BRANCH, "onto": "develop"},
            {"upstream": REPO},
            session=4,
            task=OTHER_TASK,
            head=FORK_ID,
        )
        comment = await op(ck, "github.comment", pull(body="done"), session=4, task=OTHER_TASK)
        updated = await op(ck, "github.update_pull_request", pull(draft=False), session=4, task=OTHER_TASK)
        merge = await op(ck, "github.merge", pull(head_sha="e" * 40), session=5, task=OTHER_TASK)
        reviews = await op(ck, "github.list_reviews", pull(), session=5, task=OTHER_TASK)
        # what is no involvement: another type, a failed operation
        await op(ck, "github.checkout", {"repo": REPO})
        await op(ck, "github.comment", pull(body="x"), state="failed")
        assert await involvement.round(ck.contexts) == 16
        expected = {
            push: (1, "pushed"),
            created: (1, "created"),
            verdict: (2, "reviewed"),
            a38: (3, "reviewed"),
            read: (4, "read"),
            adopted: (4, "adopted"),
            merged_base: (4, "resolved_conflicts"),
            fixed: (4, "pushed"),
            rebased: (4, "rebased"),
            comment: (4, "commented"),
            updated: (4, "updated"),
            merge: (5, "merged"),
            reviews: (5, "read"),
        }
        assert roles(ck) == {key: (session_id(n), tag(), role) for key, (n, role) in expected.items()}
        found = await states(ck)
        assert {found[again], found[fresh], found[refound]} == {"skipped"}
        assert any(f"pr_involvement_skipped reason=own_creation operation_id={refound}" in line for line in ck.lines)
        assert all(found[key] == "done" for key in expected)
        # the sealed body names the pull request for a reader with WK, bound to the task and the session
        wk = scope_key("wg", WG, 1)
        sealed = ck.store.involved[fixed]["sealed"]
        binding: dict[str, Any] = {
            "wg_id": WG,
            "epoch": 1,
            "tag": tag(),
            "task_id": OTHER_TASK,
            "origin": f"device:{session_id(4)}",
        }
        opened = crypto.open_pr_link(crypto.pr_link_body_key(wk), crypto.pr_link_key(wk), **binding, sealed=sealed)
        assert opened == (REPO, 544)
        assert any(f"pr_involvement_registered role=pushed operation_id={push}" in line for line in ck.lines)
        assert any(f"pr_involvement_skipped reason=read_before operation_id={again}" in line for line in ck.lines)
        assert any(f"pr_involvement_skipped reason=up_to_date operation_id={fresh}" in line for line in ck.lines)
        assert await involvement.round(ck.contexts) == 0  # once: never again

    run(rig, body)


def test_a_push_waits_for_its_pull_request(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        push = await op(ck, "github.push", {"repo": REPO, "branch": "later", "commit_sha": "a" * 40})
        old = await op(
            ck, "github.push", {"repo": REPO, "branch": "gone", "commit_sha": "a" * 40}, age=timedelta(days=3)
        )
        assert await involvement.round(ck.contexts) == 2
        assert await states(ck) == {push: "pending", old: "skipped"}
        assert any(f"pr_involvement_retry operation_id={push} no_pull_request" in line for line in ck.lines)
        # the wait is no failure: it counts waits, never attempts, however long it lasts
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL, waits = %s", (30,))
        assert await involvement.round(ck.contexts) == 1
        async with ck.contexts.sessions.transaction() as conn:
            cur = await conn.execute(
                "SELECT state, attempts, waits FROM runner.context_pr_involvement WHERE operation_id = %s", (push,)
            )
            assert await cur.fetchone() == ("pending", 0, 31)
        # a pull request of the branch another task of this device opened: not this task's, so the push still waits
        await op(
            ck,
            "github.create_pull_request",
            {"repo": "owner/REPO", "head": "later", "base": "develop"},
            {"number": 7},
            task=OTHER_TASK,
        )
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        assert await involvement.round(ck.contexts) == 2
        assert (await states(ck))[push] == "pending"
        # once the window is over another task's pull request counts; one failure of the hub is retried
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute(
                "UPDATE runner.operation SET created_at = created_at - interval '3 days' WHERE id = %s", (push,)
            )
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        ck.hub.errors = [transport_error()]
        assert await involvement.round(ck.contexts) == 1
        assert (await states(ck))[push] == "pending"
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        assert await involvement.round(ck.contexts) == 1
        assert roles(ck)[push] == (session_id(1), tag(7), "pushed")
        # a rebase that found the branch up to date moved nothing
        still = await op(
            ck,
            "github.rebase",
            {"repo": REPO, "branch": "later", "onto": "develop"},
            {"upstream": REPO, "up_to_date": True},
        )
        assert await involvement.round(ck.contexts) == 1
        assert (await states(ck))[still] == "skipped"

    run(rig, body)


def test_a_branch_name_used_again_never_takes_a_new_tasks_push(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        # another task opened PR 10 from feature/x a month ago; a new task pushes feature/x, then opens PR 20
        await op(
            ck,
            "github.create_pull_request",
            {"repo": REPO, "head": BRANCH, "base": "develop"},
            {"number": 10},
            task=OTHER_TASK,
            age=timedelta(days=30),
        )
        push = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "a" * 40})
        assert await involvement.round(ck.contexts) == 2
        assert (await states(ck))[push] == "pending"
        await op(ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH, "base": "develop"}, {"number": 20})
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        assert await involvement.round(ck.contexts) == 2
        assert roles(ck)[push] == (session_id(1), tag(20), "pushed")
        # an old push of a third task, back-filled: the pull request open at its time, not the newest
        third = "01930004-0000-7000-8000-000000000003"
        old = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            task=third,
            age=timedelta(days=29),
        )
        assert await involvement.round(ck.contexts) == 1
        assert roles(ck)[old] == (session_id(1), tag(10), "pushed")

    run(rig, body)


MEMBER_FORK = "member/repo"
"""The fork of the member's account (`test_a_fork_write_never_takes_the_pull_request_of_its_branch_name_upstream`)."""
MEMBER_ID = 2002
"""GitHub's ID of `MEMBER_FORK`: it stays when the fork is renamed."""


def test_a_fork_write_never_takes_the_pull_request_of_its_branch_name_upstream(rig: Rig) -> None:
    """Red without the repair (Review 2 of #4403 at 4eea3ae2, finding 2): a member's task read the owner's pull request
    #544, whose head is `BRANCH` of the repository itself, then pushed and rebased a branch of the same name in the
    member's fork; both named #544 by the branch alone and registered `pushed` and `rebased` there, so the hub's
    ownership check refused the owner's pull request despite its valid proof (the hub's side of these rows:
    `test_merge_owner_authority.test_a_members_fork_write_keeps_the_owners_pull_request`). Now they wait for the
    member's own pull request of the fork and name it, by the fork's GitHub ID; a push to the repository itself still
    names #544, whose branch it wrote."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        read = await op(ck, "github.get_pull_request", pull(), {"head": {"ref": BRANCH, "sha": "a" * 40}})
        pushed = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "fork": MEMBER_FORK},
            head=MEMBER_ID,
        )
        rebased = await op(
            ck,
            "github.rebase",
            {"repo": MEMBER_FORK, "branch": BRANCH, "onto": "develop"},
            {"upstream": REPO, "new_sha": "c" * 40},
            head=MEMBER_ID,
        )
        assert await involvement.round(ck.contexts) == 3
        assert await states(ck) == {read: "done", pushed: "pending", rebased: "pending"}
        assert roles(ck) == {read: (session_id(1), tag(), "read")}
        # the member's own pull request of the fork: the writes name it
        await op(
            ck,
            "github.create_pull_request",
            {"repo": REPO, "head": BRANCH, "base": "develop"},
            {"number": 545, "fork": MEMBER_FORK},
            head=MEMBER_ID,
        )
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        assert await involvement.round(ck.contexts) == 3
        assert {key: roles(ck)[key] for key in (pushed, rebased)} == {
            pushed: (session_id(1), tag(545), "pushed"),
            rebased: (session_id(1), tag(545), "rebased"),
        }
        # a push to the repository itself wrote the owner's branch: it names #544, never the fork's #545
        upstream = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "d" * 40}, {"sha": "d" * 40}
        )
        assert await involvement.round(ck.contexts) == 1
        assert roles(ck)[upstream] == (session_id(1), tag(), "pushed")

    run(rig, body)


def test_a_rebase_after_the_fork_was_renamed_keeps_its_pull_request(rig: Rig) -> None:
    """Red without the repair (Review 2 of #4423, finding 1): the member opened #545 from the fork `member/old`, renamed
    the fork to `member/new` and rebased the branch under the new name. The creation named the old name, so a match by
    name lost the link; the fork's GitHub ID stays, so the rebase names #545."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        create = {"repo": REPO, "head": BRANCH, "base": "develop"}
        await op(ck, "github.create_pull_request", create, {"number": 545, "fork": "member/old"}, head=MEMBER_ID)
        rebased = await op(
            ck,
            "github.rebase",
            {"repo": "member/new", "branch": BRANCH, "onto": "develop"},
            {"upstream": REPO, "new_sha": "c" * 40},
            head=MEMBER_ID,
        )
        assert await involvement.round(ck.contexts) == 2
        assert roles(ck)[rebased] == (session_id(1), tag(545), "rebased")

    run(rig, body)


def test_a_push_upstream_never_takes_a_forks_pull_request_read_later(rig: Rig) -> None:
    """Red without the repair (Review 2 of #4423, finding 2): the task read the owner's #544 (head `BRANCH` of the
    repository itself), then a member's #545 of the same branch name in a fork. A read named no repository of the head,
    so a push to the repository itself took the newest read, the fork's #545; now each read names the head's ID, and the
    push names #544."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(544), {"head": {"ref": BRANCH, "sha": "a" * 40}})
        await op(ck, "github.get_pull_request", pull(545), {"head": {"ref": BRANCH, "sha": "b" * 40}}, head=MEMBER_ID)
        pushed = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "d" * 40}, {"sha": "d" * 40}
        )
        assert await involvement.round(ck.contexts) == 3
        assert roles(ck)[pushed] == (session_id(1), tag(544), "pushed")

    run(rig, body)


def test_a_fork_write_takes_the_forks_pull_request_known_only_from_a_read(rig: Rig) -> None:
    """Red without the repair (Review 1 of #4423, open point): the task knows the member's #545 of the fork only from a
    read. A read named no repository of the head, so a write to the fork found no pull request; now the read names the
    fork's ID, and the push to the fork names #545."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(545), {"head": {"ref": BRANCH, "sha": "a" * 40}}, head=MEMBER_ID)
        pushed = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "fork": MEMBER_FORK},
            head=MEMBER_ID,
        )
        assert await involvement.round(ck.contexts) == 2
        assert roles(ck)[pushed] == (session_id(1), tag(545), "pushed")

    run(rig, body)


def test_a_takeover_known_only_from_a_read_without_an_id_takes_the_push(rig: Rig) -> None:
    """Red at c69fb2cd (Review 1 of #4439, F1): a task takes over a core pull request of another task, device or person
    and knows it only from a read the hub answered (its brief state or its mirror, which name no ID of the head's
    repository); its push to the repository itself names its ID. Where one side names no ID the names decide as on
    develop: the read counts for a write to the repository itself, so the push is `pushed` and owns the pull request
    (`readying.OWNING_ROLES`); a push to a fork of the same branch name still never takes it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(), {"head": {"ref": BRANCH, "sha": "a" * 40}}, head=None)
        pushed = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40}, {"sha": "b" * 40}
        )
        forked = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "c" * 40},
            {"sha": "c" * 40, "fork": MEMBER_FORK},
            head=MEMBER_ID,
        )
        assert await involvement.round(ck.contexts) == 3
        assert roles(ck)[pushed] == (session_id(1), tag(), "pushed")
        assert (await states(ck))[forked] == "pending"

    run(rig, body)


def test_rows_stored_before_the_ids_link_as_before(rig: Rig) -> None:
    """Rows stored before this runner kept `head_repo_id`: a pull request created before the update, then a push and a
    rebase after it (with the ID) and before it (without), are linked exactly as on develop, by the names; so is a
    fork's creation without an ID and a push to that fork after the update, and a write to the fork never takes the
    upstream pull request of its branch name."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        create = {"repo": REPO, "head": BRANCH, "base": "develop"}
        await op(ck, "github.create_pull_request", create, {"number": 544}, head=None)
        writes = [
            await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "a" * 40}, head=None),
            await op(
                ck, "github.rebase", {"repo": REPO, "branch": BRANCH, "onto": "develop"}, {"upstream": REPO}, head=None
            ),
            await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40}, {"sha": "b" * 40}),
            await op(ck, "github.rebase", {"repo": REPO, "branch": BRANCH, "onto": "develop"}, {"upstream": REPO}),
        ]
        assert await involvement.round(ck.contexts) == 5
        assert [roles(ck)[write][1:] for write in writes] == [
            (tag(), "pushed"),
            (tag(), "rebased"),
            (tag(), "pushed"),
            (tag(), "rebased"),
        ]
        other = "feature/y"
        await op(
            ck, "github.create_pull_request", {**create, "head": other}, {"number": 545, "fork": MEMBER_FORK}, head=None
        )
        to_fork = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": other, "commit_sha": "c" * 40},
            {"sha": "c" * 40, "fork": MEMBER_FORK},
            head=MEMBER_ID,
        )
        upstream = await op(ck, "github.push", {"repo": REPO, "branch": other, "commit_sha": "d" * 40}, head=None)
        assert await involvement.round(ck.contexts) == 3
        assert roles(ck)[to_fork][1:] == (tag(545), "pushed")
        assert (await states(ck))[upstream] == "pending"  # the fork's pull request is no write to the repository

    run(rig, body)


def test_a_fork_renamed_after_a_read_keeps_its_pull_request(rig: Rig) -> None:
    """Review 2 of #4423, finding 1, for a read: the task read the member's #545 of the fork `member/old` (the read
    names the fork's ID), the fork was renamed, and the push to `member/new` names the same ID: it names #545."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(545), {"head": {"ref": BRANCH, "sha": "a" * 40}}, head=MEMBER_ID)
        pushed = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "fork": "member/new"},
            head=MEMBER_ID,
        )
        assert await involvement.round(ck.contexts) == 2
        assert roles(ck)[pushed] == (session_id(1), tag(545), "pushed")

    run(rig, body)


def test_two_different_ids_never_match_whatever_the_names(rig: Rig) -> None:
    """Where the write and the candidate both name an ID, the IDs decide: the member deleted the fork of #545 and made a
    new one of the same name (another ID), and the repository itself was made anew under its name after the read of
    #544. Neither the creation nor the read takes a write of the same name and branch with another ID."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        create = {"repo": REPO, "head": BRANCH, "base": "develop"}
        await op(ck, "github.create_pull_request", create, {"number": 545, "fork": MEMBER_FORK}, head=MEMBER_ID)
        await op(ck, "github.get_pull_request", pull(544), {"head": {"ref": "other", "sha": "a" * 40}})
        to_fork = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "fork": MEMBER_FORK},
            head=FORK_ID,
        )
        upstream = await op(
            ck, "github.push", {"repo": REPO, "branch": "other", "commit_sha": "c" * 40}, {"sha": "c" * 40}, head=4004
        )
        assert await involvement.round(ck.contexts) == 4
        found = await states(ck)
        assert (found[to_fork], found[upstream]) == ("pending", "pending")

    run(rig, body)


def test_a_newer_read_of_a_closed_pull_request_never_takes_the_write(rig: Rig) -> None:
    """Red without the repair (Review 2 of #4439, finding 2): in a core repository the task read the open #544 of
    `BRANCH`, then a member's closed #545 of a fork with the same branch name, both through the hub (no ID of the
    head's repository); the push to the repository itself took the newest row, the closed #545. A pull request known
    closed when the write was made counts for none, so the push names the open #544."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        opened = {"head": {"ref": BRANCH, "sha": "c" * 40}, "state": "open"}
        await op(ck, "github.get_pull_request", pull(544), opened, head=None)
        closed = {"head": {"ref": BRANCH, "sha": "a" * 40}, "state": "closed"}
        await op(ck, "github.get_pull_request", pull(545), closed, head=None)
        pushed = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40}, {"sha": "b" * 40}, head=None
        )
        assert await involvement.round(ck.contexts) == 3
        assert roles(ck)[pushed] == (session_id(1), tag(544), "pushed")

    run(rig, body)


def test_a_commit_a_fork_write_only_found_never_books_it_upstream(rig: Rig) -> None:
    """Review 1 of #4448, finding 1: a member's task that may only read the repository read the owner's #548 (head S0)
    through the hub, committed on S0 and pushed; the push went to the fork, whose branch still stood at S0 (its
    `before`). A read without the fork's ID never takes a fork's write, whatever commit it saw: nothing is booked to the
    owner's pull request, and a later push to the repository itself takes it (Review 2 of #4448: no commit decides)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        branch, s0 = "feature/f1", "a" * 40
        await op(ck, "github.get_pull_request", pull(548), {"head": {"ref": branch, "sha": s0}}, head=None)
        await op(ck, "github.commit", {"repo": REPO, "branch": branch, "message": "m"}, {"commit_sha": "b" * 40})
        to_fork = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": branch, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "before": s0, "fork": MEMBER_FORK},
            head=None,
        )
        upstream = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": branch, "commit_sha": "c" * 40},
            {"sha": "c" * 40, "before": s0},
            head=None,
        )
        assert await involvement.round(ck.contexts) == 3
        assert (await states(ck))[to_fork] == "pending"
        assert roles(ck)[upstream] == (session_id(1), tag(548), "pushed")

    run(rig, body)


def test_a_fast_forward_upstream_never_books_a_fork_write_there(rig: Rig) -> None:
    """Red at fd2daf35 (Review 2 of #4448, finding 1, HIGH): the task committed S and pushed it to the member's fork; a
    maintainer then fast-forwarded the repository's branch to S, and a later read the hub answered (no ID of the head's
    repository) of the owner's #550 saw S. The task's own history took S for a commit of the fork alone and booked the
    fork's write to #550. A commit decides nothing now: a read without the fork's ID never takes a fork's write, which
    waits for its own pull request and takes it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        branch, shared = "feature/f1", "5" * 40
        await op(ck, "github.commit", {"repo": REPO, "branch": branch, "message": "m"}, {"commit_sha": shared})
        to_fork = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": branch, "commit_sha": shared},
            {"sha": shared, "fork": MEMBER_FORK},
            head=MEMBER_ID,
        )
        await op(ck, "github.get_pull_request", pull(550), {"head": {"ref": branch, "sha": shared}}, head=None)
        assert await involvement.round(ck.contexts) == 2
        assert (await states(ck))[to_fork] == "pending"
        create = {"repo": REPO, "head": branch, "base": "develop"}
        await op(ck, "github.create_pull_request", create, {"number": 551, "fork": MEMBER_FORK}, head=MEMBER_ID)
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        assert await involvement.round(ck.contexts) == 2
        assert roles(ck)[to_fork] == (session_id(1), tag(551), "pushed")

    run(rig, body)


def test_a_read_whose_id_differs_from_a_kept_one_never_outranks_one_that_fits(rig: Rig) -> None:
    """Red at fd2daf35 (Review 2 of #4448, finding 2, HIGH): a push to the repository itself whose ID the response
    cache kept found the branch at S. An older read of the member's #601 of a fork, with the fork's ID and head S, and a
    newer read the hub answered of the owner's #600 at T: S lifted #601 over #600, so the fork's pull request took the
    write that its different ID had excluded before. Now a commit decides nothing and a kept ID excludes a pull request
    of another ID whose head names no repository (Review 2 of #4454), so #601 is no candidate and #600 takes the
    write."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        shared, later = "5" * 40, "6" * 40
        await op(ck, "github.get_pull_request", pull(601), {"head": {"ref": BRANCH, "sha": shared}}, head=MEMBER_ID)
        await op(ck, "github.get_pull_request", pull(600), {"head": {"ref": BRANCH, "sha": later}}, head=None)
        pushed = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "before": shared, "head_repo_id_kept": True},
        )
        assert await involvement.round(ck.contexts) == 3
        assert roles(ck)[pushed] == (session_id(1), tag(600), "pushed")

    run(rig, body)


def test_a_known_other_id_never_takes_a_write_to_the_repository_itself_with_a_kept_id(rig: Rig) -> None:
    """Red at d839e944 (Review 1 of #4454): a push to the repository itself whose ID the response cache kept, and the
    task's only candidate a read of the member's #602 with the fork's ID. Rank 3 booked the push to the fork's pull
    request. A kept ID excludes a pull request of another ID whose head names no repository (Review 2 of #4454: no name
    tells that the repository was made anew), so the push waits (no link is better than a wrong one)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(602), {"head": {"ref": BRANCH, "sha": "5" * 40}}, head=MEMBER_ID)
        pushed = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "head_repo_id_kept": True},
        )
        assert await involvement.round(ck.contexts) == 2
        assert (await states(ck))[pushed] == "pending"

    run(rig, body)


def test_a_pull_request_is_judged_with_everything_known_of_it(rig: Rig) -> None:
    """Red at 042cda88 (develop; Review 2 of #4454, finding 1, HIGH): the member's #802 of a fork was read with the
    fork's ID, the owner's #801 and then #802 again through the hub without an ID. Each row was judged alone, so the
    newest read, #802's without an ID, took a push to the repository itself with its fresh ID, although #802's head is
    known to lie in another repository. Now a pull request is judged with all it is known by: #802 is excluded, #801
    takes the push."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(802), {"head": {"ref": BRANCH, "sha": "5" * 40}}, head=MEMBER_ID)
        await op(ck, "github.get_pull_request", pull(801), {"head": {"ref": BRANCH, "sha": "6" * 40}}, head=None)
        await op(ck, "github.get_pull_request", pull(802), {"head": {"ref": BRANCH, "sha": "7" * 40}}, head=None)
        pushed = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40}, {"sha": "b" * 40}
        )
        await involvement.round(ck.contexts)
        assert roles(ck)[pushed] == (session_id(1), tag(801), "pushed")

    run(rig, body)


def test_a_delayed_registration_never_names_a_pull_request_opened_after_the_write(rig: Rig) -> None:
    """Red at 042cda88 (develop; Review 2 of #4454, finding 2, HIGH): the task opened #811 without a known ID, pushed
    with the fresh ID of the repository, closed #811 and opened #812 on the same branch, which names that ID; the round
    ran only then (outside the core repositories while the hub asks). The ID lifted #812 over #811, which was open at
    the push. Now only a pull request that could be open at the write is a candidate, and identity only excludes: #811
    takes the push."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos, ck.store.all_repositories = ORG, ["owner/core"], True
        sha = "b" * 40
        await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 811}, head=None, age=timedelta(minutes=3))
        pushed = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": sha},
            {"sha": sha},
            age=timedelta(minutes=2),
        )
        await op(ck, "github.update_issue", pull(811, state="closed"))
        await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 812})
        await involvement.round(ck.contexts)
        assert roles(ck)[pushed] == (session_id(1), tag(811), "pushed")
        assert ck.store.involved[pushed]["pull"] == {"repo": REPO, "number": 811, "head_sha": sha}

    run(rig, body)


def test_a_repository_made_anew_takes_the_write_with_a_kept_id(rig: Rig) -> None:
    """Red at 042cda88 (develop; Review 2 of #4454, finding 3, HIGH): the repository was made anew under its name (ID 6
    instead of 5) while the cache still kept 5. A push to it with the kept 5 took the old #821 instead of #822 of the
    new repository; likewise a fork made anew took the older #831, whose creation named no ID, instead of #832 of the
    new fork. Now a kept ID excludes only a pull request whose head names no repository; two pull requests of the same
    name and different IDs mean the repository was made anew, and the newest at the write takes it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        three, two = timedelta(minutes=3), timedelta(minutes=2)
        await op(ck, CREATE, {"repo": REPO, "head": "anew/up"}, {"number": 821}, head=5, age=three)
        await op(ck, CREATE, {"repo": REPO, "head": "anew/up"}, {"number": 822}, head=6, age=two)
        upstream = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": "anew/up", "commit_sha": "b" * 40},
            {"sha": "b" * 40, "head_repo_id_kept": True},
            head=5,
        )
        made = {"fork": MEMBER_FORK}
        await op(ck, CREATE, {"repo": REPO, "head": "anew/fork"}, {"number": 831, **made}, head=None, age=three)
        await op(ck, CREATE, {"repo": REPO, "head": "anew/fork"}, {"number": 832, **made}, head=9, age=two)
        to_fork = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": "anew/fork", "commit_sha": "c" * 40},
            {"sha": "c" * 40, "fork": MEMBER_FORK, "head_repo_id_kept": True},
            head=8,
        )
        await involvement.round(ck.contexts)
        assert roles(ck)[upstream] == (session_id(1), tag(822), "pushed")
        assert roles(ck)[to_fork] == (session_id(1), tag(832), "pushed")

    run(rig, body)


async def asked(
    ck: CKit, written: str, branch: str = BRANCH, *, head_id: int | None = UP, kept: bool = False
) -> int | None:
    """`store.pull_of_branch` of the task for the write `written` (its time), to the repository itself."""
    async with ck.contexts.sessions.transaction() as conn:
        cur = await conn.execute("SELECT created_at FROM runner.operation WHERE id = %s", (written,))
        row = await cur.fetchone()
        assert row is not None
        return await store.pull_of_branch(
            conn,
            TASK,
            REPO,
            branch,
            at=row[0],
            others=False,
            head_repo=REPO,
            head_repo_id=head_id,
            head_repo_kept=kept,
        )


def test_a_merge_preparation_proves_the_pull_request_open(rig: Rig) -> None:
    """Red at 565f572f (Review 1 of #4461, point 1, HIGH): the task opened #101, closed it, it was reopened on GitHub
    unseen, and the task prepared its merge (`github.merge_base`, which refuses a closed pull request) before the push.
    The merge preparation was no observation of the state, so #101 counted as closed and the push named none. Now a
    succeeded merge preparation proves the pull request open at its time."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 101}, head=5, age=timedelta(minutes=10))
        await op(ck, "github.update_issue", pull(101, state="closed"), age=timedelta(minutes=9))
        prepared = {"branch": BRANCH, "up_to_date": True}
        await op(ck, "github.merge_base", pull(101), prepared, head=5, age=timedelta(minutes=8))
        pushed = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH}, {"sha": "b" * 40}, head=5)
        assert await asked(ck, pushed, head_id=5) == 101

    run(rig, body)


async def merged(ck: CKit, creation: str, at: datetime) -> None:
    async with ck.contexts.sessions.transaction() as conn:
        await conn.execute(
            "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at)"
            " VALUES (%s, 'merged', %s, %s)",
            (creation, at, at),
        )


def test_a_merged_pull_request_never_opens_again(rig: Rig) -> None:
    """Red at 565f572f (Review 1 of #4461, point 2, HIGH): the task opened #101, it was merged, a read answered from the
    cache said open after that, the task pushed the branch again and opened #102. The newest state at the push was the
    cached read, so the merged #101 took the push. Now a merge known at or before the write excludes for good (as
    `contexts.outcomes` treats it): #102, opened after the push, takes it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        made = await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 101}, age=timedelta(minutes=10))
        await merged(ck, made, ck.contexts.now() - timedelta(minutes=9))
        read = {"head": {"ref": BRANCH}, "state": "open"}
        await op(ck, "github.get_pull_request", pull(101), read, age=timedelta(minutes=8))
        pushed = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH}, {"sha": "b" * 40}, age=timedelta(minutes=7)
        )
        await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 102}, age=timedelta(minutes=6))
        assert await asked(ck, pushed) == 102

    run(rig, body)


def test_the_pull_request_opened_first_after_the_write_takes_it(rig: Rig) -> None:
    """Red at 565f572f (Review 1 of #4461, point 3, HIGH): the task pushed, another task opened #101 on the branch and
    closed it, the task opened #102 and read #101 closed. Among the pull requests opened after the push the first row
    of the task decided, so #102 took it. The known opening decides: #101 was opened first after the push."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        pushed = await op(
            ck, "github.push", {"repo": REPO, "branch": BRANCH}, {"sha": "b" * 40}, age=timedelta(minutes=10)
        )
        made = {"repo": REPO, "head": BRANCH}
        await op(ck, CREATE, made, {"number": 101}, task=OTHER_TASK, age=timedelta(minutes=9))
        await op(ck, "github.update_issue", pull(101, state="closed"), task=OTHER_TASK, age=timedelta(minutes=8))
        await op(ck, CREATE, made, {"number": 102}, age=timedelta(minutes=7))
        read = {"head": {"ref": BRANCH}, "state": "closed"}
        await op(ck, "github.get_pull_request", pull(101), read, age=timedelta(minutes=6))
        assert await asked(ck, pushed) == 101

    run(rig, body)


def test_a_number_used_again_by_a_repository_made_anew_is_two_pull_requests(rig: Rig) -> None:
    """Red at 565f572f (Review 1 of #4461, point 4, HIGH, a regression of #4461): the repository was made anew and
    numbers from 1 again. #1 of the old one (GitHub's ID of the pull request 1001, branch `a`, head 5) and #1 of the new
    one (2001, branch `b`, head 7) became one candidate, so the new head's ID 7 qualified a push to branch `a`. Rows of
    different pull request IDs are never joined: the old #1 does not fit 7, the new one names no branch `a`."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, CREATE, {"repo": REPO, "head": "a"}, {"number": 1, "id": 1001}, head=5, age=timedelta(minutes=10))
        await op(ck, CREATE, {"repo": REPO, "head": "b"}, {"number": 1, "id": 2001}, head=7, age=timedelta(minutes=8))
        pushed = await op(ck, "github.push", {"repo": REPO, "branch": "a"}, {"sha": "b" * 40}, head=7)
        assert await asked(ck, pushed, "a", head_id=7) is None
        assert await asked(ck, pushed, "b", head_id=7) == 1

    run(rig, body)


def test_a_pull_request_known_by_nothing_is_only_a_fallback(rig: Rig) -> None:
    """Red at 565f572f (Review 1 of #4461, point 5, a regression against develop): the task opened #501 with the
    repository's ID, then read #502 of the same branch through the hub, which names no ID. The newer #502 took the push
    with the fresh ID, though nothing of its head is known. A pull request known by nothing counts only while none fits
    by an ID or a name."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 501}, age=timedelta(minutes=10))
        read = {"head": {"ref": BRANCH}, "state": "open"}
        await op(ck, "github.get_pull_request", pull(502), read, head=None, age=timedelta(minutes=8))
        pushed = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH}, {"sha": "b" * 40})
        assert await asked(ck, pushed) == 501

    run(rig, body)


def test_pull_requests_opened_after_the_write_are_ordered_by_that_moment_alone(rig: Rig) -> None:
    """Red at 0d694614 (Review 1 of #4461 at 0d694614, MERGE BLOCKER): the task opened #11 and closed it, pushed, opened
    #12 and closed it, and opened #11 again (`github.update_issue`); the push was registered after that. Among the pull
    requests opened after the write, a row of the task before the write came first, so #11 took the push. #12 was opened
    first after it (ADR-650, addendum of 2026-12-30). The same with two closed ones opened again after the push, in
    either order: the one opened again first takes it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)

        async def closed(branch: str, number: int, minutes: int) -> None:
            made = {"repo": REPO, "head": branch}
            await op(ck, CREATE, made, {"number": number}, age=timedelta(minutes=minutes))
            await op(ck, "github.update_issue", pull(number, state="closed"), age=timedelta(minutes=minutes - 1))

        async def push(branch: str, minutes: int) -> str:
            return await op(
                ck, "github.push", {"repo": REPO, "branch": branch}, {"sha": "b" * 40}, age=timedelta(minutes=minutes)
            )

        async def opened_again(number: int, minutes: int) -> None:
            await op(ck, "github.update_issue", pull(number, state="open"), age=timedelta(minutes=minutes))

        await closed("one", 11, 30)
        pushed = await push("one", 28)
        await closed("one", 12, 27)
        await opened_again(11, 25)
        assert await asked(ck, pushed, "one") == 12
        for branch, number, first, second in (("two", 21, 22, 21), ("three", 31, 31, 32)):
            await closed(branch, number, 20)
            await closed(branch, number + 1, 18)
            pushed = await push(branch, 16)
            await opened_again(first, 15)
            await op(ck, "github.update_issue", pull(first, state="closed"), age=timedelta(minutes=14))
            await opened_again(second, 13)
            assert await asked(ck, pushed, branch) == first

    run(rig, body)


def test_a_read_before_an_adoption_never_lends_its_facts_to_the_old_pull_request(rig: Rig) -> None:
    """Red at 0d694614 (Review 1 of #4461 at 0d694614, HIGH): the task opened #1 (GitHub's ID of the pull request 1001)
    on branch `a` with its head in the repository of ID 5; the repository was made anew under its name (ID 7) and
    somebody opened #1 there on branch `b`. The task read #1 (branch `b`, head 7, open) and then adopted it (a creation
    that found it open, pull request ID 2001); a push to `a` in repository 7 followed. The read was put to the old #1 by
    its time alone, so the old #1 fitted the push by the ID 7. Rows whose branch or head ID contradict are never one
    pull request: no pull request of branch `a` lies in 7. The same with reads alone, without any pull request ID; and
    since pull requests of one number follow each other (Review 1 of #4461 at d3de5f01), #2 of `c` in 5 is over once #2
    of `d` in 7 was read, so it takes no later push either."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, CREATE, {"repo": REPO, "head": "a"}, {"number": 1, "id": 1001}, head=5, age=timedelta(minutes=10))
        read = {"head": {"ref": "b"}, "state": "open"}
        await op(ck, "github.get_pull_request", pull(1), read, head=7, age=timedelta(minutes=8))
        found = {"number": 1, "id": 2001, "existing": True}
        await op(ck, CREATE, {"repo": REPO, "head": "b"}, found, head=7, age=timedelta(minutes=7))
        pushed = await op(ck, "github.push", {"repo": REPO, "branch": "a"}, {"sha": "b" * 40}, head=7)
        assert await asked(ck, pushed, "a", head_id=7) is None
        assert await asked(ck, pushed, "b", head_id=7) == 1
        await op(ck, "github.get_pull_request", pull(2), {"head": {"ref": "c"}, "state": "open"}, head=5)
        await op(ck, "github.get_pull_request", pull(2), {"head": {"ref": "d"}, "state": "open"}, head=7)
        pushed = await op(ck, "github.push", {"repo": REPO, "branch": "c"}, {"sha": "c" * 40}, head=7)
        assert await asked(ck, pushed, "c", head_id=7) is None
        assert await asked(ck, pushed, "c", head_id=5) is None

    run(rig, body)


def test_a_pull_request_opened_later_never_takes_the_rows_before_its_opening(rig: Rig) -> None:
    """Red at 0d694614 (Review 1 of #4461, point 3, the simulation's writes world/882 and world/2072): the task read #3
    of branch `e` (no ID of its head's repository) and pushed to `e` in the repository of ID 5; after the repository
    was made anew, another task opened #3 of `e` there (ID 8). The read was put to the new #3, whose head 8 excluded
    the push. A creation that did not find its pull request open opened it then: rows before it, and a pull request
    opened before it, are never that pull request. The same where the task's own earlier #4 (head 5) excludes a push
    to 7 and #4 was opened anew after the push."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(3), {"head": {"ref": "e"}, "state": "open"}, head=None)
        written = {"repo": REPO, "branch": "e"}
        pushed = await op(ck, "github.push", written, {"sha": "e" * 40}, age=timedelta(seconds=50))
        made = {"repo": REPO, "head": "e"}
        await op(ck, CREATE, made, {"number": 3}, task=OTHER_TASK, head=8, age=timedelta(seconds=30))
        assert await asked(ck, pushed, "e", head_id=5) == 3
        made = {"repo": REPO, "head": "f"}
        await op(ck, CREATE, made, {"number": 4}, head=5, age=timedelta(minutes=20))
        written = {"repo": REPO, "branch": "f"}
        pushed = await op(ck, "github.push", written, {"sha": "f" * 40}, age=timedelta(minutes=18))
        await op(ck, CREATE, made, {"number": 4}, head=None, age=timedelta(minutes=15))
        assert await asked(ck, pushed, "f", head_id=7) == 4

    run(rig, body)


def test_the_older_pull_request_of_a_number_is_over_once_a_newer_one_is_proven(rig: Rig) -> None:
    """Red at d3de5f01 (Review 1 of #4461 at d3de5f01, MERGE BLOCKER): where one number split into two pull requests (a
    repository made anew), every row that named no branch was dropped, the device's own closings too, and nothing said
    that the older one was over; a closed or gone pull request looked open and took the write. Pull requests of one
    number follow each other: from the first row that proves the newer one the older one is over, a row without a branch
    or ID belongs to the one whose time it lies in, and a closing before a newer one not known opened counts against
    both. A: #1 of `a` (no head ID) closed, the new #1 of `b` read (no ID, no state), a push to `a`, #2 of `a`.
    B: #1 of `a` (head 5), the new #1 of `b` (head 7) read and adopted, then closed, a push to `b`, #2 of `b`.
    C: #1 of `a` (head 5), the new #1 of `b` opened in 7, a push to `a` with the kept ID 7, #2 of `a`.
    D (the simulation's write world/306): a push to `a`, then a read of the old #1 of `b` (head 9), #2 of `a` opened,
    the new #1 of `a` adopted: the new #1 did not exist at the push, and when it was opened is not known.
    #2 takes each push."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        minutes = iter(range(60, 0, -1))

        async def at(op_type: str, params: dict[str, Any], result: dict[str, Any], head: int | None) -> str:
            return await op(ck, op_type, params, result, head=head, age=timedelta(minutes=next(minutes)))

        async def case(repo: str, steps: list[tuple[str, dict[str, Any], dict[str, Any], int | None]]) -> str:
            written = ""
            for op_type, params, result, head in steps:
                made = await at(op_type, {"repo": repo, **params}, result, head)
                written = made if op_type == "github.push" else written
            return written

        async def ask(repo: str, written: str, branch: str, head_id: int, kept: bool = False) -> int | None:
            async with ck.contexts.sessions.transaction() as conn:
                cur = await conn.execute("SELECT created_at FROM runner.operation WHERE id = %s", (written,))
                row = await cur.fetchone()
                assert row is not None
                return await store.pull_of_branch(
                    conn,
                    TASK,
                    repo,
                    branch,
                    at=row[0],
                    others=False,
                    head_repo=repo,
                    head_repo_id=head_id,
                    head_repo_kept=kept,
                )

        a = "owner/case-a"
        pushed_a = await case(
            a,
            [
                (CREATE, {"head": "a"}, {"number": 1, "id": 1001}, None),
                ("github.update_issue", {"number": 1, "state": "closed"}, {}, None),
                ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}}, None),
                ("github.push", {"branch": "a"}, {"sha": "a" * 40}, 7),
                (CREATE, {"head": "a"}, {"number": 2, "id": 2002}, 7),
            ],
        )
        b = "owner/case-b"
        pushed_b = await case(
            b,
            [
                (CREATE, {"head": "a"}, {"number": 1, "id": 1001}, 5),
                ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 7),
                (CREATE, {"head": "b"}, {"number": 1, "id": 2001, "existing": True}, 7),
                ("github.update_issue", {"number": 1, "state": "closed"}, {}, None),
                ("github.push", {"branch": "b"}, {"sha": "b" * 40}, 7),
                (CREATE, {"head": "b"}, {"number": 2, "id": 2002}, 7),
            ],
        )
        c = "owner/case-c"
        pushed_c = await case(
            c,
            [
                (CREATE, {"head": "a"}, {"number": 1, "id": 1001}, 5),
                (CREATE, {"head": "b"}, {"number": 1, "id": 2001}, 7),
                ("github.push", {"branch": "a"}, {"sha": "c" * 40, "head_repo_id_kept": True}, 7),
                (CREATE, {"head": "a"}, {"number": 2, "id": 2002}, 7),
            ],
        )
        d = "owner/case-d"
        pushed_d = await case(
            d,
            [
                ("github.push", {"branch": "a"}, {"sha": "d" * 40}, 5),
                ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 9),
                (CREATE, {"head": "a"}, {"number": 2, "id": 1002}, None),
                (CREATE, {"head": "a"}, {"number": 1, "id": 2001, "existing": True}, None),
            ],
        )
        found = (
            await ask(a, pushed_a, "a", 7),
            await ask(b, pushed_b, "b", 7),
            await ask(c, pushed_c, "a", 7, kept=True),
            await ask(d, pushed_d, "a", 5),
        )
        assert found == (2, 2, 2, 2)

    run(rig, body)


REPEATED = frozenset({"github.get_pull_request", "github.update_issue"})
"""The steps `test_a_closing_counts_against_every_pull_request_of_its_number_that_may_be_open` repeats."""


def test_a_closing_counts_against_every_pull_request_of_its_number_that_may_be_open(rig: Rig) -> None:
    """Red at develop a10e4769 (Review 2 of #4461, MERGE BLOCKER): rows of a reused number that interleave in time are
    two groups that do not follow each other, and a closing without an ID or a branch reached only the group begun
    last; the other one stayed open and took the push for good. E (the review's case): a fresh read of #1 of `a` in 7,
    a stale read of the old #1 of `b` in 5, a fresh read of `a` in 7 again, a closing, a push to `a` in 7, #2 of `a`
    opened. F: the old #1 of `a` in 5, a read of the new #1 of `b` in 7, its adoption stored without an ID of its head's
    repository, a read of `b` in 7 again, a closing, a push to `b` in 7, #2 of `b` opened: the adoption and the reads
    are two groups of one pull request. A closing counts against every pull request of its number that may be open
    then, each begun by then that no newer one ended before it; #544 (interleaved, no closing) is unchanged. #2 takes
    each push. Red at 3ec90a0b (Review 1 of #4532, MERGE BLOCKER): a reopening reached only the group begun last.
    G (the review's case): as E, then the device reopens #1 and pushes to `a` in 7 before any #2: develop at 042cda88
    links the open #1, and so does the rule, since a reopening reaches every pull request a closing then would. A
    reopening never makes one open again that is known merged (H: #1 of `a` in 5 opened and merged, interleaved with a
    read of `b` in 7, closed and reopened) or over (I: #1 of `a` in 5, then the new #1 of `b` in 7 read, closed and
    reopened): neither takes the push to `a` in 5. Each case again with every read, closing and reopening repeated so
    that the number has more than `store.ENOUGH` such rows: the reduction in SQL (`store._reduced`) answers as the full
    rows do."""
    times = store.ENOUGH // 2 + 1

    async def body(env: Any) -> None:
        ck = await ckit(env)
        moments = iter(range(1, 100_000))
        start = ck.contexts.now() - timedelta(days=1)

        async def put(repo: str, step: tuple[str, dict[str, Any], dict[str, Any], int | None]) -> str:
            op_type, params, result, head = step
            moment = next(moments)
            op_id = f"0193000e-0000-7000-8000-{moment:012d}"
            stored = {**result, "head_repo_id": head} if op_type in IDENTIFIED and head is not None else result
            async with ck.contexts.sessions.transaction() as conn:
                await conn.execute(
                    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
                    " created_at) VALUES (%s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)",
                    (
                        op_id,
                        session_id(1),
                        TASK,
                        WG,
                        ORG,
                        op_type,
                        Jsonb({"repo": repo, **params}),
                        Jsonb(stored),
                        start + timedelta(seconds=moment),
                    ),
                )
            return op_id

        async def merged(made: str) -> None:
            async with ck.contexts.sessions.transaction() as conn:
                at = start + timedelta(seconds=next(moments))
                await conn.execute(
                    "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at)"
                    " VALUES (%s, 'merged', %s, %s)",
                    (made, at, at),
                )

        async def answer(repo: str, branch: str, head_id: int, steps: list[Any], repeat: int) -> int | None:
            pushed = made = ""
            for step in steps:
                if step[0] == "merged":
                    await merged(made)
                    continue
                for _copy in range(repeat if step[0] in REPEATED else 1):
                    made = await put(repo, step)
                    pushed = made if step[0] == "github.push" else pushed
            async with ck.contexts.sessions.transaction() as conn:
                cur = await conn.execute("SELECT created_at FROM runner.operation WHERE id = %s", (pushed,))
                row = await cur.fetchone()
                assert row is not None
                return await store.pull_of_branch(
                    conn, TASK, repo, branch, at=row[0], others=False, head_repo=repo, head_repo_id=head_id
                )

        e = [
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, 7),
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 5),
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, 7),
            ("github.update_issue", {"number": 1, "state": "closed"}, {}, None),
            ("github.push", {"branch": "a"}, {"sha": "e" * 40}, 7),
            (CREATE, {"head": "a"}, {"number": 2, "id": 2002}, 7),
        ]
        f = [
            (CREATE, {"head": "a"}, {"number": 1, "id": 1001}, 5),
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 7),
            (CREATE, {"head": "b"}, {"number": 1, "id": 2001, "existing": True}, None),
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 7),
            ("github.update_issue", {"number": 1, "state": "closed"}, {}, None),
            ("github.push", {"branch": "b"}, {"sha": "f" * 40}, 7),
            (CREATE, {"head": "b"}, {"number": 2, "id": 2002}, 7),
        ]
        closed: tuple[str, dict[str, Any], dict[str, Any], int | None] = (
            "github.update_issue",
            {"number": 1, "state": "closed"},
            {},
            None,
        )
        reopened: tuple[str, dict[str, Any], dict[str, Any], int | None] = (
            "github.update_issue",
            {"number": 1, "state": "open"},
            {},
            None,
        )
        g = [*e[:4], reopened, e[4]]
        h = [
            (CREATE, {"head": "a"}, {"number": 1, "id": 1001}, 5),
            ("merged", {}, {}, None),
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 7),
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, 5),
            closed,
            reopened,
            ("github.push", {"branch": "a"}, {"sha": "a" * 40}, 5),
        ]
        i = [
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, 5),
            ("github.get_pull_request", {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 7),
            closed,
            reopened,
            ("github.push", {"branch": "a"}, {"sha": "c" * 40}, 5),
        ]
        found = (
            await answer("owner/case-e", "a", 7, e, 1),
            await answer("owner/case-f", "b", 7, f, 1),
            await answer("owner/case-e-long", "a", 7, e, times),
            await answer("owner/case-f-long", "b", 7, f, times),
        )
        assert found == (2, 2, 2, 2)
        reopenings = (
            await answer("owner/case-g", "a", 7, g, 1),
            await answer("owner/case-g-long", "a", 7, g, times),
            await answer("owner/case-h", "a", 5, h, 1),
            await answer("owner/case-h-long", "a", 5, h, times),
            await answer("owner/case-i", "a", 5, i, 1),
            await answer("owner/case-i-long", "a", 5, i, times),
        )
        assert reopenings == (1, 1, None, None, None, None)

    run(rig, body)


Step = tuple[str, dict[str, Any], dict[str, Any], int | None]
"""A row of `test_every_row_of_a_pull_request_counts_for_all_of_it`: type, params, result and the ID of the head's
repository it names; type `merged` (or `closed`) records that outcome of the creation of the step `params["of"]`."""


def test_every_row_of_a_pull_request_counts_for_all_of_it(rig: Rig) -> None:
    """Develop's answer, pinned: each case gives what develop's own rule (`develop_pull.develop_proof`) gives. The two
    extensions that closed the gaps (a) and (b) of the follow-up of #4532 did worse than develop in other histories
    (the reviews of #4598 at da68f602) and are taken out, so these gaps stay open. (a) merged_half: the recorded merge
    of an adoption stored without the ID of its head's repository, between reads that name one, reaches only the
    adoption's group, and the reads' group of the same pull request takes the push after the merge - #1, an old gap
    that stays open. (b) third: #1 of `a` in 5, read between two reads of #1 of `b` in 7 (they interleave), then #1 of
    `c` in 9; the push to `a` in 5 after it takes the first one, which the third ended - #1, an old gap that stays open;
    third_begun: a push to `c` in 9 between the reads of `a` goes to the third one, though it began only after the last
    read of `a` - #1, an old gap that stays open. closed_half: a recorded closing stays with the creation's group, and
    the reads' group takes the push - #1, as on develop."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        moments = iter(range(1, 100_000))
        start = ck.contexts.now() - timedelta(days=1)
        read = "github.get_pull_request"

        async def put(repo: str, step: Step) -> str:
            op_type, params, result, head = step
            moment = next(moments)
            op_id = f"0193000f-0000-7000-8000-{moment:012d}"
            stored = {**result, "head_repo_id": head} if op_type in IDENTIFIED and head is not None else result
            async with ck.contexts.sessions.transaction() as conn:
                await conn.execute(
                    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
                    " created_at) VALUES (%s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)",
                    (
                        op_id,
                        session_id(1),
                        TASK,
                        WG,
                        ORG,
                        op_type,
                        Jsonb({"repo": repo, **params}),
                        Jsonb(stored),
                        start + timedelta(seconds=moment),
                    ),
                )
            return op_id

        async def answer(repo: str, branch: str, head_id: int, steps: list[Step]) -> int | None:
            made: list[str] = []
            pushed = ""
            for step in steps:
                if step[0] in ("merged", "closed"):
                    async with ck.contexts.sessions.transaction() as conn:
                        at = start + timedelta(seconds=next(moments))
                        await conn.execute(
                            "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at)"
                            " VALUES (%s, %s, %s, %s)",
                            (made[step[1]["of"]], step[0], at, at),
                        )
                    made.append("")
                    continue
                made.append(await put(repo, step))
                pushed = made[-1] if step[0] == "github.push" else pushed
            async with ck.contexts.sessions.transaction() as conn:
                cur = await conn.execute("SELECT created_at FROM runner.operation WHERE id = %s", (pushed,))
                row = await cur.fetchone()
                assert row is not None
                asked: dict[str, Any] = {"at": row[0], "others": False, "head_repo": repo, "head_repo_id": head_id}
                found = await store.proof_of_branch(conn, TASK, repo, branch, **asked)
                old = await develop_proof(conn, TASK, repo, branch, **asked)
            assert (found and found[:2]) == old, (repo, found, old)
            return None if found is None else found[0]

        def seen(number: int, branch: str, head: int) -> Step:
            return (read, {"number": number}, {"head": {"ref": branch}, "state": "open"}, head)

        def push(branch: str, head: int) -> Step:
            return ("github.push", {"branch": branch}, {"sha": "d" * 40}, head)

        merged_half: list[Step] = [
            (CREATE, {"head": "a"}, {"number": 1, "id": 1001}, 5),
            seen(1, "b", 7),
            (CREATE, {"head": "b"}, {"number": 1, "id": 2001, "existing": True}, None),
            seen(1, "b", 7),
            ("merged", {"of": 2}, {}, None),
            push("b", 7),
        ]
        third = [seen(1, "a", 5), seen(1, "b", 7), seen(1, "a", 5), seen(1, "c", 9), push("a", 5)]
        third_begun = [seen(1, "a", 5), seen(1, "b", 7), push("c", 9), seen(1, "a", 5), seen(1, "c", 9)]
        # the same rows as `merged_half` but the outcome: without the creation of `a` the rows name no two pull
        # requests, form one group, and the closing before the push shuts it, on develop too
        closed_half: list[Step] = [
            (CREATE, {"head": "a"}, {"number": 1, "id": 1001}, 5),
            seen(1, "b", 7),
            (CREATE, {"head": "b"}, {"number": 1, "id": 2001, "existing": True}, None),
            seen(1, "b", 7),
            ("closed", {"of": 2}, {}, None),
            push("b", 7),
        ]
        assert await answer("owner/case-merged-half", "b", 7, merged_half) == 1  # the old gap (a) stays open
        assert await answer("owner/case-closed-half", "b", 7, closed_half) == 1
        assert await answer("owner/case-third", "a", 5, third) == 1  # the old gap (b) stays open
        assert await answer("owner/case-third-begun", "c", 9, third_begun) == 1  # the old gap (b) stays open

    run(rig, body)


READ = "github.get_pull_request"
ReviewStep = tuple[int, str, str, dict[str, Any], dict[str, Any]]
"""A row of `test_the_histories_of_the_reviews_at_da68f602_answer_as_on_develop`: its second after the start, its task
(`Y` the task that pushes, `X` another one), type, params and result (with `head_repo_id` where it names one)."""


@pytest.mark.parametrize("case", ["ends", "ends_read_first", "after", "merge_ahead"])
def test_the_histories_of_the_reviews_at_da68f602_answer_as_on_develop(rig: Rig, case: str) -> None:
    """The histories in which the reviews of #4598 at da68f602 found the rule worse than develop; each now gives #1,
    develop's answer. `ends` (both reviews): Y adopts the new #1 of `a` (ID 2001, no ID of its head's repository), X
    reads #1 of `a` in 7, Y adopts it again, X's cached read of the old #1 of `b` in 5, Y pushes `a` in 7, #2 of `a`
    opens later; a pull request that is not the neighbour ended #1 because their facts contradict, and #2 took the push.
    `ends_read_first` (Review 2): Y reads the new #1 of `a` in 7, X adopts it without an ID of its head's repository,
    Y reads it again, X's cached read of the old #1 of `b` in 5, Y pushes `a` in 7: no link. `after`: X reads the old
    #1 of `b` in 5, X adopts the new #1 of `a` without an ID, Y pushes `a` in 7, X's cached read of the old #1 again,
    Y reads #1 of `a` in 7, Y opens #2 of `a` later; the cached read delayed the beginning of Y's #1 past the push, and
    #2 took it. `merge_ahead` (Review 2): X reads the old #1 of `b` in 5 and adopts it without an ID; it is merged at
    the runner's 30 with GitHub's clock 20 s ahead (recorded at 50); the repository is made anew; Y reads the new #1 of
    `b` in 7 at 45 and pushes at 60; the merge was copied into the group of the new repository's #1, which gave no
    candidate."""
    x, y = "X", "Y"
    a_new: dict[str, Any] = {"number": 1, "id": 2001, "existing": True}
    histories: dict[str, tuple[str, list[ReviewStep], int | None]] = {
        "ends": (
            "a",
            [
                (1, y, CREATE, {"head": "a"}, a_new),
                (2, x, READ, {"number": 1}, {"head": {"ref": "a"}, "state": "open", "head_repo_id": 7}),
                (3, y, CREATE, {"head": "a"}, a_new),
                (4, x, READ, {"number": 1}, {"head": {"ref": "b"}, "state": "open", "head_repo_id": 5}),
                (5, y, "github.push", {"branch": "a"}, {"sha": "d" * 40, "head_repo_id": 7}),
                (9, y, CREATE, {"head": "a"}, {"number": 2, "id": 2002, "head_repo_id": 7}),
            ],
            None,
        ),
        "ends_read_first": (
            "a",
            [
                (1, y, READ, {"number": 1}, {"head": {"ref": "a"}, "state": "open", "head_repo_id": 7}),
                (2, x, CREATE, {"head": "a"}, a_new),
                (3, y, READ, {"number": 1}, {"head": {"ref": "a"}, "state": "open", "head_repo_id": 7}),
                (4, x, READ, {"number": 1}, {"head": {"ref": "b"}, "state": "open", "head_repo_id": 5}),
                (5, y, "github.push", {"branch": "a"}, {"sha": "d" * 40, "head_repo_id": 7}),
            ],
            None,
        ),
        "after": (
            "a",
            [
                (1, x, READ, {"number": 1}, {"head": {"ref": "b"}, "state": "open", "head_repo_id": 5}),
                (2, x, CREATE, {"head": "a"}, a_new),
                (3, y, "github.push", {"branch": "a"}, {"sha": "d" * 40, "head_repo_id": 7}),
                (4, x, READ, {"number": 1}, {"head": {"ref": "b"}, "state": "open", "head_repo_id": 5}),
                (5, y, READ, {"number": 1}, {"head": {"ref": "a"}, "state": "open", "head_repo_id": 7}),
                (9, y, CREATE, {"head": "a"}, {"number": 2, "id": 2002, "head_repo_id": 7}),
            ],
            None,
        ),
        "merge_ahead": (
            "b",
            [
                (10, x, READ, {"number": 1}, {"head": {"ref": "b"}, "state": "open", "head_repo_id": 5}),
                (20, x, CREATE, {"head": "b"}, {"number": 1, "id": 1001, "existing": True}),
                (45, y, READ, {"number": 1}, {"head": {"ref": "b"}, "state": "open", "head_repo_id": 7}),
                (60, y, "github.push", {"branch": "b"}, {"sha": "d" * 40, "head_repo_id": 7}),
            ],
            20,
        ),
    }
    branch, steps, merged = histories[case]
    repo = f"owner/review-{case.replace('_', '-')}"

    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        pushed: datetime | None = None
        async with ck.contexts.sessions.transaction() as conn:
            for second, who, op_type, params, result in steps:
                op_id = f"0193000e-0000-7000-8000-{second:012d}"
                at = start + timedelta(seconds=second)
                await conn.execute(
                    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
                    " created_at) VALUES (%s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)",
                    (
                        op_id,
                        session_id(1 if who == y else 4),
                        TASK if who == y else OTHER_TASK,
                        WG,
                        ORG,
                        op_type,
                        Jsonb({"repo": repo, **params}),
                        Jsonb(result),
                        at,
                    ),
                )
                pushed = at if op_type == "github.push" else pushed
                if merged is not None and second == merged:
                    # merged at the runner's 30, GitHub's clock 20 s ahead: the recorded time is 50
                    await conn.execute(
                        "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at)"
                        " VALUES (%s, 'merged', %s, %s)",
                        (op_id, start + timedelta(seconds=50), start + timedelta(seconds=30)),
                    )
        assert pushed is not None
        async with ck.contexts.sessions.transaction() as conn:
            asked: dict[str, Any] = {"at": pushed, "others": False, "head_repo": repo, "head_repo_id": 7}
            found = await store.proof_of_branch(conn, TASK, repo, branch, **asked)
            old = await develop_proof(conn, TASK, repo, branch, **asked)
        assert old is not None
        assert old[0] == 1
        assert found is not None
        assert found[:2] == old

    run(rig, body)


Timed = tuple[int, str, dict[str, Any], dict[str, Any] | None, str]
"""A row of `test_a_pull_request_found_again_opened_it_at_its_row_as_on_develop`: its second after the start, type,
params, result (None: an operation that ended without one) and state."""


@pytest.mark.parametrize(
    "case", ["opened_after", "opened_before", "no_time", "within_skew", "two_clocks", "stored_by_develop"]
)
def test_a_pull_request_found_again_opened_it_at_its_row_as_on_develop(rig: Rig, case: str) -> None:
    """Review 2 of #4598 at 5984e923 (`opened_after` red there) and at de3a2718: a task pushes `a` at 100, opens #1 at
    200, closes it at 210, asks to open #2 at 400 (the answer is lost, the operation fails) and finds #2 again in
    another operation at 600. That creation opened #2 at its row, as on develop (ADR-650, addendum of 2026-12-31),
    whatever its result names besides - `found_again` and GitHub's `opened_at`, keys the rule does not read, or
    neither (`stored_by_develop`): #1, the first one opened after the push, takes it; where #1 and
    the lost creation of #2 come before the push (`opened_before`), #1 is closed at it and #2, opened at 600 by its
    row, takes it. GitHub's time of #2 missing (`no_time`) or #1 stored without one (`two_clocks`) change nothing:
    the rule reads no time of GitHub. In `within_skew` the lost creation of #2 came at 105 and GitHub opened #2 at 110,
    before #1 at 200: #2 is the truth, and like develop the rule gives #1, the first one its rows show opened - the
    one case the device's rows cannot tell, kept as on develop (ADR-650, addendum of 2026-12-31)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        repo = f"owner/case-{case.replace('_', '-')}"

        def github(second: int) -> str:
            return (start + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")

        lost = {"opened_before": 30, "within_skew": 105}.get(case, 400)
        first = {"opened_before": 10, "two_clocks": 410}.get(case, 200)
        one: dict[str, Any] = {"number": 1, "id": 101, "head_repo_id": 5}
        if case != "two_clocks":
            one["opened_at"] = github(first + 1)
        again: dict[str, Any] = {"number": 2, "id": 102, "head_repo_id": 5}
        if case != "stored_by_develop":
            again["found_again"] = True
        if case != "no_time":
            again["opened_at"] = github(110 if case == "within_skew" else lost + 1)
        steps: list[Timed] = [
            (100, "github.push", {"branch": "a"}, {"sha": "d" * 40, "head_repo_id": 5}, "succeeded"),
            (first, CREATE, {"head": "a", "base": "develop"}, one, "succeeded"),
            (first + 10, "github.update_issue", {"number": 1, "state": "closed"}, {}, "succeeded"),
            (lost, CREATE, {"head": "a", "base": "develop"}, None, "failed"),
            (600, CREATE, {"head": "a", "base": "develop"}, again, "succeeded"),
        ]
        async with ck.contexts.sessions.transaction() as conn:
            for second, op_type, params, result, state in steps:
                await conn.execute(
                    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
                    " created_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        session_id(1),
                        TASK,
                        WG,
                        ORG,
                        op_type,
                        state,
                        Jsonb({"repo": repo, **params}),
                        None if result is None else Jsonb(result),
                        start + timedelta(seconds=second),
                    ),
                )
        async with ck.contexts.sessions.transaction() as conn:
            found = await store.pull_of_branch(
                conn, TASK, repo, "a", at=start + timedelta(seconds=100), others=False, head_repo=repo, head_repo_id=5
            )
        assert found == (2 if case == "opened_before" else 1), (case, found)

    run(rig, body)


@pytest.mark.parametrize("opened", [95, 105])
def test_a_sole_pull_request_found_again_near_the_push_keeps_the_push_of_its_task(rig: Rig, opened: int) -> None:
    """Review 1 of #4598 at de3a2718: task A pushes `a` at 100 and asks to open #1, which GitHub opens 5 s before or
    after the push (`opened`); the answer is lost, and A finds #1 again at 160 (GitHub's time of it in the result).
    A closes #1 at 300, and task B opens #2 of `a` at 500. The doubt of 30 s gave no link there, and after the two days
    of the delayed resolution B's #2 took A's push. Now A's own rows give #1, so the push never asks other tasks
    (`involvement._branched`), as on develop."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=3)
        repo = f"owner/case-sole-{opened}"
        github = (start + timedelta(seconds=opened)).strftime("%Y-%m-%dT%H:%M:%SZ")
        create = {"head": "a", "base": "develop"}
        # the keys of the head under review besides the number; the rule reads neither
        found: dict[str, Any] = {"number": 1, "id": 101, "head_repo_id": 5, "opened_at": github, "found_again": True}
        steps: list[tuple[int, str, str, dict[str, Any], dict[str, Any] | None, str]] = [
            (100, TASK, "github.push", {"branch": "a"}, {"sha": "d" * 40, "head_repo_id": 5}, "succeeded"),
            (opened - 1, TASK, CREATE, create, None, "failed"),
            (160, TASK, CREATE, create, found, "succeeded"),
            (300, TASK, "github.update_issue", {"number": 1, "state": "closed"}, {}, "succeeded"),
            (500, OTHER_TASK, CREATE, create, {"number": 2, "id": 102, "head_repo_id": 5}, "succeeded"),
        ]
        async with ck.contexts.sessions.transaction() as conn:
            for second, task, op_type, params, result, state in steps:
                await conn.execute(
                    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
                    " created_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        session_id(1),
                        task,
                        WG,
                        ORG,
                        op_type,
                        state,
                        Jsonb({"repo": repo, **params}),
                        None if result is None else Jsonb(result),
                        start + timedelta(seconds=second),
                    ),
                )
        at = start + timedelta(seconds=100)
        head: dict[str, Any] = {"head_repo": repo, "head_repo_id": 5}
        async with ck.contexts.sessions.transaction() as conn:
            own = await store.pull_of_branch(conn, TASK, repo, "a", at=at, others=False, **head)
            others = await store.pull_of_branch(conn, TASK, repo, "a", at=at, others=True, **head)
        assert own == 1, (opened, own)
        assert others == 2, (opened, others)  # what the push would have taken had A's rows named none

    run(rig, body)


@pytest.mark.parametrize("number", [1.5, 0])
def test_a_number_no_pull_request_has_is_no_candidate_of_a_push(rig: Rig, number: float) -> None:
    """A stored read names the branch and a number that is none: the push finds nothing by it, and the pull request a
    second read names is found beside it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        repo = f"owner/case-number-{number}"

        async def read(named: float, second: int) -> None:
            async with ck.contexts.sessions.transaction() as conn:
                await conn.execute(
                    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
                    " created_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, 'github.get_pull_request', 'succeeded',"
                    " %s, %s, %s)",
                    (
                        session_id(1),
                        TASK,
                        WG,
                        ORG,
                        Jsonb({"repo": repo, "number": named}),
                        Jsonb({"head": {"ref": "a"}, "state": "open"}),
                        start + timedelta(seconds=second),
                    ),
                )

        async def found() -> int | None:
            async with ck.contexts.sessions.transaction() as conn:
                proof = await store.proof_of_branch(
                    conn, TASK, repo, "a", at=start + timedelta(seconds=10), others=False, head_repo=repo
                )
            return None if proof is None else proof[0]

        await read(number, 1)
        assert await found() is None
        await read(7, 2)
        assert await found() == 7

    run(rig, body)


TaskStep = tuple[str, str, dict[str, Any], dict[str, Any], int | None]
"""A row of `test_a_shared_row_and_a_recovery_count_as_on_develop`: task, type,
params, result and the ID of the head's repository it names."""


@pytest.mark.parametrize("case", ["shared", "recovered", "adopted"])
def test_a_shared_row_and_a_recovery_count_as_on_develop(rig: Rig, case: str) -> None:
    """Findings A (`shared`) and D (`recovered`) of the review of #4532, both with develop's behaviour kept, and
    (`adopted`) Review 1 of #4598 at 1ab81b29: Y adopts the new #1 of `a` twice without an ID of its head's repository,
    X's stale read of the old #1 of `b` in 5 lies between, X reads #1 of `a` in 7, and Y pushes to `a` in 7. X's read
    names less than the adoptions but nothing else, so it ends nothing beyond its neighbour: the push takes #1, as on
    develop.

    (A) Task X read the old #1 of `a` in 5, task Y read #1 of `a` through the hub (no ID of the head's repository), X
    read the new #1 of `a` in 7 (the repository made anew, its creation not on this device); Y pushed to `a` in 7 and
    then opened #2. The new #1 was open at the push, so the push takes it, as on develop: Y's read, which both may
    hold, counts whole for each of them (Review 1 of #4598 at 1ab81b29 took the repair of finding A back, which gave
    the push to #2).

    (D) Two creations of #7 that name the same ID of the pull request (the session's own one found again after a lost
    answer): the second one opened it at its row, as on develop (ADR-650, addendum of 2026-12-31: the rows found again
    are judged by develop's rule), so the push after it takes #7 by that creation alone."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        moments = iter(range(1, 100_000))
        start = ck.contexts.now() - timedelta(days=1)
        read = "github.get_pull_request"

        async def answer(repo: str, branch: str, head_id: int, steps: list[TaskStep]) -> Any:
            made: list[str] = []
            pushed: tuple[str, datetime] | None = None
            async with ck.contexts.sessions.transaction() as conn:
                for task, op_type, params, result, head in steps:
                    moment = next(moments)
                    made.append(f"01930010-0000-7000-8000-{moment:012d}")
                    at = start + timedelta(seconds=moment)
                    stored = {**result, "head_repo_id": head} if op_type in IDENTIFIED and head is not None else result
                    await conn.execute(
                        "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params,"
                        " result, created_at) VALUES (%s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)",
                        (
                            made[-1],
                            session_id(1),
                            task,
                            WG,
                            ORG,
                            op_type,
                            Jsonb({"repo": repo, **params}),
                            Jsonb(stored),
                            at,
                        ),
                    )
                    pushed = (task, at) if op_type == "github.push" else pushed
            assert pushed is not None
            async with ck.contexts.sessions.transaction() as conn:
                found = await store.proof_of_branch(
                    conn, pushed[0], repo, branch, at=pushed[1], others=False, head_repo=repo, head_repo_id=head_id
                )
            return found, made

        x, y = OTHER_TASK, TASK
        if case == "shared":
            shared: list[TaskStep] = [
                (x, read, {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, 5),
                (y, read, {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, None),
                (x, read, {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, 7),
                (y, "github.push", {"branch": "a"}, {"sha": "d" * 40}, 7),
                (y, CREATE, {"head": "a"}, {"number": 2, "id": 2002}, 7),
            ]
            found, _made = await answer("owner/case-shared-read", "a", 7, shared)
            assert found is not None
            assert found[0] == 1  # the new #1, open at the push, as on develop
            return
        if case == "adopted":
            adopted: list[TaskStep] = [
                (y, CREATE, {"head": "a"}, {"number": 1, "id": 2001, "existing": True}, None),
                (x, read, {"number": 1}, {"head": {"ref": "b"}, "state": "open"}, 5),
                (y, CREATE, {"head": "a"}, {"number": 1, "id": 2001, "existing": True}, None),
                (x, read, {"number": 1}, {"head": {"ref": "a"}, "state": "open"}, 7),
                (y, "github.push", {"branch": "a"}, {"sha": "d" * 40}, 7),
            ]
            found, _made = await answer("owner/case-adopted-twice", "a", 7, adopted)
            assert found is not None
            assert found[0] == 1
            return
        recovered: list[TaskStep] = [
            (y, CREATE, {"head": "h"}, {"number": 7, "id": 70}, 5),
            (y, read, {"number": 7}, {"head": {"ref": "h"}, "state": "open"}, 5),
            (y, CREATE, {"head": "h"}, {"number": 7, "id": 70}, 5),
            (y, "github.push", {"branch": "h"}, {"sha": "d" * 40}, 5),
        ]
        found, made = await answer("owner/case-recovered", "h", 5, recovered)
        assert found is not None
        assert found[:2] == (7, (made[2],))

    run(rig, body)


def test_the_pull_request_of_a_push_is_read_from_one_snapshot(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding B of the review of #4532, red at develop 7e0b2964: #1 of `b` with more reads than `store.ENOUGH` (read
    as its classes, `store._reduced`) and a closing at 4; the push at 7, then #2 opened. Two rows stored late commit on
    another connection after `_CLASSES` read the classes and before `_PICKED` read their rows: a read by another task
    that found #1 closed at 6 (a class `_CLASSES` did not see), then a read of the task that found it open at 5 (a
    class it saw). Each statement read its own snapshot, so the push saw #1 open at 5 and took it - an answer no state
    of the store held: before both rows #1 was closed at 4, after both at 6. One snapshot for the whole resolution
    (`store.snapshot`) sees neither, and the push takes #2."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        repo = "owner/case-snapshot"
        start = ck.contexts.now() - timedelta(days=1)
        rows: list[tuple[str, str, dict[str, Any], dict[str, Any], datetime]] = []
        opened = {"head": {"ref": "b"}, "state": "open", "head_repo_id": 7}
        read = "github.get_pull_request"
        many = range(store.ENOUGH + 8)
        rows += [(TASK, read, {"number": 1}, opened, start + timedelta(milliseconds=n)) for n in many]
        rows.append((TASK, "github.update_issue", {"number": 1, "state": "closed"}, {}, start + timedelta(seconds=4)))
        pushed = start + timedelta(seconds=7)
        rows.append((TASK, "github.push", {"branch": "b", "commit_sha": "d" * 40}, {"sha": "d" * 40}, pushed))
        made = {"number": 2, "id": 2002, "head_repo_id": 7}
        rows.append((TASK, CREATE, {"head": "b", "base": "develop"}, made, start + timedelta(seconds=8)))
        late = [
            (OTHER_TASK, "github.get_issue", {"number": 1}, {"pull_request": True, "state": "closed"}, 6),
            (TASK, read, {"number": 1}, opened, 5),
        ]
        insert = (
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
            " created_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s) RETURNING id::text"
        )
        ids: list[str] = []
        async with ck.contexts.sessions.transaction() as conn:
            for task, op_type, params, result, at in rows:
                stored = (Jsonb({"repo": repo, **params}), Jsonb(result), at)
                cur = await conn.execute(insert, (session_id(1), task, WG, ORG, op_type, *stored))
                found = await cur.fetchone()
                assert found is not None
                ids.append(found[0])
        original = store._picked
        committed: list[str] = []

        async def delayed(conn: Any, *args: Any) -> Any:
            if not committed:
                for task, op_type, params, result, second in late:  # each on its own connection, committed at once
                    async with ck.contexts.sessions.transaction() as other:
                        await other.execute(
                            insert,
                            (
                                session_id(1),
                                task,
                                WG,
                                ORG,
                                op_type,
                                Jsonb({"repo": repo, **params}),
                                Jsonb(result),
                                start + timedelta(seconds=second),
                            ),
                        )
                    committed.append(op_type)
            return await original(conn, *args)

        monkeypatch.setattr(store, "_picked", delayed)
        touch = store.Touch(
            operation_id=ids[-2],
            session_id=session_id(1),
            task_id=TASK,
            wg_id=WG,
            org_id=ORG,
            type="github.push",
            params={"repo": repo, "branch": "b", "commit_sha": "d" * 40},
            result={"sha": "d" * 40, "head_repo_id": 7},
            created_at=pushed,
            attempts=0,
            waits=0,
        )
        core: involvement.Core = (ORG, frozenset(), False, frozenset())
        assert await involvement.target(ck.contexts, touch, core) == (repo, 2, "pushed")
        assert len(committed) == 2  # the late rows came between the statements of the resolution

    run(rig, body)


def test_a_read_of_a_new_pull_request_of_an_old_number_is_no_read_before(rig: Rig) -> None:
    """Finding C of the review of #4532, red at develop 7e0b2964: the session read #544 of `REPO`, which was made anew
    under the same name, and then read the new #544 (another ID of its head's repository); name and number alone
    took the second read for a read of the same pull request (`read_before`) and registered none for the new one. Now a
    read that names another ID of the head's repository or another head branch is a read of another pull request; a
    read of the new one again, or one that names neither, is a read before as ever."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        seen = {"head": {"ref": BRANCH, "sha": "a" * 40}}
        old = await op(ck, "github.get_pull_request", pull(), seen)
        new = await op(ck, "github.get_pull_request", pull(), seen, head=2002)
        again = await op(ck, "github.get_pull_request", pull(), seen, head=2002)
        other = await op(ck, "github.get_pull_request", pull(), {"head": {"ref": "other", "sha": "b" * 40}}, head=None)
        listed = await op(ck, "github.list_commits", pull())  # names neither: a read before
        assert await involvement.round(ck.contexts) == 5
        assert roles(ck) == {key: (session_id(1), tag(), "read") for key in (old, new, other)}
        found = await states(ck)
        assert (found[again], found[listed]) == ("skipped", "skipped")

    run(rig, body)


@pytest.mark.parametrize(
    ("branch", "head", "between"),
    [
        ("other", UP, "github.list_commits"),
        (BRANCH, 2002, "github.list_commits"),
        (BRANCH, 2002, "github.get_pull_request"),
    ],
    ids=["another branch", "another repository ID", "a read with the branch of both and no ID"],
)
def test_a_read_that_may_be_of_the_old_pull_request_hides_no_first_read_of_the_new_one(
    rig: Rig, branch: str, head: int, between: str
) -> None:
    """Follow-up of #4598: after the session read the old #544, a read that names neither fact (the commits), or not
    the one the two differ in, counted as a read of the new #544 too, so the first read of the new one was not
    registered. Now only a read that names that fact counts; the later reads of the new #544 are repetitions, also one
    that names neither. Red on develop at f0536cc6: the new one's first read was `skipped`."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        old = await op(ck, "github.get_pull_request", pull(), {"head": {"ref": BRANCH, "sha": "a" * 40}})
        seen = {"head": {"ref": BRANCH, "sha": "a" * 40}} if between == "github.get_pull_request" else None
        vague = await op(ck, between, pull(), seen, head=None)
        answer = {"head": {"ref": branch, "sha": "b" * 40}}
        new = await op(ck, "github.get_pull_request", pull(), answer, head=head)
        again = await op(ck, "github.get_pull_request", pull(), answer, head=head)
        listed = await op(ck, "github.list_commits", pull())
        assert await involvement.round(ck.contexts) == 5
        assert roles(ck) == {key: (session_id(1), tag(), "read") for key in (old, new)}
        found = await states(ck)
        assert [found[key] for key in (vague, again, listed)] == ["skipped"] * 3

    run(rig, body)


def test_reads_without_an_id_are_never_placed_by_a_commit(rig: Rig) -> None:
    """Review 2 of #4448: the task read the owner's #544 and a member's #545 of a fork with the same branch name through
    the hub, which names no ID of a head's repository. Neither the head a read saw nor the head the write found tells
    the repository (a fast-forward copies a commit), so the push to the repository itself takes the newest read, #545,
    as before #4403 (the open point of #4439 stays open; no owner's exemption follows from a fork's pull request).
    A write to the fork never takes a read without the fork's ID, whatever commit it saw; it waits."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.get_pull_request", pull(544), {"head": {"ref": BRANCH, "sha": "a" * 40}}, head=None)
        await op(ck, "github.get_pull_request", pull(545), {"head": {"ref": BRANCH, "sha": "c" * 40}}, head=None)
        pushed = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "b" * 40},
            {"sha": "b" * 40, "before": "a" * 40},
            head=None,
        )
        to_fork = await op(
            ck,
            "github.push",
            {"repo": REPO, "branch": BRANCH, "commit_sha": "c" * 40},
            {"sha": "c" * 40, "before": "c" * 40, "fork": MEMBER_FORK},
            head=None,
        )
        assert await involvement.round(ck.contexts) == 4
        assert roles(ck)[pushed] == (session_id(1), tag(545), "pushed")
        assert (await states(ck))[to_fork] == "pending"

    run(rig, body)


def test_an_operation_that_names_no_pull_request_is_skipped(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        skipped = [
            await op(ck, "github.comment", {"repo": REPO, "body": "x"}),
            await op(ck, "github.comment", {"repo": REPO, "number": True, "body": "x"}),
            await op(ck, "github.merge", {"number": 3}),
            await op(ck, "github.push", {"repo": REPO, "commit_sha": "a" * 40}),
            await op(ck, "github.rebase", {"repo": REPO, "branch": BRANCH, "onto": "develop"}),
            await op(ck, "github.create_pull_request", {"repo": REPO, "head": "h", "base": "b"}, {"number": 0}),
            await op(ck, "github.comment", {"repo": "no-slash", "number": 3, "body": "x"}),
        ]
        assert await involvement.round(ck.contexts) == len(skipped)
        assert await states(ck) == dict.fromkeys(skipped, "skipped")
        assert ck.store.involved == {}

    run(rig, body)


def test_registration_failures_are_retried_or_refused(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        first = await op(ck, "github.comment", pull(body="x"))

        async def again() -> int:
            async with ck.contexts.sessions.transaction() as conn:
                await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
            return await involvement.round(ck.contexts)

        ck.hub.errors = [transport_error()]
        assert await involvement.round(ck.contexts) == 1
        assert await involvement.round(ck.contexts) == 0  # waits for its backoff
        ck.hub.errors = [HubRefusal(404, "not_found")]  # the hub has not seen the operation's end yet
        assert await again() == 1
        async with ck.contexts.sessions.transaction() as conn:
            cur = await conn.execute("SELECT attempts, state FROM runner.context_pr_involvement")
            assert await cur.fetchone() == (2, "pending")
        ck.store.refuse["involve"] = (403, "forbidden")
        assert await again() == 1
        assert any(f"pr_involvement_refused code=forbidden operation_id={first}" in line for line in ck.lines)
        del ck.store.refuse["involve"]
        # a hub that fails for a long time (an outage, an older hub without the route): never given up
        second = await op(ck, "github.comment", pull(body="y"))
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute(
                "INSERT INTO runner.context_pr_involvement (operation_id, state, attempts) VALUES (%s, 'pending', 500)",
                (second,),
            )
        ck.hub.errors = [HubRefusal(503, "unavailable")]
        assert await again() == 1
        assert (await states(ck))[second] == "pending"
        assert await again() == 1
        assert (await states(ck))[second] == "done"
        # a workgroup without key waits for it
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'wg'")
        third = await op(ck, "github.comment", pull(body="z"))
        assert await involvement.round(ck.contexts) == 1
        assert any(f"pr_involvement_retry operation_id={third} key_missing" in line for line in ck.lines)

    run(rig, body)


def test_a_core_repository_names_its_pull_request_in_the_clear(rig: Rig) -> None:
    """ADR-1137 section 6: a row of a repository the hub names in `GET /v1/device/core-repos` also carries `pull` in
    the clear (compared in lower case, sent as the operation named it); every other row only the sealed tag. The list
    is read once per round with due rows, never by a round without one."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        assert await involvement.round(ck.contexts) == 0
        assert ("GET", involvement.CORE_TARGET) not in ck.hub.targets
        ck.store.core_org, ck.store.core_repos = ORG, [REPO.lower()]
        core = await op(ck, "github.comment", pull(body="x"))
        other = await op(ck, "github.comment", {"repo": "Owner/Other", "number": 3, "body": "x"})
        assert await involvement.round(ck.contexts) == 2
        assert ck.store.involved[core]["pull"] == {"repo": REPO, "number": 544}
        assert "pull" not in ck.store.involved[other]
        assert ck.hub.targets.count(("GET", involvement.CORE_TARGET)) == 1
        assert await states(ck) == {core: "done", other: "done"}

    run(rig, body)


def test_another_organizations_row_of_a_core_repository_stays_opaque(rig: Rig) -> None:
    """A device that serves several organizations names a pull request in the clear only for a row of the core
    organization the hub answers: another organization's row of a listed repository carries only its sealed tag
    (ADR-650), and a hub that names no core organization for the device gets no `pull` at all."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, [REPO.lower()]
        own = await op(ck, "github.comment", pull(body="x"))
        foreign = await op(ck, "github.comment", pull(body="y"), org=OTHER_ORG)
        assert await involvement.round(ck.contexts) == 2
        assert ck.store.involved[own]["pull"] == {"repo": REPO, "number": 544}
        assert "pull" not in ck.store.involved[foreign]
        ck.store.core_org = None
        later = await op(ck, "github.comment", pull(body="z"))
        assert await involvement.round(ck.contexts) == 1
        assert "pull" not in ck.store.involved[later]

    run(rig, body)


def test_a_pull_request_outside_the_core_repositories_names_its_head_while_the_hub_asks(rig: Rig) -> None:
    """Switch `pull_records_all_repositories`: while the hub's list names `all_repositories`, the creation of and the
    push to a pull request outside the list - also of another organization - carry `pull` with the head (the push's
    commit; for a creation the commit of the task's newest push to its branch before it); a creation without such a
    push, every other role and a listed core repository stay as before. An older hub (no field) gets no head at all.
    A first push to a new branch names the pull request opened after it; a push to a branch that has one names that
    one, also when the task opened another on it before the round."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, ["owner/core"]
        first, second = "a" * 40, "b" * 40
        before = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": first}, {"sha": first})
        opened = await op(ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, {"number": 544})
        assert await involvement.round(ck.contexts) == 2
        assert "pull" not in ck.store.involved[before]
        assert "pull" not in ck.store.involved[opened]
        ck.store.all_repositories = True
        # a first push to a new branch before its pull request is opened names the one opened after it
        fresh = "feature/fresh"
        pushed = await op(ck, "github.push", {"repo": REPO, "branch": fresh, "commit_sha": second}, {"sha": second})
        created = await op(ck, "github.create_pull_request", {"repo": REPO, "head": fresh}, {"number": 545})
        headless = await op(ck, "github.create_pull_request", {"repo": REPO, "head": "other"}, {"number": 546})
        # a push to the branch of #544, registered only after the task opened #547 on it: it names #544, of its time
        foreign = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "c" * 40}, org=OTHER_ORG)
        reopened = await op(ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, {"number": 547})
        commented = await op(ck, "github.comment", pull(body="x"))
        core = await op(ck, "github.comment", {"repo": "Owner/Core", "number": 3, "body": "x"})
        assert await involvement.round(ck.contexts) == 7
        assert ck.store.involved[pushed]["pull"] == {"repo": REPO, "number": 545, "head_sha": "b" * 40}
        assert ck.store.involved[created]["pull"] == {"repo": REPO, "number": 545, "head_sha": "b" * 40}
        assert ck.store.involved[foreign]["pull"] == {"repo": REPO, "number": 544, "head_sha": "c" * 40}
        assert ck.store.involved[reopened]["pull"] == {"repo": REPO, "number": 547, "head_sha": "c" * 40}
        assert "pull" not in ck.store.involved[headless]
        assert "pull" not in ck.store.involved[commented]
        assert ck.store.involved[core]["pull"] == {"repo": "Owner/Core", "number": 3}

    run(rig, body)


def test_a_pull_request_of_a_branch_that_was_only_created_names_the_branchs_head(rig: Rig) -> None:
    """Red before: a pull request opened from a branch of `github.create_branch` without a push named no head, so the
    hub kept no row of it. A later push or rebase of the branch decides, as before; a creation that failed and one of
    another branch or repository name none."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos, ck.store.all_repositories = ORG, ["owner/core"], True
        first, second = "a" * 40, "b" * 40

        async def branch(name: str, sha: str, repo: str = REPO, **changes: Any) -> None:
            await op(ck, "github.create_branch", {"repo": repo, "branch": name}, {"ref": name, "sha": sha}, **changes)

        async def opened(name: str, number: int) -> dict[str, Any]:
            created = await op(ck, "github.create_pull_request", {"repo": REPO, "head": name}, {"number": number})
            await involvement.round(ck.contexts)
            found: dict[str, Any] = ck.store.involved[created]
            return found

        await branch("only/created", first)
        assert (await opened("only/created", 801))["pull"] == {"repo": REPO, "number": 801, "head_sha": first}
        await branch("then/pushed", first)
        pushed = {"repo": REPO, "branch": "then/pushed", "commit_sha": second}
        await op(ck, "github.push", pushed, {"sha": second})
        assert (await opened("then/pushed", 802))["pull"] == {"repo": REPO, "number": 802, "head_sha": second}
        await branch("has/failed", first, state="failed")
        assert "pull" not in await opened("has/failed", 803)
        await branch("else/where", first, repo="owner/another")
        assert "pull" not in await opened("else/where", 804)

    run(rig, body)


def test_every_read_outside_the_core_repositories_that_showed_a_head_is_registered(rig: Rig) -> None:
    """ADR-4405: while the hub keeps the pull requests outside the core repositories, every read of one that showed a
    head is registered, as opaque as every read, also one of the same head again: the hub proves by the row which pull
    request the read of a review record was of, and only a later read may be late enough to count. The runner names the
    newest read the hub heard of. A read that showed no head, one of a core repository, and every read toward a hub that
    does not ask, counts once per session and pull request."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, ["owner/core"]

        async def read(sha: str, **params: Any) -> str:
            shown = {"head": {"ref": BRANCH, "sha": sha}}
            return await op(ck, "github.get_pull_request", {**pull(), **params}, shown)

        async def rounds(*operations: str) -> list[str]:
            assert await involvement.round(ck.contexts) == len(operations)
            found = await states(ck)
            return [found[operation] for operation in operations]

        first, second = "a" * 40, "b" * 40
        assert await rounds(await read(first), await read(second)) == ["done", "skipped"]
        ck.store.all_repositories = True
        moved, same, listed = await read("c" * 40), await read("c" * 40), await op(ck, "github.list_commits", pull())
        headless = await op(ck, "github.get_pull_request", pull(), {"state": "open"})
        assert await rounds(moved, same, listed, headless) == ["done", "done", "skipped", "skipped"]
        for registered in (moved, same):
            row = ck.store.involved[registered]
            assert (row["role"], "pull" in row, "c" * 40 in str(row)) == ("read", False, False)
        async with ck.contexts.sessions.transaction() as conn:
            assert await records.pull_read(conn, TASK, REPO, 544) == (same, "c" * 40)
        core = {"repo": "Owner/Core", "number": 3}
        assert await rounds(await read(first, **core), await read(second, **core)) == ["done", "skipped"]

    run(rig, body)


def test_an_operation_on_a_pull_request_is_unreported_until_its_round(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`store.unreported`: every succeeded operation of the task that names the pull request by its number counts until
    the hub has its registration, a creation by the number of its result; an operation of another task, one that did
    not succeed and a push, which names a branch only, do not, nor one beyond the newest `UNREPORTED_ROWS`."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        later = ck.contexts.now() + timedelta(days=36500)

        async def unreported(number: int, task: str = TASK) -> bool:
            async with ck.contexts.sessions.transaction() as conn:
                return await store.unreported(conn, task, REPO.upper(), number, since=later)

        await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": "a" * 40}, {"commits": []})
        await op(ck, "github.get_pull_request", pull(), {}, state="failed")
        assert not await unreported(544)
        await op(ck, "github.list_commits", pull())
        await op(ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH, "base": "develop"}, {"number": 545})
        assert [await unreported(number) for number in (544, 545, 546)] == [True, True, False]
        assert not await unreported(544, OTHER_TASK)
        with monkeypatch.context() as bound:
            bound.setattr(store, "UNREPORTED_ROWS", 1)
            assert [await unreported(number) for number in (544, 545)] == [False, True]
        await involvement.round(ck.contexts)
        assert [await unreported(number) for number in (544, 545)] == [False, False]

    run(rig, body)


def test_a_rebase_outside_the_core_repositories_names_its_new_head(rig: Rig) -> None:
    """Switch `pull_records_all_repositories`: a rebase that moved the branch names its new head (`result.new_sha`) for
    the pull request the task had opened on the branch at the rebase's time (#545), also when the round runs only after
    the task opened another one on the same branch (#546, `store.pull_of_branch`); a creation after it takes that head
    as the branch's newest, and a creation that names no branch and has no push or rebase before it names none. A first
    push before the creation names the pull request opened after it
    (`test_a_pull_request_outside_the_core_repositories_names_its_head_while_the_hub_asks`)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos, ck.store.all_repositories = ORG, ["owner/core"], True
        moved = "d" * 40
        created = await op(ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, {"number": 545})
        rebase = {"upstream": REPO, "branch": BRANCH, "up_to_date": False, "new_sha": moved}
        rebased = await op(ck, "github.rebase", {"repo": REPO, "branch": BRANCH, "onto": "develop"}, rebase)
        reopened = await op(ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, {"number": 546})
        unnamed = await op(ck, "github.create_pull_request", {"repo": REPO}, {"number": 547})
        assert await involvement.round(ck.contexts) == 4
        assert "pull" not in ck.store.involved[created]
        assert ck.store.involved[rebased]["role"] == "rebased"
        # #546 exists when the round runs, but was opened after the rebase: the rebase belongs to #545
        assert ck.store.involved[rebased]["pull"] == {"repo": REPO, "number": 545, "head_sha": moved}
        assert ck.store.involved[reopened]["pull"] == {"repo": REPO, "number": 546, "head_sha": moved}
        assert "pull" not in ck.store.involved[unnamed]

    run(rig, body)


def test_a_reused_branch_names_the_pull_request_of_the_push_everywhere(rig: Rig) -> None:
    """A push to a branch between two pull requests of the task on it, registered after both, names the one of its own
    time (#n): with the switch off (an older hub as well), outside the core repositories while the hub asks
    (`all_repositories`) and for a listed core repository alike (Review 2 of #4454, finding 2: only a pull request that
    could be open at the write is a candidate; #n + 1 was opened after it while #n could be open). Before, the switch
    off and a core repository named the task's newest (#n + 1)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, ["owner/core"]
        sha = "e" * 40

        async def sequence(repo: str, branch: str, number: int) -> list[str]:
            older = await op(ck, "github.create_pull_request", {"repo": repo, "head": branch}, {"number": number})
            pushed = await op(ck, "github.push", {"repo": repo, "branch": branch, "commit_sha": sha}, {"sha": sha})
            newer = await op(ck, "github.create_pull_request", {"repo": repo, "head": branch}, {"number": number + 1})
            assert await involvement.round(ck.contexts) == 3
            return [older, pushed, newer]

        def tags(ops: list[str]) -> list[str]:
            return [str(ck.store.involved[item]["tag"]) for item in ops]

        older, pushed, newer = tags(await sequence(REPO, "reused/off", 601))
        assert pushed == older != newer
        ck.store.all_repositories = True
        outside = await sequence(REPO, "reused/on", 611)
        older, pushed, newer = tags(outside)
        assert pushed == older != newer
        assert ck.store.involved[outside[1]]["pull"] == {"repo": REPO, "number": 611, "head_sha": sha}
        core = await sequence("Owner/Core", "reused/core", 621)
        older, pushed, newer = tags(core)
        assert pushed == older != newer
        assert ck.store.involved[core[1]]["pull"] == {"repo": "Owner/Core", "number": 621}

    run(rig, body)


def test_a_repository_the_installation_reaches_names_its_head_while_the_hub_asks(rig: Rig) -> None:
    """ADR-1316 D-2 with the switch `pull_records_all_repositories`: a repository of the hub's list that the
    installation only reaches (`reached`) is outside the core repositories - its push names the head and the pull
    request of its own time, as any other outside; its other roles, and every role with the switch off, name it without
    a head as before; a listed core repository stays without a head."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos, ck.store.reached = ORG, ["owner/core", REPO.lower()], [REPO.lower()]
        sha = "e" * 40
        opened = await op(ck, "github.create_pull_request", {"repo": REPO, "head": BRANCH}, {"number": 631})
        pushed = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": sha}, {"sha": sha})
        assert await involvement.round(ck.contexts) == 2
        assert ck.store.involved[opened]["pull"] == {"repo": REPO, "number": 631}
        assert ck.store.involved[pushed]["pull"] == {"repo": REPO, "number": 631}
        ck.store.all_repositories = True
        again = await op(ck, "github.push", {"repo": REPO, "branch": BRANCH, "commit_sha": sha}, {"sha": sha})
        commented = await op(ck, "github.comment", pull(body="x"))
        await op(ck, "github.create_pull_request", {"repo": "Owner/Core", "head": "c"}, {"number": 9})
        core = await op(ck, "github.push", {"repo": "Owner/Core", "branch": "c", "commit_sha": sha}, {"sha": sha})
        assert await involvement.round(ck.contexts) == 4
        assert ck.store.involved[again]["pull"] == {"repo": REPO, "number": 631, "head_sha": sha}
        assert ck.store.involved[commented]["pull"] == {"repo": REPO, "number": 544}
        assert ck.store.involved[core]["pull"] == {"repo": "Owner/Core", "number": 9}

    run(rig, body)


CREATE = "github.create_pull_request"


def test_a_branch_used_again_after_its_pull_request_was_closed_gives_the_new_one_its_head(rig: Rig) -> None:
    """The task opened #n on a branch, closed it (`github.update_issue`) and pushed to the branch again. The push names
    no closed pull request: it waits while only #n is there and, once the task opened #n + 1 on the branch, names that
    one, outside the core repositories while the hub asks (`all_repositories`) with the push's head
    (`store.pull_of_branch`, its newest known state at the push). Since Review 2 of #4439 the same holds with the
    switch off (an older hub as well) and for a listed core repository: no pull request known closed at the write
    takes it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, ["owner/core"]
        sha = "f" * 40

        async def closed_then_pushed(repo: str, branch: str, number: int) -> str:
            await op(ck, CREATE, {"repo": repo, "head": branch}, {"number": number})
            await op(ck, "github.update_issue", {"repo": repo, "number": number, "state": "closed"})
            return await op(ck, "github.push", {"repo": repo, "branch": branch, "commit_sha": sha}, {"sha": sha})

        off = await closed_then_pushed(REPO, "again/off", 701)
        assert await involvement.round(ck.contexts) == 2
        assert off not in ck.store.involved
        ck.store.all_repositories = True
        core = await closed_then_pushed("Owner/Core", "again/core", 721)
        outside = await closed_then_pushed(REPO, "again/on", 711)
        await involvement.round(ck.contexts)
        assert core not in ck.store.involved
        assert outside not in ck.store.involved
        assert (await states(ck))[outside] == "pending"
        opened = await op(ck, CREATE, {"repo": REPO, "head": "again/on"}, {"number": 712})
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")  # the wait has passed
        await involvement.round(ck.contexts)
        assert ck.store.involved[outside]["pull"] == {"repo": REPO, "number": 712, "head_sha": sha}
        assert ck.store.involved[outside]["tag"] == tag(712)
        assert ck.store.involved[opened]["pull"] == {"repo": REPO, "number": 712, "head_sha": sha}

    run(rig, body)


def test_the_store_knows_a_closed_pull_request_from_its_own_facts(rig: Rig) -> None:
    """`store.pull_of_branch` (`store._observed`), without a read of GitHub: a pull request read closed
    (`github.get_pull_request`) or with the outcome `closed` of this device's creation (`runner.pr_outcome`) at or
    before the push counts for none; one closed and reopened before it, or closed only after it, still counts."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        now = ck.contexts.now()

        async def named(branch: str) -> int | None:
            async with ck.contexts.sessions.transaction() as conn:
                return await store.pull_of_branch(
                    conn, TASK, REPO, branch, at=now, others=False, head_repo=REPO, head_repo_id=UP
                )

        async def outcome(operation: str, at: datetime) -> None:
            async with ck.contexts.sessions.transaction() as conn:
                await conn.execute(
                    "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at)"
                    " VALUES (%s, 'closed', %s, %s)",
                    (operation, at, at),
                )

        await op(ck, CREATE, {"repo": REPO, "head": "read"}, {"number": 731})
        await op(ck, "github.get_pull_request", pull(731), {"state": "closed", "head": {"ref": "read"}})
        assert await named("read") is None
        await op(ck, CREATE, {"repo": REPO, "head": "reopened"}, {"number": 732})
        await op(ck, "github.update_issue", pull(732, state="closed"))
        await op(ck, "github.update_issue", pull(732, state="open"))
        assert await named("reopened") == 732
        await outcome(await op(ck, CREATE, {"repo": REPO, "head": "mine"}, {"number": 733}), now - timedelta(seconds=5))
        assert await named("mine") is None
        await outcome(
            await op(ck, CREATE, {"repo": REPO, "head": "later"}, {"number": 734}), now + timedelta(minutes=1)
        )
        assert await named("later") == 734

    run(rig, body)


def test_a_read_issue_and_a_pull_request_found_open_are_observations_too(rig: Rig) -> None:
    """Review 2 of 1198d773: a `github.get_issue` that read the pull request closed, the only observation of its
    closure, makes the push name none (an issue that is no pull request observes nothing); a later
    `github.create_pull_request` that found the same pull request open (`existing`) supersedes the older closure, so the
    push names it again."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        now = ck.contexts.now()

        async def named(branch: str) -> int | None:
            async with ck.contexts.sessions.transaction() as conn:
                return await store.pull_of_branch(
                    conn, TASK, REPO, branch, at=now, others=False, head_repo=REPO, head_repo_id=UP
                )

        await op(ck, CREATE, {"repo": REPO, "head": "issue"}, {"number": 741})
        await op(ck, "github.get_issue", pull(741), {"state": "closed", "pull_request": True})
        assert await named("issue") is None
        await op(ck, "github.get_issue", pull(741), {"state": "open", "pull_request": False})
        assert await named("issue") is None
        await op(ck, CREATE, {"repo": REPO, "head": "found"}, {"number": 742})
        await op(ck, "github.update_issue", pull(742, state="closed"))
        assert await named("found") is None
        await op(ck, CREATE, {"repo": REPO, "head": "found"}, {"number": 742, "existing": True})
        assert await named("found") == 742

    run(rig, body)


def test_the_core_list_read_fails(rig: Rig) -> None:
    """Without the hub's list - a transport failure or any refusal - the round sends nothing, logs the failure once and
    gives every due row the backoff of a failing hub: a round right after it sends no second list read, and the rows go
    out once their delay has passed (no schedule of the device's own, never given up)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, [REPO.lower()]
        first = await op(ck, "github.comment", pull(body="x"))
        reads = ("GET", involvement.CORE_TARGET)
        ck.hub.target_errors[involvement.CORE_TARGET] = [transport_error(), HubRefusal(503, "unavailable")]
        assert await involvement.round(ck.contexts) == 1
        assert await states(ck) == {first: "pending"}
        assert ck.store.involved == {}
        # within the delay: no row is due, so no list read and no log line
        assert await involvement.round(ck.contexts) == 0
        assert ck.hub.targets.count(reads) == 1
        async with ck.contexts.sessions.transaction() as conn:
            cur = await conn.execute(
                "SELECT attempts, next_at > %s FROM runner.context_pr_involvement WHERE operation_id = %s",
                (ck.contexts.now(), first),
            )
            assert await cur.fetchone() == (1, True)
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")  # the delay has passed
        assert await involvement.round(ck.contexts) == 1
        assert ck.hub.targets.count(reads) == 2
        async with ck.contexts.sessions.transaction() as conn:
            cur = await conn.execute("SELECT attempts, state FROM runner.context_pr_involvement")
            assert await cur.fetchone() == (2, "pending")
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        retries = [line for line in ck.lines if "pr_involvement_core_repos_retry" in line]
        assert len(retries) == 2
        assert "code=" not in retries[0]
        assert retries[1].endswith("pr_involvement_core_repos_retry code=unavailable")
        assert any(
            f"pr_involvement_retry operation_id={first} core_repos code=unavailable" in line for line in ck.lines
        )
        assert await involvement.round(ck.contexts) == 1
        assert ck.store.involved[first]["pull"] == {"repo": REPO, "number": 544}
        assert await states(ck) == {first: "done"}

    run(rig, body)


@pytest.mark.parametrize(("status", "code"), [(404, "not_found"), (403, "forbidden")])
def test_a_refused_core_list_holds_the_round(rig: Rig, status: int, code: str) -> None:
    """A refusal of the list - also an older hub's `404` - is no list: the round sends nothing (the device sets no
    default, ADR-820), its rows take the backoff of a failing hub, and one log line names the refusal; with the hub's
    list they go out."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos = ORG, [REPO.lower()]
        first = await op(ck, "github.comment", pull(body="x"))
        ck.store.refuse["core"] = (status, code)
        assert await involvement.round(ck.contexts) == 1
        assert await states(ck) == {first: "pending"}
        assert ck.store.involved == {}
        held = [line for line in ck.lines if "pr_involvement_core_repos_retry" in line]
        assert len(held) == 1
        assert held[0].endswith(f"pr_involvement_core_repos_retry code={code}")
        del ck.store.refuse["core"]
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        assert await involvement.round(ck.contexts) == 1
        assert ck.store.involved[first]["pull"] == {"repo": REPO, "number": 544}

    run(rig, body)


def test_a_replayed_registration_is_done(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        first = await op(ck, "github.comment", pull(body="x"))
        ck.hub.answers["/v1/device/pr-involvement"] = [{"replayed": True}]
        assert await involvement.round(ck.contexts) == 1
        assert await states(ck) == {first: "done"}

    run(rig, body)


# --- a release pull request the CI controller opened (ADR-4675) ---

FIXED = {"org_id": ORG, "wg_id": WG, "task_id": TASK, "session_id": session_id(1)}


def test_a_release_pull_request_is_registered_with_its_head(rig: Rig) -> None:
    """Always under the same ID, so the hub answers a repetition as a replay; no operation of the device names it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.core_org, ck.store.core_repos, ck.store.all_repositories = ORG, ["owner/core"], True
        ident = involvement.release_id(session_id(1), REPO, 544)
        assert (ident[14], ident[19] in "89ab") == ("7", True)
        assert ident == involvement.release_id(session_id(1), REPO.lower(), 544)
        assert ident != involvement.release_id(session_id(1), REPO, 545)
        for _again in range(2):
            assert await involvement.release(ck.contexts, FIXED, (REPO, 544), "a" * 40) is None
        assert roles(ck) == {ident: (session_id(1), tag(), "created")}
        sent = ck.store.involved[ident]
        assert (sent["release"], sent["pull"]) == (True, {"repo": REPO, "number": 544, "head_sha": "a" * 40})
        assert any(f"release_registered id={ident}" in line for line in ck.lines)
        # a repository only reached by the installation is outside too; a core one is its reader's
        ck.store.core_repos, ck.store.reached = ["owner/core", REPO.lower()], [REPO.lower()]
        assert await involvement.release(ck.contexts, FIXED, (REPO, 546), "a" * 40) is None
        assert len(ck.store.involved) == 2
        assert await involvement.release(ck.contexts, FIXED, ("Owner/Core", 7), "a" * 40) is None
        assert len(ck.store.involved) == 2

    run(rig, body)


def test_a_release_the_hub_does_not_take_now_is_asked_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)

        async def release() -> str | None:
            return await involvement.release(ck.contexts, FIXED, (REPO, 544), "a" * 40)

        ck.store.core_org = ORG
        assert await release() == "all_repositories"
        ck.store.all_repositories = True
        ck.store.refuse["core"] = (503, "unavailable")
        assert await release() == "core_repos"
        del ck.store.refuse["core"]
        ck.hub.errors = [transport_error()]
        assert await release()
        ck.store.refuse["involve"] = (404, "not_found")
        assert await release() == "code=not_found"
        # an older hub does not know the field; one whose switch went off after the device read it refuses the field
        ck.store.refuse["involve"] = (400, "request_invalid")
        for pointer in ("", "/release"):
            ck.store.refuse_detail["involve"] = {"pointers": [pointer]}
            assert await release() == "code=request_invalid"
        assert ck.store.involved == {}
        assert not any("release_refused" in line for line in ck.lines)
        # refused for good
        ck.store.refuse["involve"] = (403, "forbidden")
        del ck.store.refuse_detail["involve"]
        assert await release() is None
        assert any("release_refused code=forbidden" in line for line in ck.lines)
        del ck.store.refuse["involve"]
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'wg'")
        assert await release() == "key_missing"

    run(rig, body)


# --- the head of a write (ADR-695, addendum of 2026-12-29) ---

HEAD = "c" * 40
BEFORE = "d" * 40
CORE: involvement.Core = (ORG, frozenset({REPO.lower(), "owner/reached"}), False, frozenset({"owner/reached"}))
TIED = {"repo": REPO, "branch": BRANCH}
FORK = "member/fork"
FORKED = {"repo": FORK, "branch": BRANCH}
ANSWER = {"org_id": ORG, "repositories": [REPO.lower(), "owner/reached"], "reached": ["owner/reached"]}


@pytest.mark.parametrize(
    ("kind", "org", "params", "result", "expected"),
    [
        ("github.push", ORG, TIED, {"sha": HEAD, "before": BEFORE}, {**TIED, "before_sha": BEFORE}),
        ("github.push", ORG, TIED, {"sha": HEAD, "before": None}, {**TIED, "before_sha": None}),  # created it
        ("github.push", ORG, TIED, {"sha": HEAD, "before": HEAD}, {**TIED, "before_sha": HEAD}),  # moved nothing
        ("github.push", ORG, TIED, {"sha": HEAD}, TIED),  # names no head before: the hub's way back breaks there
        ("github.push", ORG, TIED, {"sha": HEAD, "before": "not-a-sha"}, TIED),
        ("github.push", ORG, {**TIED, "commit_sha": HEAD}, {}, TIED),
        (
            "github.push",
            ORG,
            {**TIED, "branch": f"refs/heads/{BRANCH}"},
            {"sha": HEAD, "before": None},
            {**TIED, "before_sha": None},
        ),
        (
            "github.rebase",
            ORG,
            TIED,
            {"upstream": "owner/parent", "new_sha": HEAD, "old_sha": BEFORE},
            {**TIED, "before_sha": BEFORE},
        ),
        ("github.rebase", ORG, {"branch": BRANCH}, {"up_to_date": True}, {}),
        # Review 2 of #4172 at 1735f402, finding 1: a write into a fork is no write to the repository it belongs to
        ("github.rebase", ORG, FORKED, {"upstream": REPO, "new_sha": HEAD, "old_sha": BEFORE}, {}),
        ("github.push", ORG, TIED, {"sha": HEAD, "before": None, "fork": FORK}, {}),
        ("github.create_branch", ORG, {**TIED, "from": "main"}, {"branch": BRANCH, "sha": HEAD, "fork": FORK}, {}),
        # finding 2: a name longer than the hub keeps is cut to it, in characters
        (
            "github.push",
            ORG,
            {**TIED, "branch": "ü" * 300},
            {"sha": HEAD, "before": None},
            {**TIED, "branch": "ü" * 255, "before_sha": None},
        ),
        (
            "github.create_branch",
            ORG,
            {**TIED, "from": "main"},
            {"branch": BRANCH, "sha": HEAD},
            {**TIED, "before_sha": None},
        ),
        ("github.push", ORG, {"repo": "owner/elsewhere", "branch": BRANCH}, {"sha": HEAD}, {}),
        ("github.push", ORG, {"repo": "owner/reached", "branch": BRANCH}, {"sha": HEAD}, {}),
        ("github.push", OTHER_ORG, TIED, {"sha": HEAD}, {}),
        ("github.push", ORG, {"repo": REPO}, {"sha": HEAD}, None),  # nothing to tie: the head gets no proof
        ("github.push", ORG, TIED, {"sha": "not-a-sha"}, None),
        ("github.merge_base", ORG, {"repo": REPO, "number": 544}, {}, None),
    ],
)
def test_a_write_names_its_head_for_a_listed_core_repository(
    kind: str, org: str, params: dict[str, Any], result: dict[str, Any], expected: dict[str, Any] | None
) -> None:
    """`written` of the `succeeded` transition (`involvement.written`): the head and the head before for a listed core
    repository of the core organization, `{}` for any other repository or a rebase that moved nothing, nothing it could
    not tie."""
    found = involvement.written(kind, org, params, result, CORE)
    assert found == (expected if not expected else {**expected, "head_sha": HEAD})


class ListHub:
    """The hub's answers of `GET /v1/device/core-repos` (`involvement.core_known`), in order; a refusal is raised."""

    def __init__(self, *answers: dict[str, Any] | HubRefusal) -> None:
        self.answers, self.asked = list(answers), 0

    async def request(self, method: str, target: str) -> dict[str, Any]:
        assert (method, target) == ("GET", involvement.CORE_TARGET)
        self.asked += 1
        answer = self.answers.pop(0)
        if isinstance(answer, HubRefusal):
            raise answer
        return answer


def test_a_write_after_a_restart_reads_the_hubs_list_before_any_round() -> None:
    """Review 1 of #4172 at 983641ed: a process that has read no list yet - right after a restart, while the involvement
    loop has no work - reads it for the write itself, so the owner's final push names its head; the list then serves
    every write for `CORE_FRESH_S`, and an older one is read again."""
    lines: list[str] = []
    hub, now = ListHub(ANSWER, ANSWER), [100.0]
    assert involvement.LAST_CORE == []
    core = asyncio.run(involvement.core_known(hub, lines.append, clock=lambda: now[0]))
    assert involvement.written("github.push", ORG, TIED, {"sha": HEAD, "before": BEFORE}, core) == {
        **TIED,
        "head_sha": HEAD,
        "before_sha": BEFORE,
    }
    now[0] += involvement.CORE_FRESH_S - 1
    assert asyncio.run(involvement.core_known(hub, lines.append, clock=lambda: now[0])) == core
    assert hub.asked == 1
    now[0] += 1
    asyncio.run(involvement.core_known(hub, lines.append, clock=lambda: now[0]))
    assert (hub.asked, lines) == (2, [])


def test_without_a_fresh_list_and_without_the_hubs_answer_a_write_names_no_head() -> None:
    """The hub does not answer the read: `written` is left out (one log line) and the hub keeps no proof of the head,
    also while the process still has a list older than `CORE_FRESH_S` (Review 2 of #4172 at 1735f402, finding 5: a
    repository the hub unlisted since was named in the clear for as long as the hub stayed out of reach), and also in
    the pause after that failure (`CORE_PAUSE_S`)."""
    lines: list[str] = []
    refused = HubRefusal(503, "unavailable")
    assert asyncio.run(involvement.core_known(ListHub(refused), lines.append)) is None
    assert involvement.written("github.push", ORG, TIED, {"sha": HEAD}, None) is None
    assert lines == ["pr_involvement_written_list HubRefusal"]
    now = [10_000.0]
    involvement.CORE_FAILED.clear()
    involvement.LAST_CORE[:] = [(CORE, now[0] - involvement.CORE_FRESH_S)]
    assert asyncio.run(involvement.core_known(ListHub(refused), lines.append, clock=lambda: now[0])) is None
    now[0] += 1
    assert asyncio.run(involvement.core_known(ListHub(), lines.append, clock=lambda: now[0])) is None
    assert lines == ["pr_involvement_written_list HubRefusal"] * 2


def test_a_hung_hub_delays_one_write_by_seconds_and_no_write_for_a_minute_after() -> None:
    """Review 1 of #4172 at 526a4942, hint 2: a hub that hangs delays the write's answer by `CORE_WAIT_S` at most, and
    no write asks again for `CORE_PAUSE_S` after that failure."""

    class Hung(ListHub):
        async def request(self, method: str, target: str) -> dict[str, Any]:
            self.asked += 1
            await asyncio.sleep(3600)
            raise AssertionError("never answered")

    lines: list[str] = []
    hub, now = Hung(), [100.0]
    saved = involvement.CORE_WAIT_S
    involvement.CORE_WAIT_S = 0.01
    try:
        assert asyncio.run(involvement.core_known(hub, lines.append, clock=lambda: now[0])) is None
        now[0] += involvement.CORE_PAUSE_S - 1
        assert asyncio.run(involvement.core_known(hub, lines.append, clock=lambda: now[0])) is None
        assert hub.asked == 1
        now[0] += 1
        asyncio.run(involvement.core_known(hub, lines.append, clock=lambda: now[0]))
        assert hub.asked == 2
    finally:
        involvement.CORE_WAIT_S = saved
    assert lines == ["pr_involvement_written_list TimeoutError"] * 2


@pytest.mark.parametrize(
    ("named", "sent"),
    [([], []), (["b" * 40, "a" * 40], ["a" * 40, "b" * 40]), (None, None), (["x"], None), (["a" * 40] * 5, None)],
)
def test_a_push_names_its_boundaries_and_nothing_else_does(named: Any, sent: Any) -> None:
    """Review 1 of #4172 at 526a4942: the push's boundary commits reach the hub with `written`; a result without them,
    or with anything but at most four full SHAs, names none, so the head has no proof."""
    result: dict[str, Any] = {"sha": HEAD, "before": BEFORE, "base": "e" * 40}
    if named is not None:
        result["boundaries"] = named
    found = involvement.written("github.push", ORG, TIED, result, CORE)
    assert found is not None
    assert found.get("boundaries") == sent
    assert found.get("base_sha") == (None if sent is None else "e" * 40)


@pytest.mark.parametrize("base", [None, "not-a-sha", "absent"])
def test_boundaries_without_the_default_branchs_head_they_were_measured_against_name_none(base: Any) -> None:
    """Finding 3 of Review 2 of #4172: the hub checks the default branch's head the walk passed over against its heads
    since the branch was last rewritten; boundaries without that head would escape the check, so neither is named."""
    result: dict[str, Any] = {"sha": HEAD, "before": BEFORE, "boundaries": []}
    if base != "absent":
        result["base"] = base
    found = involvement.written("github.push", ORG, TIED, result, CORE)
    assert found == {**TIED, "head_sha": HEAD, "before_sha": BEFORE}


def test_a_round_keeps_the_hubs_list_for_the_heads(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        await op(ck, "github.comment", pull(body="x"))
        assert await involvement.round(ck.contexts) == 1
        assert len(involvement.LAST_CORE) == 1

    run(rig, body)
