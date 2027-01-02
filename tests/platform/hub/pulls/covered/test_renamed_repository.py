"""The hub follows a repository GitHub renamed (ADR-1137, `agent_hub.pulls.renames`): by GitHub's `repository` delivery
of the action `renamed`, which the relay hands on, by the comparison with the list of the installations where none
came, and by the versioned list. Every setting, grant, request and link goes with the repository unchanged, the old name
finds it, and a repository that takes the old name gets nothing of it."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub import repo_names
from agent_hub.merging import grants
from agent_hub.pulls import renames
from agent_hub.release import totals
from agent_hub.webhooks import relay, store
from tests.platform.hub.pulls.covered.support import HOME, ORG, OTHER_ORG, World, fact

OLD, NEW, LATER = "example-org/before", "example-org/after", "example-org/later"
IDENT, OTHER_IDENT = 71, 72
PERSON = uuid4()
SETTINGS = ("merge_grant", "core_merge_rule", "core_branch_rule", "pr_link_pull", "auto_merge_order")


@pytest.fixture(autouse=True)
def forgotten() -> Iterator[None]:
    repo_names.learn(())
    yield
    repo_names.learn(())


def says(world: World, *names: str, **idents: int) -> None:
    """GitHub's answer on the installations, asked for now, with the ID of each repository."""
    given = {HOME: 1, **idents}
    world.reach(*names)
    world.facts = {name: fact(github_id=given[name], asked_at=world.clock()) for name in names}


@pytest.fixture
def listed(world: World) -> World:
    """The core repository under its old name, with what an admin and a task set for it."""
    world.hook("example-org")
    world.core(HOME, OLD)
    says(world, HOME, OLD, **{OLD: IDENT})
    world.writer.execute("UPDATE hub.core_repo SET github_id = %s WHERE full_name = %s", (IDENT, OLD))
    now = world.clock()
    world.linked(OLD, 7, world.task(), "a")
    world.writer.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, until, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, 'develop', false, %s, %s, %s)",
        (uuid4(), ORG, ORG, PERSON, OLD, now + timedelta(days=1), PERSON, now),
    )
    world.writer.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)"
        " VALUES (%s, %s, 'develop', 'review1', 'admins', %s, %s)",
        (ORG, OLD, PERSON, now),
    )
    world.writer.execute(
        "INSERT INTO hub.core_branch_rule (id, org_id, repo, tests_check, list_branches, carriers, ignored_checks,"
        " set_at) VALUES (%s, %s, %s, 'test rows', '{develop}', '{tests}', '{release}', %s)",
        (uuid4(), ORG, OLD, now),
    )
    world.writer.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
        (ORG, [OLD, HOME], PERSON, now),
    )
    return world


def github(name: str, ident: int = IDENT) -> Repo:
    owner, _, short = name.partition("/")
    return Repo(owner, short, ident, 70, "Organization", True, "main", None, 0)


def told(world: World, action: str, name: str, before: str | None = None, ident: int = IDENT) -> None:
    """GitHub's `repository` delivery, handed on by a pass of the relay."""
    payload: dict[str, Any] = {"action": action, **gh.repository(github(name, ident))}
    if before is not None:
        payload["changes"] = {"repository": {"name": {"from": before.partition("/")[2]}}}
    (hook,) = world.one("SELECT id FROM hub.github_hook WHERE owner = 'example-org'")
    world.delivered(hook, name, "repository", action, payload=payload)
    relay.drain(world.context)


def settings(world: World, name: str) -> dict[str, list[Any]]:
    """Every stored row of a repository's settings, grants and links without its name."""
    return {
        table: [
            row[0]
            for row in world.writer.execute(
                f"SELECT to_jsonb(t) - 'repo' FROM hub.{table} t WHERE t.repo = %s ORDER BY 1", (name,)
            ).fetchall()
        ]
        for table in SETTINGS
    }


def core(world: World, org: str = ORG) -> list[tuple[Any, ...]]:
    return world.writer.execute(
        "SELECT full_name, github_id, id FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL ORDER BY 1",
        (org,),
    ).fetchall()


def former(world: World) -> list[tuple[Any, ...]]:
    return world.writer.execute(
        "SELECT full_name, github_id, present_name, taken_at IS NOT NULL, source FROM hub.repo_former_name"
        " ORDER BY 1, 2"
    ).fetchall()


