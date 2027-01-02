"""ADR-695, addendum of 2026-12-31: a creation counts for an exemption only for the incarnation of the pull request it
created, on a real PostgreSQL. The hub keeps one pull request per repository name and number (`hub.core_pull`), so
after the repository was replaced under the same name a creation of the old pull request - registered late after the
replacement, or registered before it, also while the mirror still holds the old pull request under the old GitHub ID -
must not make the new pull request of the same number the creator's (`admins.CORE`, `owners.ADMIN_OR_OWNER` and
`owners.CORE` through `admins.creation_counts`). A row of anybody else counts against the exemption whatever pull
request it names. The device names GitHub's ID of the pull request it created (`pull.id`); without one the hub decides
by the times it can prove itself. The owner of the creating task is an admin and a merge owner of the organization
whose task published the present head (`head_proof`), so each case reads all three exemptions."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.automerge import admins, owners
from agent_hub.operations import limits
from tests.platform.hub.automerge.test_merge_owners import named
from tests.platform.hub.automerge.test_selfmerge import other_task
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import OTHER, REPO, done, involve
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
NOBODY = (False, False, False)
OWNERS = (True, True, True)
ADMINS = (True, True, False)
"""An admin's creation, but a task of somebody else wrote to it: no merge owner's pull request."""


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


def owner_task(checkpoints: Checkpoints, ops: Ops) -> tuple[str, str, str]:
    """A session of a task whose owner is an admin of the organization (`admins.TASK`) and one of its merge owners
    (`hub.org_merge_owner`, `exempt` records the head proof), and the listed core repository of `REPO`:
    `(owner, session, repo_id)`."""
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
    [(owner,)] = ops.desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    named(checkpoints, str(owner), proved=False)
    repo_id = new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        repo_id,
        ops.scene.org,
        REPO.lower(),
        ops.hub.clock(),
    )
    return str(owner), session, repo_id


def delivered(ops: Ops, repo_id: str, created: datetime) -> None:
    """The reader's row of the number (`hub.core_pull`, one per name and number, so a replacement overwrites it) names
    the pull request #544 GitHub opened at `created`, as a delivery moves it at once after a replacement: a new row by
    the author `someone`, an existing one with only GitHub's creation time changed (its author stays). The repository's
    GitHub ID moves with the next read of the repository, the mirror with the projection of a delivery, neither here
    (`incarnation` writes both)."""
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


def incarnation(
    ops: Ops, repo_id: str, github_id: int, pull_id: int | None, created: datetime, *, login: str = "someone"
) -> None:
    """The repository under GitHub's ID `github_id` with its pull request #544, opened on GitHub at `created`: the
    repository's GitHub ID as its next read stores it, the reader's row of the number (`delivered`, whose author an
    existing row keeps) and - unless `pull_id` is None - the mirror's row under GitHub's ID of the pull request
    (`hub.gh_pull`) by the author `login`, which the projection of a delivery writes, never a read."""
    ops.desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", github_id, repo_id)
    delivered(ops, repo_id, created)
    if pull_id is None:
        return
    ops.desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, 'open', false,"
        " false, 5150, %s, 'feature', %s, 'develop', %s, '{}', '{}', %s, false, '{}', 1,"
        " decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, %s, %s, 'delivery')",
        pull_id,
        REPO.split("/")[0].lower(),
        github_id,
        NUMBER,
        login,
        "a" * 40,
        "b" * 40,
        created,
        created,
        created,
    )


def held(ops: Ops, repo_id: str, pull_id: int | None) -> None:
    """The reader's row of the number names GitHub's ID `pull_id` of the present pull request, as every accepted
    delivery and read that names a usable one writes it; None for a row nothing wrote since the column exists, or whose
    newest accepted delivery or read named none (`hub.core_pull.github_id`)."""
    ops.desk.execute(
        "UPDATE hub.core_pull SET github_id = %s WHERE repo_id = %s AND number = %s", pull_id, repo_id, NUMBER
    )


BASE = "b" * 40
"""The head of the default branch the push of the proof was based on (`head_proof`)."""


def head_proof(checkpoints: Checkpoints, repo_id: str, owner: str) -> None:
    """A push of the creating task of `owner` published the present head of #544 on top of the default branch, as the
    hub keeps it (`hub.core_head_write` without boundaries, the newest read of the default branch and GitHub's answer
    that contains its base; `owners.HEAD_OWN`, as `test_merge_owners.proof`, but for the repository `repo_id`)."""
    desk = checkpoints.outbox.desk
    now = desk.hub.clock()
    desk.execute(
        "UPDATE hub.core_repo SET default_branch = 'main', ancestry_read_at = %s, ancestry_github_id = github_id,"
        " ancestry_branch = 'main', ancestry_tip = %s WHERE id = %s",
        now,
        BASE,
        repo_id,
    )
    desk.execute(
        "INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at, asked_at, contained_at)"
        " SELECT org_id, id, %s, %s, %s, %s FROM hub.core_repo WHERE id = %s ON CONFLICT (repo_id, base)"
        " DO UPDATE SET asked_at = EXCLUDED.asked_at, contained_at = EXCLUDED.contained_at",
        BASE,
        now,
        now,
        now,
        repo_id,
    )
    [(task,)] = desk.rows(
        "SELECT t.id::text FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
        " WHERE ct.repo_id = %s AND t.owner_id = %s ORDER BY t.id LIMIT 1",
        repo_id,
        owner,
    )
    desk.execute(
        "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created,"
        " boundaries, base_sha, at) SELECT %s, org_id, %s, repo_id, head, head_sha, true, '{}', %s, created_at"
        " FROM hub.core_pull WHERE repo_id = %s AND number = %s",
        new_id(),
        task,
        BASE,
        repo_id,
        NUMBER,
    )


def exempt(checkpoints: Checkpoints, repo_id: str, owner: str) -> tuple[Any, ...]:
    """`(admins.CORE, owners.ADMIN_OR_OWNER, owners.CORE)` of #544: whether the hub takes it for an admin's pull
    request, the exemption the hub's own merge reads (with a proven creation the second is the first, without one the
    author's account), and whether it is the merge owner's. A push of a task of `owner` published the present head
    first (`head_proof`), so `owners.HEAD_OWN` holds and only the rows of the pull request decide."""
    head_proof(checkpoints, repo_id, owner)
    [found] = checkpoints.outbox.desk.rows(
        "SELECT " + admins.CORE + ", " + owners.ADMIN_OR_OWNER + ", " + owners.CORE + " FROM hub.core_pull p"
        " WHERE p.repo_id = %s AND p.number = %s",
        repo_id,
        NUMBER,
    )
    return tuple(found)


def pull(pull_id: int | None) -> dict[str, Any]:
    return {"repo": REPO, "number": NUMBER, **({} if pull_id is None else {"id": pull_id})}


def written(ops: Ops, repo_id: str, task: str, *, role: str, pull_id: int | None, at: datetime) -> None:
    """A device registered the involvement `role` of a session of `task` in #544, naming `pull_id`, whose operation's
    end the hub received at `at` (the row `contexts.involvement.register` writes)."""
    operation = new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at, pull_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', %s, %s)",
        operation,
        ops.scene.org,
        repo_id,
        NUMBER,
        task,
        operation,
        role,
        at,
        pull_id,
    )


@pytest.mark.parametrize("given", [OLD_PULL, None], ids=["with-id", "no-id-end-received-in-time"])
def test_a_creation_registered_late_after_a_replacement_is_nobody_s(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg, given: int | None
) -> None:
    """The owner's task created old #544 and the hub received the end of its operation at once; only the registration
    of the involvement was delayed, the repository was replaced under the same name and somebody else opened new #544
    an hour later. The late row names the old pull request (or, from an older device, no ID, decided by the hub's
    receive time of the end, which lies before the new one existed): new #544 is not the owner's. An end the hub
    receives late is a gap ADR-695 names (addendum of 2026-12-31); this test does not cover it."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    created = done(ops, session, "github.create_pull_request")  # ends at the hub's time: the old #544
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + HOUR)
    core_org(ops.scene.org)
    assert involve(ops, session, created, "created", pull=pull(given)) == (200, {"replayed": False})
    assert ops.desk.rows("SELECT role FROM hub.core_pull_task WHERE id = %s", created) == [("created",)]
    assert exempt(checkpoints, repo_id, owner) == NOBODY


