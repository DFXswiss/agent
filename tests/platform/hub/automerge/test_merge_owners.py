"""U-HUB-automerge (ADR-695, addendum of 2026-12-28; `agent_hub.automerge.owners`, `agent_hub.automerge.unlinked`): the
hub merges a finished pull request of a merge owner of the organization at once - from a task the owner started or,
without a task, from the owner's own confirmed GitHub account - without the holds `not_admin`, `not_eligible` and
`protected_path`; everything else still holds it, and everybody else, another admin too, keeps the rules of before. A
pull request of an owner that no task links is ordered by the hub's own pass, again only after a refusal that passes,
and why it waits is audited. A push of anybody else's task makes a pull request nobody's, and only a present head that
a recorded push of the owner's task published counts (`named` records one, ADR-695, addendum of 2026-12-29). The
setting is read by every member and changed by an admin, never by a session.

Red on the old state: no setting, no fact `from_owner`; an admin's pull request that changed a protected path waited for
a person, and a pull request without a link was never decided by itself (#3810, #3790, #3772, #3755)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

import agent_hub
from agent_hub.audit import chain, readwait
from agent_hub.automerge import asked as merge_asked
from agent_hub.automerge import conditions, hubdecide, owners, store, unlinked
from agent_hub.automerge.conditions import Conditions, Facts, first_missing
from agent_hub.crypto.ids import uuid7
from agent_hub.db import pool as db_pool
from agent_hub.mergepolicy import engine
from agent_hub.merging import executor, policy
from agent_hub.merging import requests as merge_requests
from agent_hub.merging.policy import Pinned
from agent_hub.operations import readying
from agent_hub.prflow import live, plan
from tests.platform.hub.automerge.support import NUMBER, creation, sha_of
from tests.platform.hub.automerge.test_decision import HEAD, NEW_HEAD, OTHER_FACTS, facts, setting
from tests.platform.hub.automerge.test_executor_handover import (
    Outage,
    cancelled_at_the_last_read,
    outlast,
    request_of,
)
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, requests
from tests.platform.hub.automerge.test_merge_orders import admin_session_agent, owner
from tests.platform.hub.automerge.test_selfmerge import (
    OTHER,
    UNCLASSED,
    fresh_memory,
    members,
    other_task,
    pull_of,
    recorded,
    switched,
)
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.core.test_read_log_wait import audit_lock_held, waiting_rows
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.merging.support import Engine, ask, grant
from tests.platform.hub.operations.test_readying_register import CLEAN, EveryOrg, Fixed
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7

__all__ = ["fresh_memory", "owner", "recorded"]  # the fixtures this module takes from its neighbours

PROTECTED = {**UNCLASSED, "protected": True}
"""A head in no class that changes a protected path: only a person merged it before the addendum."""
ACCOUNT = 4711
"""The GitHub account ID of the owner's own account in the tests of (b)."""


@pytest.fixture(autouse=True)
def fresh_told() -> Iterator[None]:
    """Nothing another test of this process left, and nothing left for the next one: also no ask for `mergestore`."""
    unlinked.TOLD.clear()
    unlinked.LEFT.clear()
    merge_asked.ASKED.clear()
    yield
    unlinked.TOLD.clear()
    unlinked.LEFT.clear()
    merge_asked.ASKED.clear()


def creator(checkpoints: Checkpoints) -> str:
    """The person whose task created the link's pull request."""
    [(person,)] = checkpoints.outbox.desk.rows(
        "SELECT t.owner_id::text FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
        " WHERE ct.number = %s AND ct.role = 'created'",
        NUMBER,
    )
    return str(person)


def named(checkpoints: Checkpoints, person: str, *, ended: bool = False, proved: bool = True) -> None:
    """`person` is a merge owner of the desk's organization, or was one (`ended`), as an admin's save stores it; with
    `proved` a recorded push of a task of that person published the scene's present head (`proof`)."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at, ended_at)"
        " VALUES (%s, %s, %s, now(), CASE WHEN %s THEN now() END)",
        desk.org,
        person,
        checkpoints.scene.admin.id,
        ended,
    )
    if proved:
        proof(checkpoints, person)


def proof(checkpoints: Checkpoints, person: str, *, number: int = NUMBER) -> str:
    """A push of a task of `person` - its task of the pull request, else a new one - created the branch at the present
    head of the pull request `number`, as the hub keeps it from the push's `succeeded` transition
    (`hub.core_head_write`, no boundaries: every commit besides the default branch is the task's, `owners.HEAD_OWN`);
    the task."""
    desk = checkpoints.outbox.desk
    found = desk.rows(
        "SELECT t.id::text FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
        " WHERE ct.number = %s AND t.owner_id = %s ORDER BY t.id LIMIT 1",
        number,
        person,
    )
    if found:
        task = str(found[0][0])
    else:
        task = str(uuid7())
        desk.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', now(), now(), now())",
            task,
            desk.org,
            desk.wg,
            person,
        )
    base = on_line(checkpoints, number=number)
    desk.execute(
        "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created,"
        " boundaries, base_sha, at)"
        " SELECT %s, %s, %s, repo_id, head, head_sha, true, '{}', %s, created_at FROM hub.core_pull WHERE number = %s",
        str(uuid7()),
        desk.org,
        task,
        base,
        number,
    )
    return task


BASE = "b" * 40
"""The head of the scene's default branch the walks of the proofs passed over (`base_sha`)."""


def on_line(checkpoints: Checkpoints, *, number: int = NUMBER, sha: str = BASE, rewritten: bool = False) -> str:
    """The scene's repository has a default branch (`main` unless it names one) and GitHub's answer of the hub's newest
    read, begun at the hub's clock, named `sha` its tip and contained in it (`hub.core_repo.ancestry_*` and
    `hub.core_default_answer`, ADR-695 addendum of 2026-12-30), with the heads an answer before named, unless the
    default branch was `rewritten`; `sha`."""
    desk = checkpoints.outbox.desk
    repo = "(SELECT repo_id FROM hub.core_pull WHERE number = %s)"
    desk.execute(
        "UPDATE hub.core_repo SET default_branch = COALESCE(default_branch, 'main'),"
        f" github_id = COALESCE(github_id, 4242) WHERE id = {repo}",
        number,
    )
    desk.execute(
        "UPDATE hub.core_repo SET ancestry_read_at = %s, ancestry_github_id = github_id,"
        f" ancestry_branch = default_branch, ancestry_tip = %s WHERE id = {repo}",
        desk.hub.clock(),
        sha,
        number,
    )
    if rewritten:
        desk.execute(f"DELETE FROM hub.core_default_answer WHERE repo_id = {repo}", number)
    desk.execute(
        "INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at, asked_at, contained_at)"
        f" SELECT r.org_id, r.id, %s, %s, %s, %s FROM hub.core_repo r WHERE r.id = {repo}"
        " ON CONFLICT (repo_id, base) DO UPDATE SET asked_at = EXCLUDED.asked_at, contained_at = EXCLUDED.contained_at",
        sha,
        desk.hub.clock(),
        desk.hub.clock(),
        desk.hub.clock(),
        number,
    )
    return sha


def again() -> None:
    """A new process, as after the release: the sweep's memory is empty."""
    hubdecide.WAITING.clear()
    unlinked.TOLD.clear()
    unlinked.LEFT.clear()


# ------------------------------------------------------------------ the conditions (no database)

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
FINISHED = Facts(
    head_key="h",
    facts_key="f",
    open=True,
    draft=False,
    fork=False,
    draft_hold="none",
    base_listed=True,
    base_release=False,
    base_default=True,
    base_excluded=False,
    base_release_rule=False,
    guard="success",
    review2="clean",
    checks="success",
    migrations="success",
    mergeable=True,
    changes_requested=False,
    criteria=True,
    protected=True,
    approvals=0,
    named_checks="none",
    head_at=NOW,
    change_class="none",
    review1="clean",
    head_release=False,
    wording=True,
    merge_methods=("squash",),
    from_owner=True,
    rules_files="none",
)
"""A finished head of an owner's pull request of nobody admin (`from_admin` false) in no class that changes a protected
path."""


def missing(found: Facts, terms: Conditions | None = None) -> str | None:
    return first_missing(found, terms or Conditions(), NOW, enabled=True, account=True)


def test_an_owner_lifts_exactly_the_three_holds() -> None:
    names = [name for name, _test in conditions.CHECKS]
    assert set(owners.LIFTED) <= set(names)
    assert missing(FINISHED) is None
    nobody = replace(FINISHED, from_owner=False)
    assert missing(nobody) == "not_admin"
    assert missing(replace(nobody, from_admin=True)) == "not_eligible"
    assert missing(replace(nobody, from_admin=True, change_class="tests")) == "protected_path"
    assert missing(replace(FINISHED, from_owner="yes")) == "not_admin"  # type: ignore[arg-type]  # exactly True


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"waits_for": True}, "waits_for"),
        ({"earlier_open": True}, "earlier_open"),
        ({"no_change_yet": True}, "no_change_yet"),
        ({"draft": True}, "draft"),
        ({"fork": True}, "fork"),
        ({"base_release": True}, "release_base"),
        ({"base_default": True, "base_listed": False}, "release_base"),
        ({"base_default": False, "base_listed": False}, "base_not_allowed"),  # a stacked pull request: never lifted
        ({"draft_hold": "held"}, "draft_hold"),
        ({"guard": "failure"}, "guard"),
        ({"review1": "missing"}, "review1"),
        ({"review2": "defects"}, "review2"),
        ({"review2": "missing"}, "review2"),
        ({"checks": "failure"}, "checks"),
        ({"mergeable": False}, "not_mergeable"),
        ({"changes_requested": True}, "changes_requested"),
        ({"wording": False}, "pr_text"),
        ({"criteria": False}, "merge_criteria"),
        ({"rules_files": "mixed"}, "rules_mixed"),  # ADR-4767: no owner lifts the rules documents
        ({"rules_files": None}, "files_unread"),
        ({"rules_files": "only"}, "rules_release"),
        ({"merge_methods": ()}, "merge_method"),
    ],
)
def test_everything_else_still_holds_an_owners_pull_request(changed: dict[str, Any], reason: str) -> None:
    assert missing(replace(FINISHED, **changed)) == reason


