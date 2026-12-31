"""ADR-695, addendum of 2026-12-31: a creation counts only for the incarnation of the pull request it created, on a real
PostgreSQL. The hub keeps one pull request per repository name and number (`hub.core_pull`), so after the repository
was replaced under the same name a creation of the old pull request - registered late after the replacement, or
registered before it - must not make the new pull request of the same number the creator's (`admins.CORE`,
`owners.ADMIN_OR_OWNER` and `owners.CORE` through `admins.creation_counts`). The device names GitHub's ID of the pull
request it created (`pull.id`); without one the hub decides by the times it can prove itself."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.automerge import admins, owners
from agent_hub.operations import limits
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import REPO, done, involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox

CoreOrg = Callable[[str | None], None]
NUMBER = 544
"""The number of the tag `involve` sends (`test_pr_involvement.TAG`)."""
OLD_REPO, NEW_REPO = 7001, 7002
"""GitHub's IDs of the repository before and after it was replaced under the same name."""
OLD_PULL, NEW_PULL = 2614790123, 2714790456
"""GitHub's IDs of the pull request #544 of the old and of the new repository."""
HOUR = timedelta(hours=1)
NOBODY = (False, False)
OWNERS = (True, True)


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@pytest.fixture
def core_org(outbox: Outbox) -> Iterator[CoreOrg]:
    state = outbox.hub.app.state
    original = state.hub

    def change(org: str | None) -> None:
        state.hub = replace(original, config=replace(original.config, core_repos_org=org))

    yield change
    state.hub = original


def owner_task(ops: Ops) -> tuple[str, str, str]:
    """A session of a task whose owner is an admin of the organization (`admins.TASK`), and the listed core repository
    of `REPO`: `(task, session, repo_id)`."""
    task, session = ops.session()
    ops.desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND kind = 'user'"
        " AND principal_id = (SELECT owner_id FROM hub.task WHERE id = %s)",
        ops.scene.org,
        task,
    )
    admin = ops.desk.rows(
        "SELECT count(*) FROM hub.org_member om JOIN hub.task t ON t.owner_id = om.principal_id"
        " WHERE t.id = %s AND om.org_id = %s AND om.role = 'admin' AND om.removed_seq IS NULL",
        task,
        ops.scene.org,
    )
    assert admin == [(1,)]
    repo_id = new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        repo_id,
        ops.scene.org,
        REPO.lower(),
        ops.hub.clock(),
    )
    return task, session, repo_id


def incarnation(ops: Ops, repo_id: str, github_id: int, pull_id: int | None, created: datetime) -> None:
    """The repository under GitHub's ID `github_id` with its pull request #544, opened on GitHub at `created`: the
    reader's row of the number (`hub.core_pull`, one per name and number, so a replacement overwrites it) and - unless
    `pull_id` is None - the mirror's row under GitHub's ID of the pull request (`hub.gh_pull`)."""
    ops.desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", github_id, repo_id)
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Change', 'someone', false, 'open', 'develop', 'feature', %s, %s, %s, 'waiting', true, false, false, %s,"
        " 'read') ON CONFLICT (repo_id, number) DO UPDATE SET created_at = EXCLUDED.created_at",
        new_id(),
        ops.scene.org,
        repo_id,
        NUMBER,
        "a" * 40,
        created,
        created,
        created,
    )
    if pull_id is None:
        return
    ops.desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, 'open', false,"
        " false, 5150, 'someone', 'feature', %s, 'develop', %s, '{}', '{}', %s, false, '{}', 1,"
        " decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, %s, %s, 'delivery')",
        pull_id,
        REPO.split("/")[0].lower(),
        github_id,
        NUMBER,
        "a" * 40,
        "b" * 40,
        created,
        created,
        created,
    )


def exempt(ops: Ops, repo_id: str) -> tuple[Any, ...]:
    """`(admins.CORE, owners.ADMIN_OR_OWNER)` of #544: whether the hub takes it for an admin's pull request, and the
    exemption the hub's own merge reads (with a creation the second is the first, without one the author's account)."""
    [found] = ops.desk.rows(
        "SELECT " + admins.CORE + ", " + owners.ADMIN_OR_OWNER + " FROM hub.core_pull p"
        " WHERE p.repo_id = %s AND p.number = %s",
        repo_id,
        NUMBER,
    )
    return tuple(found)


def pull(pull_id: int | None) -> dict[str, Any]:
    return {"repo": REPO, "number": NUMBER, **({} if pull_id is None else {"id": pull_id})}