@pytest.mark.parametrize("given", [OLD_PULL, None], ids=["with-id", "no-id-end-received-in-time"])
def test_a_registered_creation_does_not_pass_to_the_pull_request_of_a_replacement(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg, given: int | None
) -> None:
    """The owner's creation of old #544 was registered in time and counts; then the repository was replaced and new
    #544 opened: the row stays, but it no longer makes the pull request of that number the owner's."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, ops.hub.clock() - timedelta(seconds=10))
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(given)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner) == OWNERS
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + HOUR)
    assert exempt(checkpoints, repo_id, owner) == NOBODY


@pytest.mark.parametrize("later", [HOUR, timedelta(seconds=30)], ids=["an-hour-later", "within-the-skew"])
def test_the_old_pull_request_s_id_does_not_count_before_the_repository_is_read_again(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg, later: timedelta
) -> None:
    """The owner's creation of old #544 names its ID and counts. The repository is replaced and a delivery stores new
    #544 in the reader's row at once, but the repository's GitHub ID and the mirror move only with the next read: the
    mirror's row of the number is still the old pull request, with the row's ID and GitHub's creation time of the old
    one. An equal ID whose times contradict the reader's is no proof, and neither are the times when the mirror holds
    the row's ID as a pull request GitHub created at another time - also when GitHub created the new one within
    `admins.CREATION_SKEW` after the hub received the end (red before: the old ID matched the old mirror row)."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, ops.hub.clock() - timedelta(seconds=10))
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(OLD_PULL)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner) == OWNERS
    delivered(ops, repo_id, ops.hub.clock() + later)
    assert exempt(checkpoints, repo_id, owner) == NOBODY