def test_a_switch_that_is_off_and_a_missing_account_still_hold_it() -> None:
    assert first_missing(FINISHED, Conditions(), NOW, enabled=False, account=True) == "workgroup_off"
    assert first_missing(FINISHED, Conditions(), NOW, enabled=True, account=False) == "no_merge_account"


# ------------------------------------------------------------------ a pull request of a task (a)


@pytest.mark.parametrize("on", [True, False])
def test_an_owners_waiting_link_is_merged_by_the_sweep_after_the_release(checkpoints: Checkpoints, on: bool) -> None:
    """A link that waits `protected_path` (and, with the switch `hub_self_merge` off, `not_eligible`) is decided again
    by the hub's sweep once its person is named, without a new event (the addendum's "After the release")."""
    switched(checkpoints, facts(**PROTECTED), on=on)
    assert hub_pass(checkpoints) == 0
    named(checkpoints, creator(checkpoints))
    again()
    assert hub_pass(checkpoints) == 1
    assert (requests(checkpoints), request_of(checkpoints)[1]) == (1, "auto_merge")


@pytest.mark.parametrize("who", ["nobody", "another admin", "ended"])
def test_everybody_else_keeps_the_rules_of_before(checkpoints: Checkpoints, who: str) -> None:
    switched(checkpoints, facts(**PROTECTED))
    if who == "another admin":
        named(checkpoints, checkpoints.scene.admin.id)
        assert checkpoints.scene.admin.id != creator(checkpoints)
    elif who == "ended":
        named(checkpoints, creator(checkpoints), ended=True)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_a_named_member_merges_nothing(checkpoints: Checkpoints) -> None:
    """A row counts only while its person is an admin: a member named stays `not_admin`."""
    switched(checkpoints, facts(**PROTECTED))
    members(checkpoints)
    named(checkpoints, creator(checkpoints))
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


@pytest.mark.parametrize(
    "held",
    [
        "off",
        "frozen",
        "conflict",
        "review2",
        "review2_missing",
        "checks",
        "changes_requested",
        "fork",
        "release",
        "base_not_allowed",
    ],
)
def test_everything_else_still_holds_the_merge(checkpoints: Checkpoints, held: str) -> None:
    changes: dict[str, dict[str, Any]] = {
        "base_not_allowed": {"base_listed": False, "base_default": False},
        "conflict": {"mergeable": False},
        "review2": {"review2": "defects"},
        "review2_missing": {"review2": "missing"},
        "checks": {"checks": "failure"},
        "changes_requested": {"changes_requested": True},
        "fork": {"fork": True},
        "release": {"base_release": True},
    }
    switched(checkpoints, facts(**PROTECTED, **changes.get(held, {})))
    named(checkpoints, creator(checkpoints))
    desk = checkpoints.outbox.desk
    if held == "off":
        assert setting(checkpoints, "off")[0] == 200
    elif held == "frozen":
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = true",
            desk.org,
            checkpoints.scene.admin.id,
        )
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_an_owners_draft_is_taken_out_of_draft_and_a_draft_hold_stands(
    checkpoints: Checkpoints, recorded: list[str]
) -> None:
    switched(checkpoints, facts(**PROTECTED, draft=True))
    assert hub_pass(checkpoints) == 0
    assert recorded == []  # an admin's draft that changes a protected path stayed a draft
    named(checkpoints, creator(checkpoints))
    again()
    hub_pass(checkpoints)
    assert len(recorded) == 1


def test_a_persons_draft_hold_stands_for_an_owner(checkpoints: Checkpoints, recorded: list[str]) -> None:
    switched(checkpoints, facts(**PROTECTED, draft=True, draft_hold="held"))
    named(checkpoints, creator(checkpoints))
    assert hub_pass(checkpoints) == 0
    assert recorded == []


# ------------------------------------------------------------------ written by somebody else (Review 1 of #3829)


def worker(checkpoints: Checkpoints, who: str) -> str:
    """A second task: of a member, of another admin, or of the owner (whose task created the pull request)."""
    task = other_task(checkpoints, admin=who != "member")
    if who == "owner":
        checkpoints.outbox.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", creator(checkpoints), task)
    return task


@pytest.mark.parametrize(
    ("who", "role", "merged"),
    [
        ("member", "pushed", 0),
        ("member", "rebased", 0),
        ("member", "resolved_conflicts", 0),
        ("another admin", "pushed", 0),
        ("owner", "pushed", 1),  # the owner's own second task
        ("member", "reviewed", 1),  # no writing role: it wrote nothing to the branch
        ("member", "commented", 1),
    ],
)
def test_a_push_of_somebody_else_makes_it_nobodys(checkpoints: Checkpoints, who: str, role: str, merged: int) -> None:
    """A pull request counts as the owner's only while no row of a writing role names a task of anybody else: a member's
    or another admin's push brings back the protected path (red on the state of Review 1: only `created` was read)."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    repo, _number = pull_of(checkpoints)
    creation(checkpoints, str(repo), worker(checkpoints, who), role=role)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


@pytest.mark.parametrize(("who", "merged"), [("member", 0), ("owner", 1)])
def test_of_several_creating_tasks_one_of_anybody_else_makes_it_nobodys(
    checkpoints: Checkpoints, who: str, merged: int
) -> None:
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    repo, _number = pull_of(checkpoints)
    creation(checkpoints, str(repo), worker(checkpoints, who))
    assert hub_pass(checkpoints) == merged


def assessed(checkpoints: Checkpoints) -> tuple[bool, str | None]:
    """What the merge executor reads for its own last check of the one request (`engine._ROW`, live `holds.FACTS`), and
    the first condition its inputs miss (`engine.inputs_of`, the facts and conditions of the assessment)."""
    desk = checkpoints.outbox.desk
    ident = request_of(checkpoints)[0]
    with desk.hub.pool.connection() as connection:
        row = connection.execute(engine._ROW, (ident,)).fetchone()
    assert row is not None
    pinned = Pinned(str(ident), OTHER, NUMBER, "develop", sha_of(HEAD), engine.VERSION, 0)
    inputs, _origin = engine.inputs_of(tuple(row), pinned, desk.hub.clock())
    assert inputs.facts is not None
    found = first_missing(inputs.facts, inputs.conditions, desk.hub.clock(), enabled=True, account=True)
    return row[5].get(owners.FROM_OWNER) is True, found


@pytest.mark.parametrize("change", ["a members push", "the owner demoted"])
def test_a_change_between_the_hand_over_and_the_write_holds_the_request(checkpoints: Checkpoints, change: str) -> None:
    """The executor's own last check reads whose it is live: a member's push, or the owner's demotion, after the hub
    handed the head over makes the assessment refuse it."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    assert hub_pass(checkpoints) == 1
    assert assessed(checkpoints) == (True, None)
    if change == "a members push":
        repo, _number = pull_of(checkpoints)
        creation(checkpoints, str(repo), worker(checkpoints, "member"), role="pushed")
    else:
        checkpoints.outbox.desk.execute(
            "UPDATE hub.org_member SET role = 'member' WHERE principal_id = %s", creator(checkpoints)
        )
    assert assessed(checkpoints) == (False, "protected_path" if change == "a members push" else "not_admin")


# ------------------------------------------------------------------ the owner's own account (b)