@pytest.mark.parametrize("named", [OLD_PULL, None], ids=["with-id", "no-id-end-received-in-time"])
def test_a_creation_registered_late_after_a_replacement_is_nobody_s(
    ops: Ops, core_org: CoreOrg, named: int | None
) -> None:
    """The owner's task created old #544 and the hub received the end of its operation at once; only the registration
    of the involvement was delayed, the repository was replaced under the same name and somebody else opened new #544
    an hour later. The late row names the old pull request (or, from an older device, no ID, decided by the hub's
    receive time of the end, which lies before the new one existed): new #544 is not the owner's. An end the hub
    receives late is a gap ADR-695 names (addendum of 2026-12-31); this test does not cover it."""
    _task, session, repo_id = owner_task(ops)
    created = done(ops, session, "github.create_pull_request")  # ends at the hub's time: the old #544
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + HOUR)
    core_org(ops.scene.org)
    assert involve(ops, session, created, "created", pull=pull(named)) == (200, {"replayed": False})
    assert ops.desk.rows("SELECT role FROM hub.core_pull_task WHERE id = %s", created) == [("created",)]
    assert exempt(ops, repo_id) == NOBODY


@pytest.mark.parametrize("named", [OLD_PULL, None], ids=["with-id", "no-id-end-received-in-time"])
def test_a_registered_creation_does_not_pass_to_the_pull_request_of_a_replacement(
    ops: Ops, core_org: CoreOrg, named: int | None
) -> None:
    """The owner's creation of old #544 was registered in time and counts; then the repository was replaced and new
    #544 opened: the row stays, but it no longer makes the pull request of that number the owner's."""
    _task, session, repo_id = owner_task(ops)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, ops.hub.clock() - timedelta(seconds=10))
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(named)) == (200, {"replayed": False})
    assert exempt(ops, repo_id) == OWNERS
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + HOUR)
    assert exempt(ops, repo_id) == NOBODY


def test_a_creation_the_hub_cannot_compare_yet_counts_by_its_times_and_keeps_its_id(
    ops: Ops, core_org: CoreOrg
) -> None:
    """A rightful creation never loses the exemption for good: before the reader and the mirror know the pull request
    it counts for nothing, without the mirror by the times (GitHub's clock may run up to `admins.CREATION_SKEW` ahead),
    and by its ID once the mirror has it. The ID is kept with the row, so a later replacement inherits nothing by it
    once the mirror holds the new pull request under the repository's new GitHub ID."""
    _task, session, repo_id = owner_task(ops)
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    assert ops.desk.rows("SELECT pull_id FROM hub.core_pull_task WHERE id = %s", created) == [(NEW_PULL,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.core_pull WHERE repo_id = %s", repo_id) == [(0,)]
    incarnation(ops, repo_id, NEW_REPO, None, ops.hub.clock() + timedelta(seconds=30))
    assert exempt(ops, repo_id) == OWNERS  # no mirror yet: the times
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + timedelta(seconds=30))
    assert exempt(ops, repo_id) == OWNERS  # the mirror's ID is the row's
    incarnation(ops, repo_id, NEW_REPO + 1, None, ops.hub.clock() + HOUR)
    assert exempt(ops, repo_id) == NOBODY  # replaced, no mirror yet: the times speak against it
    incarnation(ops, repo_id, NEW_REPO + 1, NEW_PULL + 1, ops.hub.clock() - HOUR)
    assert exempt(ops, repo_id) == NOBODY  # the mirror's ID contradicts the row's, whatever the times say


def test_only_a_creation_or_adoption_names_the_id(ops: Ops, core_org: CoreOrg) -> None:
    """`pull.id` belongs to the row of a creation or adoption; any other role that names it is refused at its pointer,
    and an adoption keeps it like a creation."""
    _task, session, repo_id = owner_task(ops)
    core_org(ops.scene.org)
    read = done(ops, session, "github.get_pull_request")
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/pull/id"]}})
    assert involve(ops, session, read, "read", pull=pull(NEW_PULL)) == refused
    assert ops.desk.rows("SELECT count(*) FROM hub.core_pull_task WHERE id = %s", read) == [(0,)]
    adopted = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, adopted, "adopted", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    assert ops.desk.rows("SELECT role, pull_id FROM hub.core_pull_task WHERE id = %s", adopted) == [
        ("adopted", NEW_PULL)
    ]
    assert ops.desk.rows("SELECT count(*) FROM hub.core_pull_task WHERE repo_id = %s", repo_id) == [(1,)]
