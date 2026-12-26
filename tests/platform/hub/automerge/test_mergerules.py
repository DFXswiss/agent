"""U-HUB-automerge (ADR-1153, amendment of 2026-12-26; `agent_hub.automerge.mergerules`): when the hub merges is an
organization's setting per repository and base - read by every member, written by an admin, audited with the values
before and after, never written by a session, refused for a release branch - and every decision reads it live.

Red on the old state: the rule was a constant of the code, so a change needed a deploy and nobody saw who made it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

import agent_hub
from agent_hub.automerge import conditions, hubdecide, hubfacts, mergerules, selfmerge
from agent_hub.merging import policy
from agent_hub.operations import releases
from agent_hub.stream import publish
from tests.platform.hub.automerge.support import NUMBER, merge_rule, sha_of
from tests.platform.hub.automerge.test_decision import facts, setting
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_orders import admin_session_agent
from tests.platform.hub.automerge.test_selfmerge import AGENT, OTHER, UNCLASSED, pull_of, switched, unreviewed
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.pulls.routes.support import Seed

MIGRATION = Path(agent_hub.__file__).parent / "db" / "migrations" / "20261226154600_core_merge_rule.sql"


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.TRIED.clear()
    before = selfmerge._BOUND[0]
    yield
    selfmerge._BOUND[0] = before
    hubdecide.TRIED.clear()
    policy.set_hand_over(False)
    policy.configure()


def path_of(checkpoints: Checkpoints) -> str:
    return f"/v1/orgs/{checkpoints.scene.org}/merge-rules"


def put(checkpoints: Checkpoints, actor: Any = None, *, refused: bool = False, **changes: Any) -> tuple[int, Any]:
    """The admin's (or `actor`'s) save of `AGENT`'s rule `review1` for everybody into `develop`, with `changes`."""
    body = {"repo": AGENT, "base": "develop", "merge_after": "review1", "pulls": "all", **changes}
    client = (actor or checkpoints.scene.admin).browser
    return error(client.put(path_of(checkpoints), json=body, extensions=NOT_CONTRACT if refused else {}))


def seed_of(checkpoints: Checkpoints) -> Seed:
    desk = checkpoints.outbox.desk
    return Seed(desk.hub.pool, desk.org, desk.hub.clock())


def stored(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT repo, base, merge_after, pulls, set_by::text FROM hub.core_merge_rule ORDER BY org_id, repo, base"
    )


def audited(checkpoints: Checkpoints) -> list[tuple[str, Any]]:
    rows = checkpoints.outbox.desk.rows(
        "SELECT actor_id::text, detail FROM hub.audit WHERE action = %s ORDER BY seq", mergerules.AUDIT
    )
    return [(str(actor), detail) for actor, detail in rows]


def frames(published: publish.MemoryPublisher) -> int:
    return len([item for item in published.items() if item.frame == "pulls"])


# --------------------------------------------------------------------------------------------- the routes


def test_an_organization_without_a_rule_has_none_and_reads_the_repositories_one_may_name(
    checkpoints: Checkpoints,
) -> None:
    seed = seed_of(checkpoints)
    seed.repo(AGENT)
    seed.repo("example-org/overview-only", coordinated=False)
    seed.repo("example-org/gone", unlisted_at=seed.now)
    seed.repo("example-org/elsewhere", org=seed.id())
    status, body = error(checkpoints.scene.reader.browser.get(path_of(checkpoints)))
    assert (status, body) == (200, {"rules": [], "repos": [AGENT]})