def mirrored(checkpoints: Checkpoints, *, earlier: timedelta | None) -> None:
    """The mirror's row of the number under the repository's GitHub ID 9001, authored by `ACCOUNT` (login `the-owner`):
    the present pull request, which GitHub created at the reader's time (`hub.core_pull.created_at`), as the projection
    of its delivery writes it (`agent_hub.ghmirror.projector`; a read of the repository writes no mirror row), or -
    `earlier` before it - an older pull request of the same number, from before the repository was replaced under the
    same name, which the mirror keeps under the old GitHub ID until the next successful read of the repository moves
    `hub.core_repo.github_id`."""
    repo, _number = pull_of(checkpoints)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) SELECT 424242, 'dfxswiss', 9001,"
        " c.number, 'open', false, false, %s, 'the-owner', 'feature', %s, 'develop', %s, '{}', '{}',"
        " c.created_at - %s, false, '{}', 1, decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1,"
        " now(), now(), 'delivery' FROM hub.core_pull c WHERE c.repo_id = %s AND c.number = %s",
        ACCOUNT,
        sha_of(HEAD),
        "b" * 40,
        earlier or timedelta(0),
        str(repo),
        NUMBER,
    )
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.gh_pull WHERE id = 424242") == [(1,)]


def authored(
    checkpoints: Checkpoints,
    owner_role: psycopg.Connection[Any],
    case: str,
    *,
    earlier: timedelta | None = None,
    login: str = "The-Owner",
) -> None:
    """The pull request's author on GitHub is the account `ACCOUNT`, which the admin named it confirmed as their own
    (`case`): `confirmed`, `unconfirmed`, `shared` (another person confirmed it too) or `members task` (a member's task
    created the pull request through the owner's account). In every case but `members task` no task created it. With
    `earlier` the mirror's row is the older pull request of the number (`mirrored`). The reader's row names `login` as
    the author (`hub.core_pull.author`): the mirror's login in another case, unless a test names another one."""
    desk, admin = checkpoints.outbox.desk, checkpoints.scene.admin.id
    repo, number = pull_of(checkpoints)
    desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s AND number = %s", login, str(repo), number)
    if case == "members task":
        members(checkpoints)
    else:
        owner_role.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER")
        owner_role.execute("UPDATE hub.core_pull_task SET role = 'read' WHERE number = %s", (NUMBER,))
        owner_role.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER")
    desk.execute("UPDATE hub.core_repo SET github_id = 9001 WHERE id = %s", str(repo))
    mirrored(checkpoints, earlier=earlier)
    desk.execute(
        "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at)"
        " VALUES (%s, %s, now(), CASE WHEN %s THEN now() END)",
        admin,
        ACCOUNT,
        case != "unconfirmed",
    )
    if case == "shared":
        desk.execute(
            "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at)"
            " VALUES (%s, %s, now(), now())",
            checkpoints.scene.writer.id,
            ACCOUNT,
        )
    named(checkpoints, admin)


@pytest.mark.parametrize(("case", "merged"), [("confirmed", 1), ("unconfirmed", 0), ("shared", 0), ("members task", 0)])
def test_an_owners_own_account_counts_only_confirmed_alone_and_without_a_task(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], case: str, merged: int
) -> None:
    switched(checkpoints, facts(**PROTECTED), repo=OTHER)
    authored(checkpoints, owner_role, case)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


@pytest.mark.parametrize("earlier", [timedelta(hours=1), timedelta(seconds=1)], ids=["an-hour", "a-second"])
def test_the_author_of_an_older_pull_request_of_the_number_counts_for_nobody(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], earlier: timedelta
) -> None:
    """The repository was replaced under the same name and somebody else opened the present pull request of the number;
    until the next read of the repository the mirror still holds the old pull request under the old GitHub ID, and its
    author is the owner's confirmed account. No task created the present one and the owner's task published its head
    (`HEAD_OWN` holds), so only the author decides: the old pull request's author says nothing about the present one,
    which keeps the protected path (red before: `owners.AUTHOR` read the mirror's row by its number alone and the
    hub merged it)."""
    switched(checkpoints, facts(**PROTECTED), repo=OTHER)
    authored(checkpoints, owner_role, "confirmed", earlier=earlier)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


@pytest.mark.parametrize(
    ("login", "merged"),
    [("somebody-else", 0), ("THE-OWNER", 1)],
    ids=["another-login", "the-same-login-in-another-case"],
)
def test_an_older_pull_request_of_the_number_opened_in_the_same_second_counts_only_by_the_same_login(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], login: str, merged: int
) -> None:
    """Follow-up of #4777 (to-do 208): the repository was replaced under the same name, and somebody else opened the
    present pull request of the number in the same second as the old one, which the mirror still holds under the old
    GitHub ID with the owner's confirmed account as its author. GitHub's creation times have whole seconds, so the old
    row passes the comparison of the times; the reader's row names the present author (`hub.core_pull.author`), so the
    old row counts only where it names the same login, compared without case (red on develop at 12dfc55b for another
    login: the old author made the present pull request the owner's and the hub merged it)."""
    switched(checkpoints, facts(**PROTECTED), repo=OTHER)
    authored(checkpoints, owner_role, "confirmed", login=login)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


@pytest.mark.parametrize(
    ("present", "merged"),
    [(515151, 0), (424242, 1), (None, 1)],
    ids=["another-id", "the-same-id", "no-id"],
)
def test_the_author_of_another_pull_request_by_the_same_login_counts_for_nobody(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], present: int | None, merged: int
) -> None:
    """GitHub gives a login that was given up to another account, so an equal login and creation time do not prove that
    the mirror's row, whose account the owner confirmed, is the present pull request. GitHub's ID of the present one in
    the reader's row (`hub.core_pull.github_id`) tells them apart (red before it was compared: the hub merged it); the
    ID of the mirror's row, or none in the reader's, leaves the decision to the time and the login."""
    switched(checkpoints, facts(**PROTECTED), repo=OTHER)
    authored(checkpoints, owner_role, "confirmed")
    repo, number = pull_of(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET github_id = %s WHERE repo_id = %s AND number = %s", present, str(repo), number
    )
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


@pytest.mark.parametrize("admin", [False, True], ids=["a member", "another admin"])
def test_a_push_of_somebody_else_to_the_owners_own_pull_request_makes_it_nobodys(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], admin: bool
) -> None:
    """The account way (b) as the task way: a member's or another admin's task that pushed to it holds it."""
    switched(checkpoints, facts(**PROTECTED), repo=OTHER)
    authored(checkpoints, owner_role, "confirmed")
    repo, _number = pull_of(checkpoints)
    pusher = other_task(checkpoints, admin=admin)
    if admin:  # the scene's admin is the owner here: another admin pushes
        person = str(uuid7())
        desk = checkpoints.outbox.desk
        desk.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
            " VALUES (%s, %s, 'user', 'admin', 0)",
            desk.org,
            person,
        )
        desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", person, pusher)
    creation(checkpoints, str(repo), pusher, role="pushed")
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_the_owners_own_task_that_pushed_to_their_own_pull_request_keeps_it_theirs(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any]
) -> None:
    switched(checkpoints, facts(**PROTECTED), repo=OTHER)
    authored(checkpoints, owner_role, "confirmed")
    repo, _number = pull_of(checkpoints)
    creation(checkpoints, str(repo), other_task(checkpoints, admin=True), role="pushed")  # the scene's admin's task
    assert hub_pass(checkpoints) == 1