SAME_SECOND = pytest.mark.parametrize(
    ("author", "present", "expected"),
    [("another-login", None, NOBODY), ("SOMEONE", None, OWNERS), ("SOMEONE", NEW_PULL, NOBODY)],
    ids=["another-login", "the-same-login-no-id-the-gap", "the-same-login-with-the-id"],
)
"""The author of new #544, GitHub's ID of it in the reader's row, and whose it is."""


@SAME_SECOND
def test_an_old_pull_request_opened_in_the_same_second_proves_no_creation_of_another_one(
    checkpoints: Checkpoints,
    ops: Ops,
    core_org: CoreOrg,
    *,
    author: str,
    present: int | None,
    expected: tuple[bool, ...],
) -> None:
    """Follow-up of #4777 (to-do 206): the owner's creation of old #544 names its ID; the repository is replaced and a
    delivery stores new #544, which GitHub created in the same second as the old one, before the next read moves the
    repository's GitHub ID. The old mirror row passes the comparison of the times; it names the old author (`someone`),
    so it proves no creation of new #544 by another login, neither by the ID nor by the times (red on develop at
    12dfc55b: all three exemptions held). Opened by the same login, compared without case, the ID the reader keeps with
    its row tells the two apart (red before it was compared); without it in the row it is the gap ADR-695 still names
    (addendum of 2027-01-02), pinned here so that it never grows unnoticed."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    opened = ops.hub.clock() - timedelta(seconds=10)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, opened)
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(OLD_PULL)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner) == OWNERS
    ops.desk.execute(  # the delivery of new #544, created in the same second: the reader's row names its author
        "UPDATE hub.core_pull SET author = %s, created_at = %s WHERE repo_id = %s AND number = %s",
        author,
        opened,
        repo_id,
        NUMBER,
    )
    held(ops, repo_id, present)
    assert exempt(checkpoints, repo_id, owner) == expected


@SAME_SECOND
def test_the_times_prove_no_creation_of_an_old_pull_request(
    checkpoints: Checkpoints,
    ops: Ops,
    core_org: CoreOrg,
    *,
    author: str,
    present: int | None,
    expected: tuple[bool, ...],
) -> None:
    """The case above after the next read moved the repository's GitHub ID, while the mirror does not hold new #544
    yet: no mirror's row of the number is found, so the times decide, and they fit, as GitHub created both in the same
    second. The mirror still holds the row's ID as the old pull request of `someone`, so the times prove no creation of
    new #544 by another login (red without the login beside the mirror's row of the row's ID in
    `admins.creation_counts`). By the same login the ID in the reader's row tells them apart; without it, it is the gap
    ADR-695 names."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    opened = ops.hub.clock() - timedelta(seconds=10)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, opened)
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(OLD_PULL)) == (200, {"replayed": False})
    incarnation(ops, repo_id, NEW_REPO, None, opened)
    ops.desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s AND number = %s", author, repo_id, NUMBER)
    assert ops.desk.rows("SELECT count(*) FROM hub.gh_pull WHERE repository_id = %s", NEW_REPO) == [(0,)]
    held(ops, repo_id, present)
    assert exempt(checkpoints, repo_id, owner) == expected