def test_an_admin_sets_a_rule_every_member_reads_it_and_a_change_is_audited_and_kept(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    seed_of(checkpoints).repo(AGENT)
    admin, desk = str(checkpoints.scene.admin.id), checkpoints.outbox.desk
    before = frames(published)
    status, answer = put(checkpoints, repo="DFXswiss/Agent")  # GitHub's names ignore the case: kept in lower case
    assert status == 200, answer
    [rule] = answer["rules"]
    assert {name: rule[name] for name in ("repo", "base", "merge_after", "pulls", "set_by")} == {
        "repo": AGENT,
        "base": "develop",
        "merge_after": "review1",
        "pulls": "all",
        "set_by": admin,
    }
    for actor in (checkpoints.scene.reader, checkpoints.scene.writer, checkpoints.scene.admin):
        assert error(actor.browser.get(path_of(checkpoints))) == (200, answer)
    values = {"repo": AGENT, "base": "develop"}
    first = {**values, "before_merge_after": "both", "before_pulls": "all", "merge_after": "review1", "pulls": "all"}
    assert audited(checkpoints) == [(admin, first)]
    assert frames(published) == before + 1
    # unchanged: nothing written, no audit row, no frame
    assert put(checkpoints) == (200, answer)
    assert (len(audited(checkpoints)), frames(published)) == (1, before + 1)
    # a change: audited with the values before and after, the old row kept (E-66)
    assert put(checkpoints, pulls="admins")[0] == 200
    changed = {**values, "before_merge_after": "review1", "before_pulls": "all"}
    assert audited(checkpoints)[-1] == (admin, {**changed, "merge_after": "review1", "pulls": "admins"})
    # back to the default: the row stays and names it
    assert put(checkpoints, merge_after="both")[0] == 200
    assert stored(checkpoints) == [(AGENT, "develop", "both", "all", admin)]
    assert audited(checkpoints)[-1][1]["before_pulls"] == "admins"
    assert desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'core_merge_rule'") == [(2,)]


def test_the_default_for_a_repository_without_a_rule_writes_nothing(checkpoints: Checkpoints) -> None:
    seed_of(checkpoints).repo(AGENT)
    assert put(checkpoints, merge_after="both") == (200, {"rules": [], "repos": [AGENT]})
    assert (stored(checkpoints), audited(checkpoints)) == ([], [])


def test_only_an_admin_writes_a_stranger_reads_nothing_and_a_session_only_reads(checkpoints: Checkpoints) -> None:
    seed_of(checkpoints).repo(AGENT)
    who = checkpoints.scene
    for actor in (who.writer, who.reader):
        assert put(checkpoints, actor, refused=True)[0] == 403
    assert put(checkpoints, who.stranger, refused=True)[0] in (403, 404)
    assert error(who.stranger.browser.get(path_of(checkpoints), extensions=NOT_CONTRACT))[0] == 404
    # the admin's own session: it reads the rules and changes none
    _task, session = scene(checkpoints)
    agent = admin_session_agent(checkpoints, session)
    assert error(agent.get(path_of(checkpoints)))[0] == 200
    body = {"repo": AGENT, "base": "develop", "merge_after": "review1", "pulls": "all"}
    assert error(agent.put(path_of(checkpoints), json=body)) == (403, {"error": "mode_needs_instruction"})
    assert (stored(checkpoints), audited(checkpoints)) == ([], [])


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"base": "staging"}, "/base"),
        ({"base": "main"}, "/base"),
        ({"base": "Main"}, "/base"),
        ({"merge_after": "both", "pulls": "admins"}, "/pulls"),
        ({"repo": "example-org/unknown"}, "/repo"),
        ({"repo": "example-org/overview-only"}, "/repo"),
        ({"repo": "example-org/gone"}, "/repo"),
        ({"repo": "example-org/elsewhere"}, "/repo"),
    ],
)
def test_a_rule_that_cannot_hold_is_refused_at_its_field(
    checkpoints: Checkpoints, changes: dict[str, str], pointer: str
) -> None:
    seed = seed_of(checkpoints)
    seed.repo(AGENT)
    seed.repo("example-org/overview-only", coordinated=False)
    seed.repo("example-org/gone", unlisted_at=seed.now)
    seed.repo("example-org/elsewhere", org=seed.id())
    refused = (400, {"error": "params_invalid", "detail": {"pointers": [pointer]}})
    assert put(checkpoints, refused=True, **changes) == refused
    assert (stored(checkpoints), audited(checkpoints)) == ([], [])