@pytest.fixture
def owner_role(owner: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    """The owner's connection to the database (`owner` is a helper of the merge orders here)."""
    return owner


# ------------------------------------------------------------------ without a link


def unlink(checkpoints: Checkpoints, *, closed: bool = True) -> None:
    """The task of the link is closed (no link auto-merge would still take), or open again; the organization's default
    workgroup is the scene's, whose switch and merge account `ready` set."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.org SET default_wg = %s WHERE id = %s", desk.wg, desk.org)
    desk.execute(
        "UPDATE hub.task SET state = %s, closed_at = CASE WHEN %s THEN now() END"
        " WHERE id IN (SELECT task_id FROM hub.core_pull_task WHERE number = %s)",
        "closed" if closed else "idle",
        closed,
        NUMBER,
    )


def held_rows(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = checkpoints.outbox.desk.rows(
        "SELECT detail ->> 'reason', detail ->> 'merged_by', target_kind FROM hub.audit WHERE action = %s ORDER BY seq",
        unlinked.AUDIT,
    )
    return [tuple(row) for row in rows]


def test_an_owners_pull_request_without_a_link_is_ordered_once_per_head(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 1
    _ident, origin, _kind, _state, key, repo, number, base = request_of(checkpoints)
    assert (origin, key, repo, number, base) == ("owner", key_of(), OTHER, NUMBER, "develop")
    again()
    assert hub_pass(checkpoints) == 0  # the head was asked for
    unlink(checkpoints, closed=False)  # a link appears later: it orders nothing for the same head
    again()
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1


def key_of(attempt: int = 1, number: int = NUMBER) -> str:
    """The key of the `attempt`-th request of this path for the scene's head on the pull request `number`."""
    return unlinked.key_of(OTHER, number, sha_of(HEAD), attempt)


def owner_requests(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = checkpoints.outbox.desk.rows(
        "SELECT origin, idempotency_key, state FROM hub.merge_request ORDER BY idempotency_key"
    )
    return [tuple(row) for row in rows]


def ended(checkpoints: Checkpoints, state: str, reason: str) -> None:
    """The executor ended the live request of the head with `reason`."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = %s, reason = %s, ended_at = now(), updated_at = now()"
        " WHERE state IN ('queued', 'running')",
        state,
        reason,
    )


def test_the_sql_of_the_refusals_is_the_link_paths() -> None:
    lasting = {word.strip(" '") for word in unlinked.LASTING.strip("()").split(",")}
    assert lasting == set(store.HEAD_REFUSALS)
    assert int(unlinked._REFUSALS) == store.MAX_REFUSALS
    passing = {word.strip(" '") for word in unlinked.PASSING.strip("()").split(",")}
    assert passing == set(merge_requests.PASSING_ENDS)


@pytest.mark.parametrize("reason", sorted(merge_requests.PASSING_ENDS))
def test_a_request_github_gave_no_answer_uses_up_none_of_the_head(checkpoints: Checkpoints, reason: str) -> None:
    """GitHub fails for a while: every ended request lets the next one follow with a key of its own, also beyond
    `MAX_REFUSALS` (red before: the third one stopped the head for good)."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    for attempt in range(1, store.MAX_REFUSALS + 3):
        again()
        assert hub_pass(checkpoints) == 1
        assert ("owner", key_of(attempt), "queued") in owner_requests(checkpoints)
        ended(checkpoints, "failed", reason)


def test_a_write_and_reads_that_failed_use_up_none_of_the_head(checkpoints: Checkpoints) -> None:
    """Follow-up of #4697, without a link: the executor carries each request through a write that timed out, two failed
    reads and one that shows no merge (`outlast`). Red before: each ended `attempts_exhausted`, and the third one
    stopped the head for good."""
    judge, writer = Engine(), Outage(answer="unclear")
    policy.configure(assessor=judge)
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    for attempt in range(1, store.MAX_REFUSALS + 3):
        on_line(checkpoints)  # the reader goes on meanwhile: its answers and facts stay fresh
        finished(checkpoints, facts(**PROTECTED))
        again()
        assert hub_pass(checkpoints) == 1
        assert ("owner", key_of(attempt), "queued") in owner_requests(checkpoints)
        assert outlast(checkpoints, judge, writer) == ("failed", "read_failed", executor.MAX_ATTEMPTS)
    assert len(owner_requests(checkpoints)) == store.MAX_REFUSALS + 2


def test_a_cancel_during_the_last_answered_read_stops_the_head(checkpoints: Checkpoints) -> None:
    """Review 2 of #4825, without a link: two requests of the head ended counted, and the third one is cancelled while
    its last read runs (`cancelled_at_the_last_read`). Red before: it ended `read_failed`, which counts nothing, and
    the next pass asked for the cancelled head again."""
    judge, writer = Engine(), Outage(answer="unclear")
    policy.configure(assessor=judge)
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    for attempt in range(1, store.MAX_REFUSALS + 1):
        again()
        assert hub_pass(checkpoints) == 1
        assert ("owner", key_of(attempt), "queued") in owner_requests(checkpoints)
        if attempt < store.MAX_REFUSALS:
            ended(checkpoints, "failed", "attempts_exhausted")
    cancelled_at_the_last_read(checkpoints, judge, writer)
    on_line(checkpoints)  # the reader went on meanwhile: its answers and facts are fresh
    finished(checkpoints, facts(**PROTECTED))
    again()
    assert hub_pass(checkpoints) == 0
    assert len(owner_requests(checkpoints)) == store.MAX_REFUSALS


@pytest.mark.parametrize("reason", ["policy_changed", "assessment_unavailable", "assessment_failed", "switch_off"])
def test_a_refusal_that_passes_lets_a_new_request_follow_at_most_three_times(
    checkpoints: Checkpoints, reason: str
) -> None:
    """Red on the state of Review 1: one refusal of any reason stopped the head for good (the unique index)."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    for attempt in range(1, store.MAX_REFUSALS + 1):
        again()
        assert hub_pass(checkpoints) == 1
        assert ("owner", key_of(attempt), "queued") in owner_requests(checkpoints)
        ended(checkpoints, "refused", reason)
    again()
    assert hub_pass(checkpoints) == 0  # bounded: no loop
    assert len(owner_requests(checkpoints)) == store.MAX_REFUSALS


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("refused", "stale_head"),
        ("refused", "github_refused"),
        ("refused", "checks_not_green"),
        ("cancelled", "cancelled"),
    ],
)
def test_a_lasting_refusal_stops_the_head(checkpoints: Checkpoints, state: str, reason: str) -> None:
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 1
    ended(checkpoints, state, reason)
    again()
    assert hub_pass(checkpoints) == 0
    unlink(checkpoints, closed=False)  # a link appearing later orders nothing for that head either
    again()
    assert hub_pass(checkpoints) == 0
    assert len(owner_requests(checkpoints)) == 1


def asked(checkpoints: Checkpoints) -> None:
    """A person with a grant asks for the merge of the scene's head: the hub's queued request gives way."""
    writer = checkpoints.scene.writer
    grant(checkpoints, writer.id, repo=OTHER)  # refused where the person holds it already
    status, body = ask(checkpoints, writer, NUMBER, repo=OTHER, head_sha=sha_of(HEAD))
    assert status == 200, body


def test_a_request_that_gave_way_lets_the_head_be_asked_again(checkpoints: Checkpoints) -> None:
    """ADR-1660 section 4: the person's request that took the place of the hub's ends by a grant that ended. While it
    lives nothing is asked beside it, afterwards the next pass asks once, however often that happens (red before: both
    the hub's cancelled request and the person's ended one stopped the head for good)."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    for attempt in range(1, store.MAX_REFUSALS + 2):
        again()
        assert hub_pass(checkpoints) == 1
        assert ("owner", key_of(attempt), "queued") in owner_requests(checkpoints)
        again()
        assert hub_pass(checkpoints) == 0
        asked(checkpoints)
        again()
        assert hub_pass(checkpoints) == 0
        assert ("owner", key_of(attempt), "cancelled") in owner_requests(checkpoints)
        ended(checkpoints, "refused", "grant_revoked")
    unlink(checkpoints, closed=False)  # a link that appears later orders the head as well
    again()
    assert hub_pass(checkpoints) == 1
    assert [row[0] for row in owner_requests(checkpoints)].count("auto_merge") == 1


@pytest.mark.parametrize(
    ("state", "reason", "stopped"),
    [
        ("cancelled", "cancelled", False),  # the person's cancel of the request that took the place
        ("refused", "github_refused", False),
        ("refused", "grant_revoked", True),  # a person had cancelled the hub's own request before
    ],
)
def test_a_persons_cancel_or_a_lasting_refusal_after_a_request_gave_way_stops_the_head(
    checkpoints: Checkpoints, state: str, reason: str, stopped: bool
) -> None:
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 1
    asked(checkpoints)
    ended(checkpoints, state, reason)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET cancel_requested = %s WHERE origin = 'owner'", stopped
    )
    again()
    assert hub_pass(checkpoints) == 0


def test_a_links_request_that_gave_way_leaves_the_head_to_this_path_once_its_task_closed(
    checkpoints: Checkpoints,
) -> None:
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    assert hub_pass(checkpoints) == 1
    asked(checkpoints)
    ended(checkpoints, "refused", "grant_revoked")
    unlink(checkpoints)
    again()
    assert hub_pass(checkpoints) == 1
    assert ("owner", key_of(), "queued") in owner_requests(checkpoints)


def test_a_link_after_a_refusal_that_passes_orders_the_head(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 1
    ended(checkpoints, "refused", "policy_changed")
    unlink(checkpoints, closed=False)
    again()
    assert hub_pass(checkpoints) == 1
    assert sorted(origin for origin, _key, _state in owner_requests(checkpoints)) == ["auto_merge", "owner"]


def test_a_locked_queue_is_audited_as_a_wait_for_the_hub(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`busy` (the executor's queue was locked when the pass asked) passes by itself: the next pass asks again. Red
    before: it was audited as a wait for a person (`merged_by` `person`)."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)

    def locked(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise psycopg.errors.LockNotAvailable("lock timeout")

    with monkeypatch.context() as patched:
        patched.setattr(merge_requests, "enqueue_automatic", locked)
        assert hub_pass(checkpoints) == 0
    assert held_rows(checkpoints) == [("busy", "hub", "pull")]
    again()
    assert hub_pass(checkpoints) == 1  # the next pass asks again
    assert owner_requests(checkpoints) == [("owner", key_of(), "queued")]


DRAFT = facts(**PROTECTED, draft=True)
"""The finished draft the hub's own pass takes out of draft."""


def unlinked_draft(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """A merge owner's finished draft without a link (`DRAFT`), whose head the hub's facts and its writer let pass."""
    monkeypatch.setattr(Fixed, "found", CLEAN)
    monkeypatch.setattr(readying, "FactsAssessor", Fixed)
    monkeypatch.setattr(live, "WRITER", [EveryOrg(True)])
    switched(checkpoints, DRAFT)
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)


def readies(checkpoints: Checkpoints, found: dict[str, Any] = DRAFT) -> int:
    """The hub Readies recorded after another pass on new facts `found`."""
    on_line(checkpoints)
    finished(checkpoints, found)
    again()
    assert hub_pass(checkpoints) == 0  # a Ready is no hand-over
    [(count,)] = checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.core_pull_intent WHERE kind = 'ready' AND mode = 'hub'"
    )
    return int(count)


def end_ready(checkpoints: Checkpoints, outcome: str) -> None:
    """The hub's writer ended the newest Ready with `outcome`."""
    desk = checkpoints.outbox.desk
    [(org, key), *_older] = desk.rows(
        "SELECT org_id, key FROM hub.core_pull_intent WHERE kind = 'ready' ORDER BY recorded_at DESC, id DESC"
    )
    for found in ("claimed", outcome):
        desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            str(uuid7()),
            org,
            key,
            found,
            desk.hub.clock(),
        )


def drafted(checkpoints: Checkpoints, to: str) -> None:
    """The reader recorded that the pull request's draft state changed to `to`, a second after what came before."""
    desk = checkpoints.outbox.desk
    desk.hub.clock.advance(1)
    repo, _number = pull_of(checkpoints)
    desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, %s, %s, 'draft', %s, %s, 'read')",
        str(uuid7()),
        desk.org,
        str(repo),
        NUMBER,
        desk.hub.clock(),
        "false" if to == "true" else "true",
        to,
    )


def test_a_ready_without_a_link_waits_longer_after_each_failure_that_passes(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub fails for a while and no link's state marks the head readied: each pass, also one on new facts, leaves the
    Ready that waits alone, and after a failure that passes by itself the next one follows only after
    `plan.unsent_wait`, beyond `MAX_ATTEMPTS` too; one that was written is the last while the reader records no change
    back to draft. Red before: every pass recorded another Ready of the draft."""
    unlinked_draft(checkpoints, monkeypatch)
    clock = checkpoints.outbox.desk.hub.clock
    outage = 2 * readying.MAX_ATTEMPTS
    assert plan.unsent_wait(1).total_seconds() == 60
    for attempt in range(1, outage + 1):
        assert readies(checkpoints) == attempt
        clock.advance(30)  # the wait counts from the failure, not from the record of the Ready
        assert readies(checkpoints) == attempt  # it still waits for the hub's writer
        end_ready(checkpoints, "refused:github_502")
        clock.advance(plan.unsent_wait(attempt).total_seconds() - 1)
        assert readies(checkpoints) == attempt
        clock.advance(1)
    assert readies(checkpoints) == outage + 1
    end_ready(checkpoints, "done")
    clock.advance(3600)
    assert readies(checkpoints) == outage + 1


def test_a_written_ready_without_a_link_is_repeated_once_the_head_is_a_draft_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub readied a head, another head was pushed and the pull request became a draft again: back at the first
    head it gets one more Ready, which waits, passes and is final as the first one, at most `MAX_ATTEMPTS` in all. Red
    before: the first written Ready held every later one of the head for good."""
    unlinked_draft(checkpoints, monkeypatch)
    clock = checkpoints.outbox.desk.hub.clock
    other = {**DRAFT, "head_key": NEW_HEAD, "facts_key": OTHER_FACTS}  # no proven push: this path leaves it alone
    for attempt in range(1, readying.MAX_ATTEMPTS + 1):
        assert readies(checkpoints) == attempt
        assert readies(checkpoints) == attempt  # it waits for the hub's writer, whatever was written before
        end_ready(checkpoints, "done")
        drafted(checkpoints, "false")
        assert readies(checkpoints) == attempt  # out of draft is no way back
        assert readies(checkpoints, other) == attempt
        drafted(checkpoints, "true")
    assert readies(checkpoints) == readying.MAX_ATTEMPTS  # bounded: no loop
    clock.advance(3600)
    assert readies(checkpoints) == readying.MAX_ATTEMPTS


def test_a_failed_ready_after_a_written_one_is_repeated_as_the_first(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the change back to draft the newer Ready is judged on its own: one that failed for a reason that passes
    waits `plan.unsent_wait` and is then repeated, though an older one of the head was written; a person's draft hold
    still ends it all."""
    unlinked_draft(checkpoints, monkeypatch)
    clock = checkpoints.outbox.desk.hub.clock
    assert readies(checkpoints) == 1
    end_ready(checkpoints, "done")
    drafted(checkpoints, "false")
    drafted(checkpoints, "true")
    assert readies(checkpoints) == 2
    end_ready(checkpoints, "refused:github_502")
    clock.advance(plan.unsent_wait(1).total_seconds() - 1)
    assert readies(checkpoints) == 2
    clock.advance(1)
    monkeypatch.setattr(Fixed, "found", replace(CLEAN, ready_hold="held"))
    assert readies(checkpoints) == 2
    monkeypatch.setattr(Fixed, "found", CLEAN)
    assert readies(checkpoints) == 3


def test_a_written_ready_that_is_final_is_audited_as_a_wait_for_a_person(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub wrote the Ready and the reader still shows the draft without a change back to it (a draft that ended and
    came back between two reads): once the reader had its time, a person goes on; a recorded change back to draft
    brings the hub's next Ready. Red before: the audit said `draft` and `hub` for good."""
    unlinked_draft(checkpoints, monkeypatch)
    clock = checkpoints.outbox.desk.hub.clock
    assert readies(checkpoints) == 1
    end_ready(checkpoints, "done")
    clock.advance(readying.CLAIM_WINDOW.total_seconds() - 1)
    assert readies(checkpoints) == 1
    assert held_rows(checkpoints)[-1] == ("draft", "hub", "pull")
    clock.advance(1)
    assert readies(checkpoints) == 1
    assert held_rows(checkpoints)[-1] == ("ready_final", "person", "pull")
    drafted(checkpoints, "false")
    drafted(checkpoints, "true")
    assert readies(checkpoints) == 2
    assert held_rows(checkpoints)[-1] == ("draft", "hub", "pull")


def test_used_up_attempts_of_a_ready_are_audited_as_a_wait_for_a_person(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After `MAX_ATTEMPTS` Readies that ended without the write the hub records no further one of the head. Red
    before: the audit said `draft` and `hub`."""
    unlinked_draft(checkpoints, monkeypatch)
    for attempt in range(1, readying.MAX_ATTEMPTS + 1):
        assert readies(checkpoints) == attempt
        assert held_rows(checkpoints)[-1] == ("draft", "hub", "pull")
        end_ready(checkpoints, "refused:graphql_error")
        checkpoints.outbox.desk.hub.clock.advance(1)
    assert readies(checkpoints) == readying.MAX_ATTEMPTS
    assert held_rows(checkpoints)[-1] == ("attempts_exhausted", "person", "pull")


def test_every_reason_a_person_goes_on_from_waits_for_a_person() -> None:
    assert unlinked.WAITS_FOR_THE_HUB.isdisjoint(readying.PERSON_GOES_ON.values())


WAITING = 11
"""More pull requests that wait than one pass decides (`unlinked.PER_PASS`)."""


def copies(checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], count: int) -> None:
    """`count` more open pull requests of the owner without a link, each built after the scene's one and each held by
    a failed check; the scene's own one is finished and built first."""
    repo, _number = pull_of(checkpoints)
    owner_role.execute(
        "UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 second' WHERE repo_id = %s AND number = %s",
        (str(repo), NUMBER),
    )
    owner_role.execute("ALTER TABLE hub.core_pull DISABLE TRIGGER USER")
    owner_role.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER")
    for n in range(1, count + 1):
        values = {"repo": str(repo), "number": NUMBER, "n": n, "id": str(uuid7()), "task": str(uuid7())}
        owner_role.execute(
            "INSERT INTO hub.core_pull SELECT (jsonb_populate_record(NULL::hub.core_pull, to_jsonb(p)"
            " || jsonb_build_object('id', %(id)s::uuid, 'number', p.number + %(n)s))).* FROM hub.core_pull p"
            " WHERE p.repo_id = %(repo)s AND p.number = %(number)s",
            values,
        )
        owner_role.execute(
            "INSERT INTO hub.core_pull_facts SELECT (jsonb_populate_record(NULL::hub.core_pull_facts, to_jsonb(f)"
            " || jsonb_build_object('number', f.number + %(n)s, 'built_at', f.built_at + interval '1 ms' * %(n)s,"
            " 'facts', f.facts || '{\"checks\": \"failure\"}'::jsonb))).* FROM hub.core_pull_facts f"
            " WHERE f.repo_id = %(repo)s AND f.number = %(number)s",
            values,
        )
        owner_role.execute(
            "INSERT INTO hub.core_pull_task SELECT (jsonb_populate_record(NULL::hub.core_pull_task, to_jsonb(t)"
            " || jsonb_build_object('id', %(task)s::uuid, 'number', t.number + %(n)s))).* FROM hub.core_pull_task t"
            " WHERE t.repo_id = %(repo)s AND t.number = %(number)s AND t.role = 'created'",
            values,
        )
    owner_role.execute("ALTER TABLE hub.core_pull ENABLE TRIGGER USER")
    owner_role.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER")


def test_pull_requests_that_wait_hide_no_finished_older_one(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any]
) -> None:
    """Red on the state of Review 1: each pass took the newest `PER_PASS` and decided the same waiting ones again under
    the audit lock, so the finished older one was never reached."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    copies(checkpoints, owner_role, WAITING)
    assert hub_pass(checkpoints) == 0  # the ten newest wait for their checks
    assert len(unlinked.LEFT) == unlinked.PER_PASS
    assert hub_pass(checkpoints) == 1  # those are left alone on the same build: the older finished one is reached
    assert owner_requests(checkpoints) == [("owner", key_of(), "queued")]


def test_two_pull_requests_with_the_same_head_each_get_a_request(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any]
) -> None:
    """The key names the pull request, not only its head (`unlinked.key_of`). Red before: the second pull request with
    the same head met the first one's key and was refused `idempotency_mismatch` with every pass."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    copies(checkpoints, owner_role, 1)  # the same head on the pull request NUMBER + 1
    repo, _number = pull_of(checkpoints)
    owner_role.execute(
        "UPDATE hub.core_pull_facts f SET facts = o.facts FROM hub.core_pull_facts o"
        " WHERE o.repo_id = f.repo_id AND o.number = %s AND f.repo_id = %s AND f.number = %s",
        (NUMBER, str(repo), NUMBER + 1),
    )  # finished as well
    assert hub_pass(checkpoints) == 2
    assert owner_requests(checkpoints) == sorted(
        [("owner", key_of(), "queued"), ("owner", key_of(number=NUMBER + 1), "queued")]
    )
    assert key_of() != key_of(number=NUMBER + 1)
    assert unlinked.key_of(OTHER.upper(), NUMBER, sha_of(HEAD)) == key_of()  # the repository's name without case
    assert all(len(key) <= 64 for key in (key_of(), key_of(store.MAX_REFUSALS, 2**31 - 1)))


def test_a_write_that_lets_it_pass_decides_a_left_alone_one_again_at_once(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any]
) -> None:
    """`hubdecide.again` after such a write (a setting, a rule, the switch, a merge owner) frees the pull requests this
    path left alone as well: of the repository it names, else every one. Red without `unlinked.forget`: they waited
    `unlinked.LEFT_SECONDS`."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    copies(checkpoints, owner_role, WAITING)
    assert hub_pass(checkpoints) == 0
    repo, _number = pull_of(checkpoints)
    hubdecide.again(repo=UUID(int=1))
    assert len(unlinked.LEFT) == unlinked.PER_PASS  # another repository: nothing freed
    hubdecide.again(repo=repo)
    assert unlinked.LEFT == {}
    hubdecide._UNLINKED_AFTER.clear()  # the same window and order as the first pass
    hubdecide._UNLINKED_FIRST.clear()
    assert hub_pass(checkpoints) == 0
    assert len(unlinked.LEFT) == unlinked.PER_PASS  # the same ones decided again at once, on the same build
    hubdecide.again(every=True)
    assert unlinked.LEFT == {}


def nobodys(checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], numbers: range) -> None:
    """A member's task pushed to the pull requests `numbers` of the scene's repository: they are nobody's."""
    repo, _number = pull_of(checkpoints)
    task = worker(checkpoints, "member")
    owner_role.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER")
    for number in numbers:
        owner_role.execute(
            "INSERT INTO hub.core_pull_task SELECT (jsonb_populate_record(NULL::hub.core_pull_task, to_jsonb(t)"
            " || jsonb_build_object('id', %(id)s::uuid, 'task_id', %(task)s::uuid, 'role', 'pushed'))).*"
            " FROM hub.core_pull_task t WHERE t.repo_id = %(repo)s AND t.number = %(number)s AND t.role = 'created'",
            {"id": str(uuid7()), "task": task, "repo": str(repo), "number": number},
        )
    owner_role.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER")


BEHIND = 7
"""The pull requests after the scene's one: the last of them is the owner's and finished, the others are nobody's."""


def test_pull_requests_of_others_hide_no_finished_one_of_the_owner_behind_the_window(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each statement reads a window of `UNLINKED_ASKED_LIMIT` pull requests after its cursor: the owner's pull request
    behind more pull requests of others than one window holds is reached by the next windows, and the round begins
    again after a short window. Red on the bound of the newest builds alone: a window never moved, so the owner's
    pull request behind it was never asked."""
    monkeypatch.setattr(hubdecide, "UNLINKED_ASKED_LIMIT", 3)
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    copies(checkpoints, owner_role, BEHIND)
    repo, _number = pull_of(checkpoints)
    owner_role.execute(  # the last one is finished as the scene's one
        "UPDATE hub.core_pull_facts SET facts = (SELECT f.facts FROM hub.core_pull_facts f WHERE f.repo_id = %(repo)s"
        " AND f.number = %(number)s) WHERE repo_id = %(repo)s AND number = %(last)s",
        {"repo": str(repo), "number": NUMBER, "last": NUMBER + BEHIND},
    )
    nobodys(checkpoints, owner_role, range(NUMBER, NUMBER + BEHIND))
    assert [hub_pass(checkpoints) for _window in range(3)] == [0, 0, 1]  # windows of 3, 3 and 2
    numbers = [int(row[0]) for row in checkpoints.outbox.desk.rows("SELECT number FROM hub.merge_request")]
    assert numbers == [NUMBER + BEHIND]
    assert hubdecide._UNLINKED_AFTER == {}  # the short window ended the round: the next one begins at the start


def test_a_pull_request_the_pass_did_not_reach_heads_the_next_window(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """More pull requests of the owner in one window than a pass decides (`unlinked.PER_PASS`): the cursor stays before
    the first one the pass did not go through, and the next pass decides it first, although the newer ones were built
    again meanwhile and wait once more (`hubdecide._UNLINKED_FIRST`; Review 2 of #5035, to-do 25). Red before: each pass
    took the newest build, so renewed builds kept the finished one behind for as long as they came."""
    monkeypatch.setattr(unlinked, "PER_PASS", 1)
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    copies(checkpoints, owner_role, 2)  # built after the scene's one, held by a failed check
    repo, _number = pull_of(checkpoints)
    assert hub_pass(checkpoints) == 0  # the newest build is decided first: it waits
    assert hubdecide._UNLINKED_AFTER == {}  # the scene's one heads the window: nothing passed
    assert {"pulls": (repo, NUMBER)} == hubdecide._UNLINKED_FIRST
    owner_role.execute(
        "UPDATE hub.core_pull_facts SET built_at = built_at + interval '1 ms' WHERE repo_id = %s AND number > %s",
        (str(repo), NUMBER),
    )
    assert hub_pass(checkpoints) == 1  # the scene's one
    assert owner_requests(checkpoints) == [("owner", key_of(), "queued")]
    assert {"pulls": (repo, NUMBER)} == hubdecide._UNLINKED_AFTER  # the cursor passed it
    assert {"pulls": (repo, NUMBER + 1)} == hubdecide._UNLINKED_FIRST


def test_why_a_head_without_a_link_waits_is_audited_once(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**PROTECTED, checks="failure"))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert held_rows(checkpoints) == [("checks", "hub", "pull")]
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0
    assert held_rows(checkpoints) == [("checks", "hub", "pull")]
    assert requests(checkpoints) == 0


def test_a_pull_request_without_a_link_of_nobody_named_is_left_alone(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**PROTECTED))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert (requests(checkpoints), held_rows(checkpoints)) == (0, [])


def test_an_off_holds_a_pull_request_without_a_link(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**PROTECTED))
    assert setting(checkpoints, "off")[0] == 200
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_a_write_during_a_decision_leaves_nothing_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3829, to-do 24: a write that may let the pull request pass (`forget`, from `hubdecide.again`)
    commits while a decision reads the state before it; that decision leaves nothing alone, so the next pass decides
    the pull request again at once (`unlinked._LEFT_GENERATION`). Red before: `_leave` entered the old decision after
    `forget` emptied `LEFT`, and the pull request waited `LEFT_SECONDS`."""

    @contextmanager
    def opened(_pool: Any) -> Iterator[None]:
        yield None

    monkeypatch.setattr(db_pool, "transaction", opened)
    built, pull = NOW - timedelta(seconds=5), (UUID(int=1), NUMBER)

    def overtaken(*_args: Any, **_kwargs: Any) -> tuple[bool, datetime]:
        unlinked.forget()  # the write commits after the decision's read
        return False, built

    monkeypatch.setattr(unlinked, "_decide_one", overtaken)
    assert unlinked.decide(None, NOW, [pull]) == 0
    assert unlinked.LEFT == {}
    monkeypatch.setattr(unlinked, "_decide_one", lambda *_args, **_kwargs: (False, built))
    assert unlinked.decide(None, NOW, [pull]) == 0  # no write meanwhile: left alone as before
    left = {pull: (built, NOW + timedelta(seconds=unlinked.LEFT_SECONDS))}
    assert left == unlinked.LEFT


def test_a_reason_whose_audit_was_rolled_back_is_audited_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3829, to-do 26: the transaction of a decision that audited why the head waits is rolled back; the
    reason counts as audited only after a commit (`unlinked._remember`), so the next decision audits it. Red before:
    `TOLD` was set before the commit and the reason was never audited in this process."""
    switched(checkpoints, facts(**PROTECTED, checks="failure"))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    audited = chain.append_audit

    def rolled_back(*args: Any, **kwargs: Any) -> None:
        audited(*args, **kwargs)
        raise RuntimeError("the transaction of the decision fails after its audit row")

    monkeypatch.setattr(unlinked, "append_audit", rolled_back)
    assert hub_pass(checkpoints) == 0
    assert (held_rows(checkpoints), unlinked.TOLD) == ([], {})
    monkeypatch.setattr(unlinked, "append_audit", audited)
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0
    assert held_rows(checkpoints) == [("checks", "hub", "pull")]


def test_the_memory_of_the_audited_reasons_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """At `TOLD_MAX` a further head empties the memory and is kept, while a new reason of a head it holds replaces that
    one alone (Review 2 of #5035, to-do 251)."""
    monkeypatch.setattr(unlinked, "TOLD_MAX", 2)
    one, two, three = ((OTHER, number, HEAD) for number in (1, 2, 3))
    unlinked._remember([(one, "checks"), (two, "checks")])
    unlinked._remember([(two, "draft")])  # at the bound, but known
    assert {one: "checks", two: "draft"} == unlinked.TOLD
    unlinked._remember([(three, "checks"), (one, "facts")])
    assert {three: "checks", one: "facts"} == unlinked.TOLD


def test_a_window_is_bounded_by_its_keys_alone(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3829, to-do 25: stale facts, an unlisted repository and pull requests left alone are asked of the
    keys of a window, after its bound (`hubdecide._UNLINKED_OK`): a window of `UNLINKED_ASKED_LIMIT` reads that many
    keys, answers those that do not qualify as none of this path's and the cursor passes them. Red before: they were
    conditions before the bound, so the window walked past every one of them to find its keys."""
    monkeypatch.setattr(hubdecide, "UNLINKED_ASKED_LIMIT", 3)
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    copies(checkpoints, owner_role, BEHIND)
    repo, _number = pull_of(checkpoints)
    hub = checkpoints.outbox.desk.hub
    owner_role.execute(  # the first three keys have stale facts
        "UPDATE hub.core_pull_facts SET built_at = %s WHERE repo_id = %s AND number < %s",
        (hub.clock() - timedelta(days=1), str(repo), NUMBER + 3),
    )
    with hub.pool.connection() as connection:
        [(name, keys, ours), *_rest] = hubdecide._unlinked(connection, hub.clock(), None)[1]
    assert (name, [number for _repo, number in keys], ours) == ("pulls", [NUMBER, NUMBER + 1, NUMBER + 2], set())
    hubdecide._advance([(name, keys, ours)], [])
    assert hubdecide._UNLINKED_AFTER["pulls"] == keys[-1]  # the cursor passes them
    assert list(hubdecide._UNLINKED_AFTER) == ["pulls"]


def branch_write(checkpoints: Checkpoints, task: str) -> None:
    """`task` pushed another head to the branch of the scene's pull request since it was opened."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created,"
        " boundaries, base_sha, at) SELECT %s, %s, %s, repo_id, head, %s, false, '{}', %s, created_at"
        " FROM hub.core_pull WHERE number = %s",
        str(uuid7()),
        desk.org,
        task,
        "f" * 40,
        BASE,
        NUMBER,
    )


def walks(plan: Any) -> list[int]:
    """The loops of every scan of `unnest` in a plan of `EXPLAIN (ANALYZE, FORMAT JSON)`: the way back of
    `hub.core_head_chain`, zero where it never ran."""
    found: list[int] = []
    nodes = [plan]
    while nodes:
        node = nodes.pop()
        if node.get("Node Type") == "Function Scan" and node.get("Function Name") == "unnest":
            found.append(int(node["Actual Loops"]))
        nodes.extend(node.get("Plans", []))
    return found


def test_a_write_of_somebody_else_to_the_branch_costs_no_walk(checkpoints: Checkpoints) -> None:
    """To-do 60 (security, low): `owners.HEAD_OWN` asks the branch's writes before it walks the way back of the head,
    with the same answer, so a member's task that records a push to the branch costs no walk of up to `CHAIN_MAX`
    heads. Red before: the way back ran first, whatever the branch showed."""
    switched(checkpoints, facts(**PROTECTED))
    named(checkpoints, creator(checkpoints))
    statement = f"SELECT {owners.HEAD_OWN} FROM hub.core_pull p WHERE p.number = %s"
    desk = checkpoints.outbox.desk
    assert desk.rows(statement, NUMBER) == [(True,)]
    branch_write(checkpoints, worker(checkpoints, "member"))
    assert desk.rows(statement, NUMBER) == [(False,)]
    [(plan,)] = desk.rows("EXPLAIN (ANALYZE, FORMAT JSON) " + statement, NUMBER)
    assert walks(plan[0]["Plan"]) == [0]


CHAIN = f"""
INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created, boundaries,
  base_sha, at)
SELECT {V7}, w.org_id, w.task_id, w.repo_id, w.branch,
  CASE WHEN a = 1 THEN p.head_sha ELSE md5(p.id::text || '-' || a) || repeat('0', 8) END, false,
  CASE WHEN a < %(heads)s THEN ARRAY[md5(p.id::text || '-' || (a + 1)) || repeat('0', 8)] ELSE '{{}}' END,
  w.base_sha, w.at + interval '1 second'
FROM hub.core_pull p JOIN hub.core_head_write w ON w.repo_id = p.repo_id AND w.head_sha = p.head_sha
CROSS JOIN generate_series(1, %(heads)s) a WHERE p.number = %(number)s AND w.task_id = %(task)s AND w.created
"""
"""A way back of `heads` pushes of `task` below the present head of the scene's pull request, on the base of the
proof's write and a second newer, so `hub.core_head_chain` takes it instead of the proof's write and follows it: each
head names the next one, the last names none."""


@pytest.mark.parametrize(("heads", "own"), [(owners.CHAIN_MAX, True), (owners.CHAIN_MAX + 1, False)])
def test_a_way_back_longer_than_its_bound_proves_nothing(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], heads: int, own: bool
) -> None:
    """To-do 61: a head whose way back holds `owners.CHAIN_MAX` heads of the owner's task is the owner's; one more and
    the proof holds none, so the pull request is nobody's (`hub.core_head_chain` reads at most `CHAIN_MAX` + 1)."""
    switched(checkpoints, facts(**PROTECTED))
    person = creator(checkpoints)
    named(checkpoints, person, proved=False)
    task = proof(checkpoints, person)
    desk = checkpoints.outbox.desk
    values = {"task": task, "heads": heads, "number": NUMBER}
    assert owner_role.execute(CHAIN, values).rowcount == heads
    walked = (
        "SELECT hub.core_head_chain(c.repo_id, c.head, c.head_sha) IS NULL FROM hub.core_pull c WHERE c.number = %s"
    )
    assert desk.rows(walked, NUMBER) == [(not own,)]  # the walk itself: past its bound it proves nothing
    statement = f"SELECT {owners.HEAD_OWN} FROM hub.core_pull p WHERE p.number = %s"
    assert desk.rows(statement, NUMBER) == [(own,)]


# ------------------------------------------------------------------ the setting


def owners_path(checkpoints: Checkpoints) -> str:
    return f"/v1/orgs/{checkpoints.outbox.desk.org}/merge-owners"


def put(checkpoints: Checkpoints, person: str, merges: bool, actor: Any = None) -> tuple[int, Any]:
    who = actor or checkpoints.scene.admin
    return error(who.browser.put(owners_path(checkpoints), json={"person_id": person, "merges": merges}))


def test_the_setting_is_read_by_a_member_and_changed_by_an_admin(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    status, empty = error(scene_.reader.browser.get(owners_path(checkpoints)))
    assert (status, empty) == (200, {"owners": [], "total": 0})
    assert put(checkpoints, scene_.admin.id, True, scene_.reader)[0] == 403
    status, refused = put(checkpoints, scene_.reader.id, True)  # a member is named nobody
    assert (status, refused["error"]) == (400, "params_invalid")
    status, made = put(checkpoints, scene_.admin.id, True)
    assert (status, [(row["person_id"], row["merges"], row["counts"]) for row in made["owners"]]) == (
        200,
        [(scene_.admin.id, True, True)],
    )
    assert put(checkpoints, scene_.admin.id, True)[0] == 200  # unchanged: nothing written
    status, ended = put(checkpoints, scene_.admin.id, False)
    [row] = ended["owners"]
    assert (status, row["merges"], row["counts"], ended["total"]) == (200, False, False, 1)
    rows = desk.rows(
        "SELECT detail ->> 'before_merges', detail ->> 'merges' FROM hub.audit WHERE action = %s ORDER BY seq",
        owners.AUDIT,
    )
    assert [tuple(row) for row in rows] == [("false", "true"), ("true", "false")]
    status, read = error(scene_.reader.browser.get(owners_path(checkpoints) + "?limit=1"))
    assert (status, read["total"], len(read["owners"])) == (200, 1, 1)


FILLED = """
INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at)
SELECT %s, overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid, NULL, %s FROM generate_series(1, %s)
"""
"""Rows of persons, each with an ID of the contracts' form (version 7)."""


def test_the_route_orders_counts_and_bounds_the_owners_of_its_organization(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any]
) -> None:
    """Review 2 of #5035, to-do 27: the real route and its statements for what the tool's double answers
    (`tests/platform/tool/fakes/repo_overview.py`): the current persons first, then the newest save; a row counts only
    while its person is an admin, asked at the answer; `owners.OWNERS_MAX` bounds the rows of one organization, and a
    full other one neither shows here nor takes a place."""
    desk, first, second = checkpoints.outbox.desk, checkpoints.scene.admin.id, checkpoints.scene.reader.id
    clock, third = desk.hub.clock, str(uuid7())
    role = "UPDATE hub.org_member SET role = %s WHERE org_id = %s AND principal_id = %s"

    def shown(answer: tuple[int, Any]) -> list[tuple[str, bool, bool]]:
        assert answer[0] == 200, answer
        return [(row["person_id"], row["merges"], row["counts"]) for row in answer[1]["owners"]]

    owner_role.execute(FILLED, (str(uuid7()), clock(), owners.OWNERS_MAX))  # another organization, full
    owner_role.execute(role, ("admin", desk.org, second))
    assert shown(put(checkpoints, first, True)) == [(first, True, True)]
    clock.advance(1)
    assert shown(put(checkpoints, second, True)) == [(second, True, True), (first, True, True)]  # the newest save first
    clock.advance(1)
    assert shown(put(checkpoints, second, False)) == [(first, True, True), (second, False, False)]  # the current first
    clock.advance(1)
    assert shown(put(checkpoints, second, True))[0] == (second, True, True)
    owner_role.execute(role, ("member", desk.org, second))
    read = error(checkpoints.scene.admin.browser.get(owners_path(checkpoints)))
    assert shown(read) == [(second, True, False), (first, True, True)]  # no admin any more: it counts no longer
    owner_role.execute(FILLED, (desk.org, clock() - timedelta(hours=1), owners.OWNERS_MAX - 2))
    owner_role.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 0)",
        (desk.org, third),
    )
    assert put(checkpoints, third, True) == (400, {"error": "params_invalid", "detail": {"pointers": [""]}})
    assert len(shown(put(checkpoints, first, False))) == owners.OWNERS_MAX  # a stored one changes at the bound as well


def test_two_first_saves_at_the_bound_store_one_owner(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any]
) -> None:
    """Review 2 of #5144, to-do 27: one place is left, and two admins each save another new person at the same moment.
    Both saves wait for the lock of the organization's new rows (`owners._NEW`), so the one that gets it second counts
    the other's row: one is stored and one is refused. Without that lock neither would wait here, and both could count
    before the other's commit."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    hub_pool = checkpoints.outbox.hub.pool
    role = "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s"
    owner_role.execute(role, (desk.org, scene_.reader.id))
    owner_role.execute(FILLED, (desk.org, desk.hub.clock() - timedelta(hours=1), owners.OWNERS_MAX - 1))
    with ThreadPoolExecutor(2) as callers:
        with hub_pool.connection() as connection, connection.transaction():
            connection.execute(owners._NEW, (str(desk.org),))
            saves = [
                callers.submit(put, checkpoints, person.id, True, person) for person in (scene_.admin, scene_.reader)
            ]
            until_waiting(hub_pool, 2, what="a first save")
        answers = [save.result(timeout=10) for save in saves]
    assert sorted(status for status, _body in answers) == [200, 400]
    assert (400, {"error": "params_invalid", "detail": {"pointers": [""]}}) in answers
    counted = "SELECT count(*) FROM hub.org_merge_owner WHERE org_id = %s"
    assert desk.rows(counted, desk.org) == [(owners.OWNERS_MAX,)]


def test_a_save_never_waits_for_the_audit_lock(checkpoints: Checkpoints) -> None:
    """Review 2 of #5144, to-do 27: while another transaction holds the lock of the audit chain, both saves answer and
    their audit rows are committed with them, waiting for their place (`readwait.record`); the next pass appends them
    in the order of the saves."""
    desk, person = checkpoints.outbox.desk, checkpoints.scene.admin.id
    hub_pool = checkpoints.outbox.hub.pool
    chained = "SELECT detail ->> 'before_merges', detail ->> 'merges' FROM hub.audit WHERE action = %s ORDER BY seq"
    with ThreadPoolExecutor(1) as caller, audit_lock_held(hub_pool):
        for merges in (True, False):
            status, body = caller.submit(put, checkpoints, person, merges).result(timeout=10)
            assert (status, [row["merges"] for row in body["owners"]]) == (200, [merges])
        waits = [(action, seq) for _ident, action, seq in waiting_rows(hub_pool) if action == owners.AUDIT]
        assert (waits, desk.rows(chained, owners.AUDIT)) == ([(owners.AUDIT, None)] * 2, [])
    readwait.chain(hub_pool)
    assert desk.rows(chained, owners.AUDIT) == [("false", "true"), ("true", "false")]


def test_a_change_of_the_owners_decides_what_waited_again_at_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person named or no longer named may let a waiting link or pull request pass: after the commit the links and
    pull requests left alone are freed and the sweep is woken (`hubdecide.again`); a save that changes nothing wakes
    nothing."""
    woken: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    now = checkpoints.outbox.desk.hub.clock()
    later = now + timedelta(seconds=hubdecide.TRIED_SECONDS)
    hubdecide.WAITING[(UUID(int=2), 9)] = hubdecide.Waiting(now, 1, again=True, until=later, wgs=frozenset({"wg"}))
    unlinked._leave((UUID(int=2), 9), now, now)
    assert put(checkpoints, checkpoints.scene.admin.id, True)[0] == 200
    entry = hubdecide.WAITING[(UUID(int=2), 9)]
    assert ((entry.again, entry.until), unlinked.LEFT, woken) == ((False, None), {}, [hubdecide.JOB])
    unlinked._leave((UUID(int=2), 9), now, now)
    woken.clear()
    assert put(checkpoints, checkpoints.scene.admin.id, True)[0] == 200  # unchanged: nothing written
    assert (len(unlinked.LEFT), woken) == (1, [])


def test_a_session_changes_no_owner(checkpoints: Checkpoints) -> None:
    _task, session = scene(checkpoints)
    agent = admin_session_agent(checkpoints, session)
    body = {"person_id": checkpoints.scene.admin.id, "merges": True}
    assert error(agent.put(owners_path(checkpoints), json=body)) == (403, {"error": "mode_needs_instruction"})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.org_merge_owner")[0][0] == 0


def test_an_unknown_uuid_is_no_person(checkpoints: Checkpoints) -> None:
    assert put(checkpoints, str(uuid7()), True)[0] == 400


MIGRATION = Path(agent_hub.__file__).parent / "db/migrations/20261228161500_org_merge_owner.sql"


def seed() -> str:
    """The migration's seed statement, as it stands in the file."""
    found = re.search(r"INSERT INTO hub\.org_merge_owner .*?DO NOTHING;", MIGRATION.read_text(), re.DOTALL)
    assert found is not None
    return found.group(0)


@pytest.mark.parametrize(("case", "seeded"), [("an admin", 1), ("private", 0), ("a member", 0), ("removed", 0)])
def test_the_seed_names_the_creator_of_an_organization_that_is_not_private_while_an_admin(
    checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], case: str, seeded: int
) -> None:
    """The migration's seed: the creator of each organization that is not private, while an active admin of it; a seed
    row has no `set_by` and no audit row."""
    desk, admin = checkpoints.outbox.desk, checkpoints.scene.admin.id
    owner_role.execute(
        "UPDATE hub.org SET created_by = %s, private = %s WHERE id = %s", (admin, case == "private", desk.org)
    )
    changed = {"a member": "role = 'member'", "removed": "removed_seq = 999"}.get(case)
    if changed is not None:
        owner_role.execute(
            "UPDATE hub.org_member SET " + changed + " WHERE org_id = %s AND principal_id = %s", (desk.org, admin)
        )
    owner_role.execute("DELETE FROM hub.org_merge_owner")
    owner_role.execute(seed())
    rows = desk.rows("SELECT person_id::text, set_by FROM hub.org_merge_owner WHERE org_id = %s", desk.org)
    assert [tuple(row) for row in rows] == [(admin, None)] * seeded
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE action = %s", owners.AUDIT)[0][0] == 0