@pytest.mark.parametrize(
    ("given", "present", "expected"),
    [
        (OLD_PULL, NEW_PULL, NOBODY),
        (OLD_PULL, None, OWNERS),
        (None, NEW_PULL, OWNERS),
        (OLD_PULL, OLD_PULL, OWNERS),
    ],
    ids=["another-id", "no-id-in-the-row-the-gap", "no-id-of-the-creation-the-gap", "the-same-id"],
)
def test_a_late_creation_the_mirror_never_held_is_compared_with_the_reader_s_id(
    checkpoints: Checkpoints,
    ops: Ops,
    core_org: CoreOrg,
    *,
    given: int | None,
    present: int | None,
    expected: tuple[bool, ...],
) -> None:
    """The mirror never held the pull request the creation names, and the hub received the end an hour after GitHub
    created the present #544, so nothing but the times is left to compare, and they fit. The ID in the reader's row
    decides: another one is no proof (red before it was compared), the same one, or none on either side, leaves the
    decision to the times."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    core_org(ops.scene.org)
    incarnation(ops, repo_id, NEW_REPO, None, ops.hub.clock() - HOUR)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(given)) == (200, {"replayed": False})
    assert ops.desk.rows("SELECT count(*) FROM hub.gh_pull") == [(0,)]
    held(ops, repo_id, present)
    assert exempt(checkpoints, repo_id, owner) == expected


def test_an_equal_id_in_the_reader_s_row_gives_no_proof_by_itself(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg
) -> None:
    """A hub of the version before the column stores new #544 over the reader's row and leaves the ID of the old one in
    it. The creation of old #544 names that ID, but GitHub's creation time in the mirror's row of it is not the
    reader's: not proven, as without the ID."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, ops.hub.clock() - timedelta(seconds=10))
    held(ops, repo_id, OLD_PULL)
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(OLD_PULL)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner) == OWNERS
    delivered(ops, repo_id, ops.hub.clock() + HOUR)
    assert exempt(checkpoints, repo_id, owner) == NOBODY


def test_a_known_id_the_mirror_contradicts_proves_nothing_also_by_another_login(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg
) -> None:
    """The owner's creation names an ID the mirror never held (old #544); the mirror holds the present #544 with the
    reader's creation time under another ID, opened by another login than the reader's author, and GitHub created it
    within `admins.CREATION_SKEW` after the hub received the end. The login takes no part in finding the mirror's row,
    so its ID still contradicts the row's and the times decide nothing: not proven (red with the login in the join of
    the mirror's row: the other login hid that row, and the times proved the creation)."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(OLD_PULL)) == (200, {"replayed": False})
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + timedelta(seconds=30), login="another-login")
    assert ops.desk.rows("SELECT count(*) FROM hub.gh_pull WHERE id = %s", OLD_PULL) == [(0,)]
    assert exempt(checkpoints, repo_id, owner) == NOBODY


def test_the_creator_of_the_replacement_counts_against_a_creation_of_the_old_pull_request(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg
) -> None:
    """Both creators together: the owner, an admin, created old #544 with its ID; the repository is replaced, a delivery
    stores new #544 before the next read moves the repository's GitHub ID, and a member's task created new #544 with
    its ID. Before, the old mirror row matched the owner's ID and the member's row was dropped, so all three
    exemptions held; the member's creation counts against every one, and the owner's speaks for none."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, ops.hub.clock() - timedelta(seconds=10))
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(OLD_PULL)) == (200, {"replayed": False})
    delivered(ops, repo_id, ops.hub.clock() + HOUR)
    member = other_task(checkpoints, admin=False)
    written(ops, repo_id, member, role="created", pull_id=NEW_PULL, at=ops.hub.clock() + HOUR)
    assert exempt(checkpoints, repo_id, owner) == NOBODY
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + HOUR)
    assert exempt(checkpoints, repo_id, owner) == NOBODY  # read again: still the member's