def test_the_rules_are_bounded_and_a_stored_one_can_still_change(checkpoints: Checkpoints) -> None:
    seed_of(checkpoints).repo(AGENT)
    desk = checkpoints.outbox.desk
    for index in range(mergerules.RULES_MAX):
        merge_rule(desk, AGENT, base=f"base-{index}")
    refused = (400, {"error": "params_invalid", "detail": {"pointers": [""]}})
    assert put(checkpoints, refused=True) == refused
    assert put(checkpoints, base="base-0", pulls="admins")[0] == 200
    assert len(stored(checkpoints)) == mergerules.RULES_MAX


@pytest.mark.parametrize("base", ["staging", "main", "Main"])
def test_the_table_itself_refuses_a_release_branch(checkpoints: Checkpoints, base: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        merge_rule(checkpoints.outbox.desk, AGENT, base=base)


def test_the_refused_bases_are_the_release_bases() -> None:
    assert set(mergerules.REFUSED_BASES) == set(releases.RELEASE_BASES)


# --------------------------------------------------------------------------------------------- the decision


def created_by(checkpoints: Checkpoints, person: str) -> str:
    """The pull request was created by a resting task of `person`; the task."""
    seed = seed_of(checkpoints)
    task = seed.task(checkpoints.scene.wg, person, state="idle", session=None)
    repo, number = pull_of(checkpoints)
    row = {
        "id": seed.id(),
        "org_id": seed.org,
        "repo_id": str(repo),
        "number": number,
        "task_id": task,
        "operation_id": seed.id(),
        "role": "created",
        "source": "operation",
        "at": seed.now,
    }
    seed.insert("core_pull_task", row)
    return task


def waiting_for_review_2(checkpoints: Checkpoints, **changes: Any) -> None:
    """A pull request of `OTHER` that is finished but for its Review 2; no rule names its repository."""
    switched(checkpoints, facts(**UNCLASSED, **{"review2": "missing", **changes}))
    unreviewed(checkpoints, "missing")


@pytest.mark.parametrize(("rule", "merged"), [(None, 0), (("both", "all"), 0), (("review1", "all"), 1)])
def test_the_rule_of_the_repository_decides(
    checkpoints: Checkpoints, rule: tuple[str, str] | None, merged: int
) -> None:
    waiting_for_review_2(checkpoints)
    if rule is not None:
        merge_rule(checkpoints.outbox.desk, OTHER, *rule)
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


def test_a_rule_of_another_base_or_an_unlisted_repository_decides_nothing(checkpoints: Checkpoints) -> None:
    waiting_for_review_2(checkpoints)
    desk = checkpoints.outbox.desk
    merge_rule(desk, OTHER, base="next")
    assert hub_pass(checkpoints) == 0
    merge_rule(desk, OTHER)
    desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = %s", OTHER)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


@pytest.mark.parametrize(
    ("creators", "merged"),
    [((), 0), (("admin",), 1), (("writer",), 0), (("admin", "admin"), 1), (("admin", "writer"), 0)],
    ids=["unknown", "admin", "member", "admins", "admin-and-member"],
)
def test_a_rule_for_admins_takes_only_the_pull_requests_admins_created(
    checkpoints: Checkpoints, creators: tuple[str, ...], merged: int
) -> None:
    waiting_for_review_2(checkpoints)
    merge_rule(checkpoints.outbox.desk, OTHER, pulls_of="admins")
    for name in creators:
        created_by(checkpoints, str(getattr(checkpoints.scene, name).id))
    assert hub_pass(checkpoints) == merged
    assert requests(checkpoints) == merged


def test_the_role_counts_at_the_decision(checkpoints: Checkpoints) -> None:
    """A creator who is no admin any more loses the rule with the next decision, and one who became one has it."""
    waiting_for_review_2(checkpoints)
    desk, admin = checkpoints.outbox.desk, str(checkpoints.scene.admin.id)
    merge_rule(desk, OTHER, pulls_of="admins")
    created_by(checkpoints, admin)
    role = "UPDATE hub.org_member SET role = %s WHERE org_id = %s AND principal_id = %s"
    desk.execute(role, "member", desk.org, admin)
    assert hub_pass(checkpoints) == 0
    desk.execute(role, "admin", desk.org, admin)
    assert hub_pass(checkpoints) == 1


def test_a_change_acts_at_once_on_the_next_decision(checkpoints: Checkpoints) -> None:
    """An admin's save, no new build of the facts and no restart: the very next pass decides with the new rule, in both
    directions."""
    waiting_for_review_2(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert put(checkpoints, repo=OTHER)[0] == 200
    assert put(checkpoints, repo=OTHER, merge_after="both")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert put(checkpoints, repo=OTHER)[0] == 200
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("held", ["off", "conflict", "checks", "changes_requested", "review1", "protected"])
def test_the_rule_loosens_no_other_condition(checkpoints: Checkpoints, held: str) -> None:
    changes: dict[str, dict[str, Any]] = {
        "conflict": {"mergeable": False},
        "checks": {"checks": "failure"},
        "changes_requested": {"changes_requested": True},
        "review1": {"review1": "defects"},
        "protected": {"protected": True},
    }
    waiting_for_review_2(checkpoints, **changes.get(held, {}))
    merge_rule(checkpoints.outbox.desk, OTHER)
    if held == "off":
        assert setting(checkpoints, "off")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_the_live_fact_changes_no_key_of_the_facts(checkpoints: Checkpoints) -> None:
    """The setting is read beside the kept facts and is none of them: a change starts no new facts key, so nothing that
    waits on the facts (a notice told, an attempt) starts again."""
    waiting_for_review_2(checkpoints)
    repo, number = pull_of(checkpoints)
    [(kept,)] = checkpoints.outbox.desk.rows("SELECT facts FROM hub.core_pull_facts WHERE number = %s", NUMBER)
    head = sha_of("head")
    plain, live = (
        hubfacts.facts_of(hubfacts.Kept(UUID(str(repo)), number, head, found, True, ()), conditions.Conditions())
        for found in (kept, {**kept, mergerules.KEY: "develop"})
    )
    assert (plain.facts_key, plain.head_key) == (live.facts_key, live.head_key)


# --------------------------------------------------------------------------------------------- the migration


def test_the_migration_carries_the_rule_of_the_code_over(checkpoints: Checkpoints) -> None:
    """Its statement for the organization that lists the repositories: today's rule of the hub's own repository, and the
    value the owner ordered with the setting; a repository read only for the overview gets none, and a second run keeps
    what an admin changed since."""
    seed, desk = seed_of(checkpoints), checkpoints.outbox.desk
    seed.repo(AGENT)
    seed.repo("dfxswiss/app")
    seed.repo("dfxswiss/api")
    seed.repo("dfxswiss/app", org=seed.id(), coordinated=False)
    source = MIGRATION.read_text(encoding="utf-8")
    start = source.index("INSERT INTO hub.core_merge_rule")
    statement = source[start : source.index(";", start)]
    desk.execute(statement)
    carried = [(AGENT, "develop", "review1", "all", None), ("dfxswiss/app", "develop", "review1", "admins", None)]
    assert stored(checkpoints) == carried
    status, body = error(checkpoints.scene.reader.browser.get(path_of(checkpoints)))
    assert (status, [rule["set_by"] for rule in body["rules"]]) == (200, [None, None])
    assert put(checkpoints, merge_after="both")[0] == 200
    desk.execute(statement)
    assert stored(checkpoints)[0][2:] == ("both", "all", str(checkpoints.scene.admin.id))