def followed(world: World, before: dict[str, list[Any]], ident: UUID, source: str) -> None:
    """Everything of the repository stands under the new name, as it was, and nothing under the old one."""
    assert before["merge_grant"]
    assert before["core_merge_rule"]
    assert before["pr_link_pull"]
    assert settings(world, NEW) == before
    assert not any(settings(world, OLD).values())
    assert (NEW, IDENT, ident) in core(world)
    assert OLD not in [row[0] for row in core(world)]
    assert world.one("SELECT repos FROM hub.core_pull_overview WHERE org_id = %s", ORG) == ([NEW, HOME],)
    assert former(world) == [(OLD, IDENT, NEW, False, source)]
    assert repo_names.present(OLD) == repo_names.present(NEW) == NEW


def row_of(world: World, name: str = OLD) -> UUID:
    (found,) = world.one("SELECT id FROM hub.core_repo WHERE full_name = %s", name)
    return UUID(str(found))


def test_the_delivery_of_a_rename_moves_everything_in_the_pass_it_woke(
    listed: World, caplog: pytest.LogCaptureFixture
) -> None:
    before, ident = settings(listed, OLD), row_of(listed)
    with caplog.at_level(logging.WARNING):
        told(listed, "renamed", NEW, before=OLD)
    followed(listed, before, ident, "event")
    # the answer of GitHub the hub holds is older than the rename: it is read by the new name
    assert listed.one("SELECT repos FROM hub.installation_reach WHERE org_id = %s", ORG) == (sorted([HOME, NEW]),)
    assert "defect of the event path" not in caplog.text
    # the same delivery again changes nothing
    told(listed, "renamed", NEW, before=OLD)
    followed(listed, before, ident, "event")


WRITABLE = "SELECT %s = ANY(repos) AND %s <> ALL(read_only) FROM hub.installation_reach WHERE org_id = %s"
"""Whether the installation may write the repository, as `agent_hub.pulls.device_writer` asks it of the kept answer."""


@pytest.mark.parametrize("only_read", [True, False])
def test_a_repository_the_installation_may_only_read_stays_so_under_its_new_name(
    listed: World, only_read: bool
) -> None:
    """The kept answer names the repositories the installation may only read by their names too: a rename moves that
    name with the repository, so the renamed one has a writer exactly when it had one before, under both names."""
    kept = [OLD] if only_read else []
    listed.writer.execute("UPDATE hub.installation_reach SET read_only = %s WHERE org_id = %s", (kept, ORG))
    told(listed, "renamed", NEW, before=OLD)
    reach = listed.one("SELECT repos, read_only FROM hub.installation_reach WHERE org_id = %s", ORG)
    assert reach == (sorted([HOME, NEW]), [NEW] if only_read else [])
    for asked in (OLD, NEW):
        name = repo_names.present(asked)
        assert listed.one(WRITABLE, name, name, ORG) == (not only_read,)
    # the repository beside it is judged as before
    assert listed.one(WRITABLE, HOME, HOME, ORG) == (True,)


def test_an_older_answer_of_the_installations_never_takes_the_delivery_back(listed: World) -> None:
    before, ident = settings(listed, OLD), row_of(listed)
    told(listed, "renamed", NEW, before=OLD)
    listed.pass_(30)  # the facts of the answer asked for before the rename still name the old one
    followed(listed, before, ident, "event")