@pytest.mark.parametrize(
    ("role", "named_id", "since", "mirrored", "expected"),
    [
        ("created", OLD_PULL, timedelta(0), True, NOBODY),
        ("created", None, -HOUR, True, NOBODY),
        ("created", OLD_PULL, -HOUR, False, NOBODY),
        ("adopted", OLD_PULL, -HOUR, True, ADMINS),
        ("adopted", NEW_PULL, timedelta(0), True, ADMINS),
    ],
    ids=["other-id", "times-before", "no-mirror", "old-adoption", "current-adoption"],
)
def test_a_row_of_somebody_else_counts_against_the_exemption_whatever_it_names(
    checkpoints: Checkpoints,
    ops: Ops,
    core_org: CoreOrg,
    *,
    role: str,
    named_id: int | None,
    since: timedelta,
    mirrored: bool,
    expected: tuple[bool, bool, bool],
) -> None:
    """The owner's creation of the present #544 is proven, by its ID or, without the mirror, by the times. A member's
    task also created or took over the pull request, and its row names another ID, names none and lies before the pull
    request existed, or has no mirror to compare: in doubt it is the present pull request's, so a creation makes it
    no admin's and nobody's, and an adoption, old or current, makes it no merge owner's (red before for every row the
    comparison dropped: all three exemptions held)."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL if mirrored else None, ops.hub.clock() - timedelta(seconds=10))
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner) == OWNERS
    member = other_task(checkpoints, admin=False)
    written(ops, repo_id, member, role=role, pull_id=named_id, at=ops.hub.clock() + since)
    assert exempt(checkpoints, repo_id, owner) == expected


def test_a_creation_the_hub_cannot_compare_yet_counts_by_its_times_and_keeps_its_id(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg
) -> None:
    """A rightful creation never loses the exemption for good: before the reader and the mirror know the pull request
    it counts for nothing, without the mirror by the times (GitHub's clock may run up to `admins.CREATION_SKEW` ahead),
    and by its ID once the mirror has it. The ID is kept with the row, so a later replacement inherits nothing by it
    once the mirror holds the new pull request under the repository's new GitHub ID."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    assert ops.desk.rows("SELECT pull_id FROM hub.core_pull_task WHERE id = %s", created) == [(NEW_PULL,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.core_pull WHERE repo_id = %s", repo_id) == [(0,)]
    incarnation(ops, repo_id, NEW_REPO, None, ops.hub.clock() + timedelta(seconds=30))
    assert exempt(checkpoints, repo_id, owner) == OWNERS  # no mirror yet: the times
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + timedelta(seconds=30))
    assert exempt(checkpoints, repo_id, owner) == OWNERS  # the mirror's ID is the row's
    incarnation(ops, repo_id, NEW_REPO + 1, None, ops.hub.clock() + HOUR)
    assert exempt(checkpoints, repo_id, owner) == NOBODY  # replaced, no mirror yet: the times speak against it
    incarnation(ops, repo_id, NEW_REPO + 1, NEW_PULL + 1, ops.hub.clock() - HOUR)
    assert exempt(checkpoints, repo_id, owner) == NOBODY  # the mirror's ID contradicts the row's, whatever the times


