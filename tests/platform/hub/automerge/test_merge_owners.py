"""U-HUB-automerge (ADR-695, addendum of 2026-12-28; `agent_hub.automerge.owners`, `agent_hub.automerge.unlinked`): the
hub merges a finished pull request of a merge owner of the organization at once - from a task the owner started or,
without a task, from the owner's own confirmed GitHub account - without the holds `not_admin`, `not_eligible` and
`protected_path`; everything else still holds it, and everybody else, another admin too, keeps the rules of before. A
pull request of an owner that no task links is ordered once per head by the hub's own pass, and why it waits is
audited. The setting is read by every member and changed by an admin, never by a session.

Red on the old state: no setting, no fact `from_owner`; an admin's pull request that changed a protected path waited for
a person, and a pull request without a link was never decided by itself (#3810, #3790, #3772, #3755)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import conditions, hubdecide, owners, unlinked
from agent_hub.automerge.conditions import Conditions, Facts, first_missing
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.automerge.support import NUMBER, sha_of
from tests.platform.hub.automerge.test_decision import HEAD, facts, setting
from tests.platform.hub.automerge.test_executor_handover import request_of
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_orders import admin_session_agent, owner
from tests.platform.hub.automerge.test_selfmerge import (
    OTHER,
    UNCLASSED,
    fresh_memory,
    members,
    pull_of,
    recorded,
    switched,
)
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene

__all__ = ["fresh_memory", "owner", "recorded"]  # the fixtures this module takes from its neighbours

PROTECTED = {**UNCLASSED, "protected": True}
"""A head in no class that changes a protected path: only a person merged it before the addendum."""
ACCOUNT = 4711
"""The GitHub account ID of the owner's own account in the tests of (b)."""


@pytest.fixture(autouse=True)
def fresh_told() -> Iterator[None]:
    unlinked.TOLD.clear()
    yield
    unlinked.TOLD.clear()


def creator(checkpoints: Checkpoints) -> str:
    """The person whose task created the link's pull request."""
    [(person,)] = checkpoints.outbox.desk.rows(
        "SELECT t.owner_id::text FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
        " WHERE ct.number = %s AND ct.role = 'created'",
        NUMBER,
    )
    return str(person)


def named(checkpoints: Checkpoints, person: str, *, ended: bool = False) -> None:
    """`person` is a merge owner of the desk's organization, or was one (`ended`), as an admin's save stores it."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at, ended_at)"
        " VALUES (%s, %s, %s, now(), CASE WHEN %s THEN now() END)",
        desk.org,
        person,
        checkpoints.scene.admin.id,
        ended,
    )


def again() -> None:
    """A new process, as after the release: the sweep's memory is empty."""
    hubdecide.TRIED.clear()
    unlinked.TOLD.clear()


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
        ({"draft": True}, "draft"),
        ({"fork": True}, "fork"),
        ({"base_release": True}, "release_base"),
        ({"base_default": True, "base_listed": False}, "release_base"),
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
    ["off", "frozen", "conflict", "review2", "review2_missing", "checks", "changes_requested", "fork", "release"],
)
def test_everything_else_still_holds_the_merge(checkpoints: Checkpoints, held: str) -> None:
    changes: dict[str, dict[str, Any]] = {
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


# ------------------------------------------------------------------ the owner's own account (b)


def authored(checkpoints: Checkpoints, owner_role: psycopg.Connection[Any], case: str) -> None:
    """The pull request's author on GitHub is the account `ACCOUNT`, which the admin named it confirmed as their own
    (`case`): `confirmed`, `unconfirmed`, `shared` (another person confirmed it too) or `members task` (a member's task
    created the pull request through the owner's account). In every case but `members task` no task created it."""
    desk, admin = checkpoints.outbox.desk, checkpoints.scene.admin.id
    repo, _number = pull_of(checkpoints)
    if case == "members task":
        members(checkpoints)
    else:
        owner_role.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER USER")
        owner_role.execute("UPDATE hub.core_pull_task SET role = 'read' WHERE number = %s", (NUMBER,))
        owner_role.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER USER")
    desk.execute("UPDATE hub.core_repo SET github_id = 9001 WHERE id = %s", str(repo))
    desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES (424242, 'dfxswiss', 9001, %s,"
        " 'open', false, false, %s, 'the-owner', 'feature', %s, 'develop', %s, '{}', '{}', now(), false, '{}', 1,"
        " decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, now(), now(), 'delivery')",
        NUMBER,
        ACCOUNT,
        sha_of(HEAD),
        "b" * 40,
    )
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
    assert (origin, key, repo, number, base) == ("owner", unlinked.key_of(sha_of(HEAD)), OTHER, NUMBER, "develop")
    again()
    assert hub_pass(checkpoints) == 0  # the head was asked for
    unlink(checkpoints, closed=False)  # a link appears later: it orders nothing for the same head
    again()
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1


def test_why_a_head_without_a_link_waits_is_audited_once(checkpoints: Checkpoints) -> None:
    switched(checkpoints, facts(**PROTECTED, checks="failure"))
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert held_rows(checkpoints) == [("checks", "hub", "pull")]
    hubdecide.TRIED.clear()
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


def test_a_session_changes_no_owner(checkpoints: Checkpoints) -> None:
    _task, session = scene(checkpoints)
    agent = admin_session_agent(checkpoints, session)
    body = {"person_id": checkpoints.scene.admin.id, "merges": True}
    assert error(agent.put(owners_path(checkpoints), json=body)) == (403, {"error": "mode_needs_instruction"})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.org_merge_owner")[0][0] == 0


def test_an_unknown_uuid_is_no_person(checkpoints: Checkpoints) -> None:
    assert put(checkpoints, str(uuid7()), True)[0] == 400