def test_the_comparison_finds_a_rename_without_a_delivery_and_says_so(
    listed: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A rename from before the hub followed any, as that of `DFXswiss/api`, is repaired by the first pass alike."""
    before, ident = settings(listed, OLD), row_of(listed)
    listed.clock.advance(600)
    says(listed, HOME, NEW, **{NEW: IDENT})
    with caplog.at_level(logging.WARNING):
        listed.pass_()
    followed(listed, before, ident, "comparison")
    assert caplog.text.count("a defect of the event path") == 1
    caplog.clear()
    listed.pass_(60)
    assert "defect of the event path" not in caplog.text


def test_a_repository_covered_under_the_new_name_before_the_repair_is_one_repository_after_it(listed: World) -> None:
    """What the records of a rename from before show: the listed row under the old name, the same GitHub ID covered
    beside it under the new one, and a link made under each name."""
    before, ident = settings(listed, OLD), row_of(listed)
    listed.writer.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, default_branch, state, due_at,"
        " first_seen_at) VALUES (%s, %s, %s, %s, true, 'main', 'covered', %s, %s)",
        (uuid4(), ORG, NEW, IDENT, listed.clock(), listed.clock()),
    )
    newer = listed.task(2)
    listed.linked(NEW, 7, newer, "b")
    listed.clock.advance(600)
    says(listed, HOME, NEW, **{NEW: IDENT})
    listed.pass_()
    assert listed.states()[NEW] == "retired"  # read as the listed repository it is, and by no second reader
    assert [row[2] for row in core(listed) if row[0] == NEW] == [ident]
    found = settings(listed, NEW)
    assert found["merge_grant"] == before["merge_grant"]
    assert found["core_merge_rule"] == before["core_merge_rule"]
    assert len(found["pr_link_pull"]) == 2
    # both links are marked as the links of one pull request
    marks = listed.writer.execute("SELECT DISTINCT same_tag FROM hub.pr_link WHERE same_tag IS NOT NULL").fetchall()
    assert len(marks) == 1


def test_the_versioned_list_with_the_new_name_keeps_the_row(listed: World) -> None:
    before, ident = settings(listed, OLD), row_of(listed)
    listed.writer.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, default_branch, state, due_at,"
        " first_seen_at) VALUES (%s, %s, %s, %s, true, 'main', 'covered', %s, %s)",
        (uuid4(), ORG, NEW, IDENT, listed.clock(), listed.clock()),
    )
    listed.core(HOME, NEW)
    followed(listed, before, ident, "list")


def test_the_versioned_list_with_the_old_name_lists_no_second_row(listed: World) -> None:
    before, ident = settings(listed, OLD), row_of(listed)
    told(listed, "renamed", NEW, before=OLD)
    listed.core(HOME, OLD)  # a hub whose file was written before the rename
    followed(listed, before, ident, "event")
    assert len(core(listed)) == 2


def test_another_repository_that_takes_the_old_name_gets_nothing_of_the_renamed_one(listed: World) -> None:
    before, ident = settings(listed, OLD), row_of(listed)
    told(listed, "renamed", NEW, before=OLD)
    listed.clock.advance(600)
    told(listed, "created", OLD, ident=OTHER_IDENT)
    assert former(listed) == [(OLD, IDENT, NEW, True, "event")]
    assert (repo_names.present(OLD), repo_names.present(NEW)) == (OLD, NEW)
    says(listed, HOME, NEW, OLD, **{NEW: IDENT, OLD: OTHER_IDENT})
    listed.pass_(60)
    assert settings(listed, NEW) == before
    assert not any(settings(listed, OLD).values())
    assert [(row[0], row[1]) for row in core(listed) if row[0] != HOME] == [(NEW, IDENT)]
    assert row_of(listed, NEW) == ident
    assert listed.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", OLD) == (OTHER_IDENT,)
    # a list written before the rename means the renamed repository, never the one that has the name now
    listed.core(HOME, OLD)
    assert [(row[0], row[1]) for row in core(listed) if row[0] != HOME] == [(NEW, IDENT)]


def test_a_push_to_another_repository_of_the_name_is_no_move_of_the_listed_one(listed: World) -> None:
    (hook,) = listed.one("SELECT id FROM hub.github_hook WHERE owner = 'example-org'")
    for ident, moves in ((OTHER_IDENT, 0), (IDENT, 1)):
        payload = gh.push(github(OLD, ident), "refs/heads/main", "1" * 40, "2" * 40, 0)
        listed.delivered(hook, OLD, "push", payload=payload)
        relay.drain(listed.context)
        found = listed.one("SELECT count(*) FROM hub.core_base_move WHERE repo_id = %s", row_of(listed))
        assert found == (moves,)


def held(world: World, table: str, name: str = OLD) -> list[str]:
    """The names only the hub gives that rows of `table` which left `name` are held under."""
    rows = world.writer.execute(f"SELECT repo FROM hub.{table} WHERE repo LIKE %s ORDER BY 1", (name + ".held-%",))
    return [row[0] for row in rows.fetchall()]


def covers(world: World, name: str) -> bool:
    """Whether the grant of `listed` lets its person ask for a merge into the repository that has the name now."""
    found = grants.covering(world.writer, UUID(ORG), person=PERSON, repo=name, base="develop", now=world.clock())
    return found is not None


def order(world: World, name: str) -> None:
    """A merge order for the repository and a lead of a pull request of it."""
    now = world.clock()
    world.writer.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, until, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, 'develop', NULL, %s, %s)",
        (uuid4(), ORG, ORG, PERSON, name, PERSON, now),
    )
    world.writer.execute(
        "INSERT INTO hub.orchestrator_lead (user_id, target, repo, number, holder_name, since, until, way)"
        " VALUES (%s, %s, %s, 7, 'hosted', %s, %s, 'set')",
        (PERSON, f"{name}#7", name, now, now + timedelta(days=1)),
    )


def test_the_comparison_finds_a_rename_and_the_taken_name_at_once(listed: World) -> None:
    """Nothing says since when the name is taken: a grant and an order may be of either repository, so they are held
    and apply to neither, while rules and links are of the listed one."""
    order(listed, OLD)
    before = settings(listed, OLD)
    assert covers(listed, OLD)
    listed.clock.advance(600)
    says(listed, HOME, NEW, OLD, **{NEW: IDENT, OLD: OTHER_IDENT})
    listed.pass_()
    assert (covers(listed, OLD), covers(listed, NEW)) == (False, False)
    orders = {table.name for table in renames.TABLES if table.orders}
    found, left = settings(listed, NEW), settings(listed, OLD)
    for table in SETTINGS:
        assert (found[table], left[table]) == ([] if table in orders else before[table], [])
    # each is kept as it was, open and under a name no repository of GitHub can have
    for table in ("merge_grant", "auto_merge_order", "orchestrator_lead"):
        [name] = held(listed, table)
        assert name.startswith(f"{OLD}.held-{IDENT}-")
        assert name.endswith(".git")
        if table in SETTINGS:
            assert settings(listed, name)[table] == before[table]
    assert former(listed) == [(OLD, IDENT, NEW, True, "comparison")]
    assert repo_names.present(OLD) == OLD


def test_the_grant_of_a_renamed_repository_covers_it_and_not_the_one_that_takes_the_name(listed: World) -> None:
    told(listed, "renamed", NEW, before=OLD)
    assert covers(listed, NEW)
    listed.clock.advance(600)
    told(listed, "created", OLD, ident=OTHER_IDENT)
    assert (covers(listed, OLD), covers(listed, NEW)) == (False, True)


def test_two_listed_repositories_that_swap_their_names_keep_what_is_their_own(listed: World) -> None:
    """The three deliveries of a swap in their order: the rows of each repository and its entry of a versioned list
    follow GitHub's ID at every step."""
    between, other = "example-org/between", NEW
    listed.core(HOME, OLD, other)
    listed.writer.execute("UPDATE hub.core_repo SET github_id = %s WHERE full_name = %s", (OTHER_IDENT, other))
    before, rows = settings(listed, OLD), {IDENT: row_of(listed, OLD), OTHER_IDENT: row_of(listed, other)}
    policies = {OLD: "of the first", other: "of the second"}
    steps = (  # the new name, the one before, whose it is, and the names of both repositories after it
        (between, OLD, IDENT, between, other),
        (OLD, other, OTHER_IDENT, between, OLD),
        (other, between, IDENT, other, OLD),
    )
    for name, was, ident, first, second in steps:
        listed.clock.advance(600)
        told(listed, "renamed", name, before=was, ident=ident)
        assert {row[1]: (row[0], row[2]) for row in core(listed) if row[0] != HOME} == {
            IDENT: (first, rows[IDENT]),
            OTHER_IDENT: (second, rows[OTHER_IDENT]),
        }
        assert settings(listed, first) == before
        assert not any(settings(listed, second).values())
        assert (covers(listed, first), covers(listed, second)) == (True, False)
        assert repo_names.entry(policies, first) == "of the first"
        assert repo_names.entry(policies, second) == "of the second"
        assert (repo_names.listed(OLD, policies), repo_names.listed(other, policies)) == (first, second)


def test_the_comparison_follows_two_names_that_were_swapped(listed: World) -> None:
    listed.core(HOME, OLD, NEW)
    listed.writer.execute("UPDATE hub.core_repo SET github_id = %s WHERE full_name = %s", (OTHER_IDENT, NEW))
    before, rows = settings(listed, OLD), {IDENT: row_of(listed, OLD), OTHER_IDENT: row_of(listed, NEW)}
    listed.clock.advance(600)
    says(listed, HOME, NEW, OLD, **{NEW: IDENT, OLD: OTHER_IDENT})
    listed.pass_()
    assert {row[1]: (row[0], row[2]) for row in core(listed) if row[0] != HOME} == {
        IDENT: (NEW, rows[IDENT]),
        OTHER_IDENT: (OLD, rows[OTHER_IDENT]),
    }
    assert settings(listed, NEW)["core_merge_rule"] == before["core_merge_rule"]
    assert settings(listed, OLD)["core_merge_rule"] == []
    assert (covers(listed, OLD), covers(listed, NEW)) == (False, False)  # nothing says when the names changed


def test_a_step_that_is_rolled_back_tells_the_process_none_of_its_names(
    listed: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step fails after it wrote the rename: a writer beside it, and everyone after it, knows the old name alone."""
    seen: list[tuple[str, str]] = []

    def failing(*_args: Any, **_kwargs: Any) -> None:
        with ThreadPoolExecutor(1) as beside:
            seen.append((repo_names.present(OLD), beside.submit(repo_names.present, OLD).result()))
        raise ValueError("invented")

    before = settings(listed, OLD)
    monkeypatch.setattr(store, "advance", failing)
    with contextlib.suppress(Exception):
        told(listed, "renamed", NEW, before=OLD)
    assert seen[0] == (NEW, OLD)
    assert (repo_names.present(OLD), repo_names.renamed(NEW)) == (OLD, False)
    assert settings(listed, OLD) == before
    assert former(listed) == []
    monkeypatch.undo()
    relay.drain(listed.context)  # the same delivery again, which is committed now
    assert repo_names.present(OLD) == NEW
    assert settings(listed, NEW) == before


def taken(world: World, since: datetime | None) -> None:
    """Another repository is covered under the old name, known to have it since `since`."""
    world.writer.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, default_branch, state, due_at,"
        " first_seen_at, name_taken_at) VALUES (%s, %s, %s, %s, true, 'main', 'covered', %s, %s, %s)",
        (uuid4(), ORG, OLD, OTHER_IDENT, world.clock(), world.clock(), since),
    )


def test_a_grant_from_before_the_known_time_of_the_taken_name_moves_and_a_later_one_stays(listed: World) -> None:
    before = settings(listed, OLD)
    later = listed.clock() + timedelta(seconds=300)
    taken(listed, later)
    listed.writer.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, until, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, 'main', true, %s, %s, %s)",
        (uuid4(), ORG, ORG, uuid4(), OLD, later + timedelta(days=1), PERSON, later),
    )
    listed.clock.advance(600)
    says(listed, HOME, NEW, OLD, **{NEW: IDENT, OLD: OTHER_IDENT})
    listed.pass_()
    assert settings(listed, NEW)["merge_grant"] == before["merge_grant"]
    assert [row["base"] for row in settings(listed, OLD)["merge_grant"]] == ["main"]


@pytest.mark.parametrize("known", [True, False])
def test_the_versioned_list_moves_a_grant_only_by_a_known_time_of_the_taken_name(listed: World, known: bool) -> None:
    before = settings(listed, OLD)
    taken(listed, listed.clock() + timedelta(seconds=300) if known else None)
    listed.writer.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, default_branch, state, due_at,"
        " first_seen_at) VALUES (%s, %s, %s, %s, true, 'main', 'covered', %s, %s)",
        (uuid4(), ORG, NEW, IDENT, listed.clock(), listed.clock()),
    )
    listed.clock.advance(600)
    listed.core(HOME, NEW)
    assert settings(listed, NEW)["core_merge_rule"] == before["core_merge_rule"]
    assert settings(listed, NEW)["merge_grant"] == (before["merge_grant"] if known else [])
    assert former(listed) == [(OLD, IDENT, NEW, True, "list")]


def test_a_statement_and_the_memory_name_the_same_repository_for_a_constant(listed: World) -> None:
    def both() -> set[str]:
        repo_names.load(listed.writer)
        return {repo_names.listed(OLD, {OLD}), str(listed.one(f"SELECT {repo_names.stands(OLD)}")[0])}

    assert both() == {OLD}
    now = listed.clock()
    for name, ident, first, until in (("second", 72, 200, None), ("after", 71, 0, 100)):
        listed.writer.execute(
            "INSERT INTO hub.repo_former_name (org_id, full_name, github_id, present_name, renamed_at,"
            " first_renamed_at, taken_at, source) VALUES (%s, %s, %s, %s, %s, %s, %s, 'event')",
            (
                *(ORG, OLD, ident, f"example-org/{name}", now, now + timedelta(seconds=first)),
                None if until is None else now + timedelta(seconds=until),
            ),
        )
    assert both() == {NEW}


def test_a_second_rename_and_the_way_back(listed: World) -> None:
    before, ident = settings(listed, OLD), row_of(listed)
    told(listed, "renamed", NEW, before=OLD)
    listed.clock.advance(600)
    told(listed, "renamed", LATER, before=NEW)
    assert settings(listed, LATER) == before
    assert repo_names.present(OLD) == repo_names.present(NEW) == LATER
    listed.clock.advance(600)
    told(listed, "renamed", OLD, before=LATER)
    assert settings(listed, OLD) == before
    assert row_of(listed) == ident
    assert repo_names.present(NEW) == repo_names.present(LATER) == repo_names.present(OLD) == OLD


def test_a_rename_changes_nothing_of_another_organization_or_owner(listed: World) -> None:
    listed.core("example-org/theirs", org=OTHER_ORG)
    theirs = core(listed, OTHER_ORG)
    told(listed, "renamed", NEW, before=OLD)
    assert core(listed, OTHER_ORG) == theirs
    assert [row[0] for row in listed.writer.execute("SELECT org_id::text FROM hub.repo_former_name")] == [ORG]
    # the delivery of an owner's webhook that names a repository of another owner is not believed
    (hook,) = listed.one("SELECT id FROM hub.github_hook WHERE owner = 'example-org'")
    payload = {"action": "renamed", **gh.repository(github("foreign/thing"))}
    payload["changes"] = {"repository": {"name": {"from": "before"}}}
    listed.delivered(hook, "foreign/thing", "repository", "renamed", payload=payload)
    relay.drain(listed.context)
    assert former(listed) == [(OLD, IDENT, NEW, False, "event")]


RULE_OF = (
    "SELECT mr.merge_after FROM hub.core_repo r LEFT JOIN hub.core_merge_rule mr ON mr.org_id = r.org_id"
    " AND mr.repo = lower(r.full_name) AND mr.base = 'develop' WHERE r.github_id = %s AND r.unlisted_at IS NULL"
)
"""The merge rule of a listed repository, joined as `agent_hub.automerge.hubdecide` does."""


def test_a_rule_another_one_replaced_applies_to_no_repository_that_gets_the_name_later(listed: World) -> None:
    listed.writer.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)"
        " VALUES (%s, %s, 'develop', 'both', 'all', %s, %s)",
        (ORG, NEW, PERSON, listed.clock()),
    )
    told(listed, "renamed", NEW, before=OLD)
    rows = listed.writer.execute("SELECT repo, merge_after, pulls FROM hub.core_merge_rule ORDER BY 1").fetchall()
    [aside] = held(listed, "core_merge_rule")
    assert rows == [(NEW, "both", "all"), (aside, "review1", "admins")]  # kept as it was, and live nowhere
    listed.clock.advance(600)
    told(listed, "created", OLD, ident=OTHER_IDENT)
    listed.writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at) VALUES (%s, %s, %s, %s, %s)",
        (uuid4(), ORG, OLD, OTHER_IDENT, listed.clock()),
    )
    assert [listed.one(RULE_OF, ident) for ident in (IDENT, OTHER_IDENT)] == [("both",), (None,)]


def test_a_failure_of_the_rename_leaves_the_delivery_handed_on(listed: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> bool:
        raise ValueError("invented")

    before = settings(listed, OLD)
    monkeypatch.setattr(renames, "apply", broken)
    told(listed, "renamed", NEW, before=OLD)
    assert settings(listed, OLD) == before
    assert relay.drain(listed.context) == 0  # no delivery waits behind it
    monkeypatch.undo()


def test_a_repository_github_names_without_an_answer_time_is_compared_only_before_a_rename(listed: World) -> None:
    told(listed, "renamed", NEW, before=OLD)
    listed.facts = {name: replace(known, asked_at=None) for name, known in listed.facts.items()}
    listed.pass_(600)
    assert [row[0] for row in core(listed)] == sorted([NEW, HOME])


def test_every_table_the_rename_moves_has_its_columns(world: World) -> None:
    """Each statement runs on the schema, and no table of the hub with a repository's name is left unnamed."""
    now: datetime = world.clock()
    aside = renames.aside(OLD, IDENT, now, "held")
    asked = {"org": UUID(ORG), "old": OLD, "new": NEW, "held": aside, "taken": None, "now": now, "id": IDENT}
    for table in renames.TABLES:
        world.writer.execute(renames._moving(table), asked)
        world.writer.execute(renames._holding(table), asked)
    world.writer.execute(renames.LEADS_HELD, asked)
    named = {
        row[0]
        for row in world.writer.execute(
            "SELECT c.table_name FROM information_schema.columns c JOIN information_schema.tables t"
            " USING (table_schema, table_name) WHERE c.table_schema = 'hub' AND t.table_type = 'BASE TABLE'"
            " AND c.column_name = 'repo' AND c.data_type = 'text'"
        ).fetchall()
    }
    # rows no writer changes, which are history; the leads with a statement of their own; and the totals of releases,
    # which the change of the repository's name marks and the job counts again (the two tests below)
    own = {"merge_operation", "orchestrator_lead", "release_total"}
    assert named - {table.name for table in renames.TABLES} == own


def release_of(world: World, repo: UUID) -> None:
    """An open release pull request of a listed repository."""
    now = world.clock()
    world.writer.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 9,"
        " 'Invented release', 'dev-one', false, 'open', 'main', 'staging', %s, %s, %s, 'release', true, false, true,"
        " %s, 'reconcile')",
        (uuid4(), ORG, repo, "a" * 40, now, now, now),
    )


def counted(world: World) -> list[tuple[Any, ...]]:
    """The totals of `PERSON` after a step of their job: repository, organizations that keep the release, grants."""
    with world.writer.transaction():
        totals.step(world.writer, world.clock())
    return world.writer.execute(
        "SELECT repo, reviews, places FROM hub.release_total WHERE person_id = %s AND number = 9 ORDER BY 1", (PERSON,)
    ).fetchall()


def marked(world: World) -> bool:
    """Whether a mark of the organization stands: no page shows a total until the job counted again."""
    (found,) = world.one("SELECT EXISTS (SELECT 1 FROM hub.release_total_due WHERE org_id = %s)", ORG)
    return bool(found)


@pytest.fixture
def released(listed: World) -> World:
    """`PERSON` is a member with a live grant for the release of the listed repository, and both are counted."""
    now = listed.clock()
    listed.writer.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'user', 'member', 0)",
        (ORG, PERSON),
    )
    listed.writer.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", (ORG, ORG)
    )
    listed.writer.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", (ORG, PERSON)
    )
    listed.writer.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, until, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, 'main', true, NULL, %s, %s)",
        (uuid4(), ORG, ORG, PERSON, OLD, PERSON, now),
    )
    release_of(listed, row_of(listed))
    assert counted(listed) == [(OLD, 1, 1)]
    assert not marked(listed)
    return listed


def test_the_totals_of_a_release_follow_a_rename_and_not_the_one_that_takes_the_name(released: World) -> None:
    told(released, "renamed", NEW, before=OLD)
    assert marked(released)
    assert counted(released) == [(NEW, 1, 1)]
    released.clock.advance(600)
    told(released, "created", OLD, ident=OTHER_IDENT)
    assert counted(released) == [(NEW, 1, 1)]
    other = uuid4()
    released.writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at) VALUES (%s, %s, %s, %s, %s)",
        (other, ORG, OLD, OTHER_IDENT, released.clock()),
    )
    release_of(released, other)
    assert counted(released) == [(NEW, 1, 1), (OLD, 1, 0)]  # its own release, without the grant of the renamed one


def test_the_totals_of_a_release_count_no_grant_that_is_held(released: World) -> None:
    """Nobody knows since when the old name is taken, so the grant is held and the release stands under the new name."""
    released.clock.advance(600)
    says(released, HOME, NEW, OLD, **{NEW: IDENT, OLD: OTHER_IDENT})
    released.pass_()
    assert marked(released)
    assert counted(released) == [(NEW, 1, 0)]