@pytest.mark.parametrize(
    ("given", "mirrored", "expected"),
    [(OLD_PULL, True, NOBODY), (OLD_PULL, False, NOBODY), (None, True, OWNERS)],
    ids=["with-id-the-new-one-mirrored", "with-id-only-the-old-one-mirrored", "no-id-the-gap"],
)
def test_a_creation_whose_end_and_row_both_arrive_late(
    checkpoints: Checkpoints,
    ops: Ops,
    core_org: CoreOrg,
    *,
    given: int | None,
    mirrored: bool,
    expected: tuple[bool, ...],
) -> None:
    """The owner's task created old #544 three hours ago, which the mirror holds, and its device went offline before it
    reported the end of the operation; the repository was replaced under the same name and somebody else opened new
    #544 an hour ago; now the hub receives the end and then the involvement row. With the old pull request's ID the
    creation is not proven, whether the mirror holds new #544 already (the IDs differ) or only old #544 (the mirror
    holds the row's ID as a pull request GitHub created at another time). Without an ID only the times decide, and the
    end the hub received after new #544 existed is taken for its creation: the gap ADR-695 names (addendum of
    2026-12-31), pinned here so that it never grows unnoticed."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, OLD_REPO, OLD_PULL, ops.hub.clock() - 3 * HOUR)
    core_org(ops.scene.org)
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL if mirrored else None, ops.hub.clock() - HOUR)
    created = done(ops, session, "github.create_pull_request")  # the end the hub receives now
    assert involve(ops, session, created, "created", pull=pull(given)) == (200, {"replayed": False})
    assert ops.desk.rows(
        "SELECT ct.at = o.finished_at, ct.at > p.created_at FROM hub.core_pull_task ct JOIN hub.operation o"
        " ON o.id = ct.operation_id JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
        " WHERE ct.id = %s",
        created,
    ) == [(True, True)]
    assert exempt(checkpoints, repo_id, owner) == expected


def test_an_equal_id_proves_the_creation_whatever_the_times(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg
) -> None:
    """The creation names the ID of the present #544, which the mirror holds with the reader's creation time; the hub
    received the end an hour before GitHub's creation time, which the times alone would never take for its creation
    (clocks further apart than `admins.CREATION_SKEW`). The ID wins: all three exemptions hold."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() + HOUR)
    assert ops.desk.rows(
        "SELECT ct.at < p.created_at - " + admins.CREATION_SKEW + " FROM hub.core_pull_task ct JOIN hub.core_pull p"
        " ON p.repo_id = ct.repo_id AND p.number = ct.number WHERE ct.id = %s",
        created,
    ) == [(True,)]
    assert exempt(checkpoints, repo_id, owner) == OWNERS


def test_only_a_creation_or_adoption_names_the_id(checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg) -> None:
    """`pull.id` belongs to the row of a creation or adoption; any other role that names it is refused at its pointer,
    and an adoption keeps it like a creation."""
    _owner, session, repo_id = owner_task(checkpoints, ops)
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


def test_an_adoption_that_turns_out_to_be_the_creation_is_raised_once(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg
) -> None:
    """A device registers a find as adopted while it does not know yet which session opened the pull request, and the
    same operation as created when it does: the row takes the role, one more task link names the creation, and the
    creation counts from then on. The way back, and another pull request under the operation's ID, stay refused."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() - timedelta(seconds=10))
    core_org(ops.scene.org)
    found = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, found, "adopted", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner)[0] is False  # taken over: nobody's creation yet
    conflict = (409, {"error": "id_conflict"})
    assert involve(ops, session, found, "created", tag=OTHER, pull=pull(NEW_PULL)) == conflict
    assert involve(ops, session, found, "created", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner) == OWNERS
    assert involve(ops, session, found, "created", pull=pull(NEW_PULL)) == (200, {"replayed": True})
    assert involve(ops, session, found, "adopted", pull=pull(NEW_PULL)) == conflict
    assert ops.desk.rows("SELECT role FROM hub.pr_involvement WHERE id = %s", found) == [("created",)]
    assert ops.desk.rows(
        "SELECT role, pull_id, id = operation_id FROM hub.core_pull_task WHERE operation_id = %s ORDER BY role", found
    ) == [("adopted", NEW_PULL, True), ("created", NEW_PULL, False)]


def test_a_find_of_somebody_else_s_task_counts_before_it_is_decided_who_opened_it(
    checkpoints: Checkpoints, ops: Ops, core_org: CoreOrg
) -> None:
    """The owner's task created #544, and a member's task found it open without knowing who opened it: registered as
    adopted at once, it is no merge owner's pull request from that row on; decided to be the member's creation, it is
    nobody's."""
    owner, session, repo_id = owner_task(checkpoints, ops)
    incarnation(ops, repo_id, NEW_REPO, NEW_PULL, ops.hub.clock() - timedelta(seconds=10))
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull(NEW_PULL)) == (200, {"replayed": False})
    assert exempt(checkpoints, repo_id, owner) == OWNERS
    task, other = ops.session()
    found = done(ops, other, "github.create_pull_request")
    for role, expected in (("adopted", ADMINS), ("created", NOBODY)):
        # the scene's one device writes for its owner; the task is the member's while the exemption is read
        ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", owner, task)
        assert involve(ops, other, found, role, pull=pull(NEW_PULL)) == (200, {"replayed": False})
        ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", ops.scene.reader.id, task)
        assert exempt(checkpoints, repo_id, owner) == expected
