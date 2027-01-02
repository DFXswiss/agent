"""The set of covered repositories (ADR-4518, `agent_hub.pulls.covered.repos`) on a real PostgreSQL: every repository
of every owner with an active owner webhook that the organization's installations reach, beside the core repositories,
whose list and rows never change; one no installation reaches is shown as not installed, and only a complete answer of
GitHub takes one away."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import RepositoryFacts
from agent_hub.pulls import jobs, shown
from agent_hub.pulls.covered import created, delivery, reader, repos, store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.dfx_app.support import GitHub as AppGitHub
from tests.platform.hub.dfx_app.support import provider as app_provider
from tests.platform.hub.pulls.covered.support import HEAD, HOME, ORG, OTHER_ORG, World, fact, until_blocked

OWNERS = ("home-org", "second-org", "third-org", "fourth-org")
FACTS_OF = repos.facts_of
"""The job's own source of GitHub's facts, which the fixture `world` replaces."""


class Installed:
    """What `github_access.InstalledRepositories` is to a scope: the names, with the facts of the same answer."""

    def __init__(self, facts: dict[str, RepositoryFacts]) -> None:
        self.facts = facts

    def __call__(self) -> frozenset[str]:
        return frozenset(self.facts)

    def answer(self) -> tuple[frozenset[str], dict[str, RepositoryFacts]]:
        return frozenset(self.facts), self.facts


@pytest.fixture
def covered(world: World) -> World:
    """Four covered owners, one of them the owner of the only core repository."""
    for owner in OWNERS:
        world.hook(owner)
    world.core(HOME)
    world.reach(HOME, "home-org/tool", "second-org/app", "third-org/app", "fourth-org/app")
    return world


def test_every_reached_repository_of_every_owner_but_the_core_ones_is_covered(covered: World) -> None:
    covered.facts = {"second-org/app": fact(github_id=71, default_branch="trunk")}
    assert covered.pass_() == 4
    assert covered.states() == dict.fromkeys(
        ("home-org/tool", "second-org/app", "third-org/app", "fourth-org/app"), "covered"
    )
    assert covered.one(
        "SELECT github_id, private, archived, default_branch, read_at, reconciled_at, due_at, first_seen_at"
        " FROM hub.covered_repo WHERE full_name = 'second-org/app'"
    ) == (71, True, False, "trunk", None, None, covered.clock(), covered.clock())
    # a second pass changes nothing, also when GitHub names no default branch this time
    covered.facts = {"second-org/app": fact(github_id=71, default_branch=None)}
    assert covered.pass_(60) == 0


def test_a_new_repository_and_a_fifth_owner_are_covered_without_a_code_change(covered: World) -> None:
    covered.pass_()
    covered.reach(HOME, "home-org/tool", "second-org/app", "second-org/new", "third-org/app", "fourth-org/app", "e/x")
    assert covered.pass_(60) == 1
    assert covered.states()["second-org/new"] == "covered"
    assert "e/x" not in covered.states()  # reached, but without a webhook
    covered.hook("e")
    assert covered.pass_(60) == 1
    assert covered.states()["e/x"] == "covered"


def test_the_core_repositories_keep_their_rows_and_nothing_counts_twice(covered: World) -> None:
    listed = "SELECT array_agg(r ORDER BY r.full_name) FROM hub.core_repo r"
    before = covered.one(listed)
    covered.pass_()
    assert covered.one(listed) == before
    assert HOME not in covered.states()
    assert covered.one("SELECT count(*) FROM hub.core_repo r JOIN hub.covered_repo c USING (full_name)") == (0,)
    assert covered.one("SELECT count(*) FROM hub.core_pull") == (0,)
    # one that becomes a core repository counts by its core rows at once, and the next pass retires it here
    covered.core(HOME, "home-org/tool")
    assert "home-org/tool" not in dict(covered.countable())
    assert covered.pass_(60) == 1
    assert covered.states()["home-org/tool"] == "retired"
    # one that stops being a core repository is covered again by the next answer
    covered.core(HOME)
    assert covered.pass_(60) == 1
    assert covered.states()["home-org/tool"] == "covered"


def test_an_archived_repository_is_shown_and_not_counted(covered: World) -> None:
    covered.facts = {"third-org/app": fact(archived=True)}
    covered.pass_()
    assert covered.states()["third-org/app"] == "archived"
    assert covered.unreadable() == [("third-org/app", "archived")]
    assert "third-org/app" not in dict(covered.countable())
    assert "third-org/app" not in {repo.full_name for repo in store.readable(covered.writer, ORG)}
    covered.writer.execute("UPDATE hub.covered_repo SET due_at = 'infinity', read_failure = 'timeout'")
    covered.facts = {"third-org/app": fact(archived=False)}
    covered.pass_(60)
    state = "SELECT state, due_at, reconciled_at, read_failure FROM hub.covered_repo WHERE full_name = 'third-org/app'"
    assert covered.one(state) == ("covered", covered.clock(), None, None)  # read anew at once


# --- the names of deliveries


def test_a_repository_no_installation_reaches_is_shown_as_not_installed(covered: World) -> None:
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    app = covered.hook("second-org", kind="app")
    covered.delivered(hook, "second-org/hidden")
    covered.delivered(hook, "second-org/app")  # reached
    covered.delivered(hook, None, "organization", "member_added")
    covered.delivered(app, "second-org/by-app")  # not the owner's own webhook
    covered.delivered(hook, "stranger/thing")  # an owner without a webhook
    home = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'home-org'")[0]
    covered.delivered(home, HOME)
    covered.pass_()
    assert covered.unreadable() == [("second-org/hidden", "not_installed")]
    assert not {"second-org/by-app", "stranger/thing", HOME} & set(covered.states())
    assert covered.one("SELECT seq FROM hub.covered_cursor WHERE org_id = %s", ORG) == (6,)
    # the installation is given access: covered from the next pass on
    covered.reach(HOME, "home-org/tool", "second-org/app", "second-org/hidden", "third-org/app", "fourth-org/app")
    covered.pass_(60)
    assert covered.states()["second-org/hidden"] == "covered"
    assert covered.unreadable() == []


def test_an_owner_no_installation_reaches_belongs_to_the_organization_of_the_scope(world: World) -> None:
    hook = world.hook("far-org")
    world.reach("other/thing")
    world.reach("third/thing", org=OTHER_ORG)
    world.delivered(hook, "far-org/app")
    world.pass_()
    assert world.states() == {"far-org/app": "not_installed"}
    assert world.states(OTHER_ORG) == {}


def test_an_owner_another_organization_reaches_is_its_own(world: World) -> None:
    world.hook("shared")
    world.hook("theirs")
    world.reach("shared/one", "theirs/two")
    world.pass_()
    assert world.states() == dict.fromkeys(("shared/one", "theirs/two"), "covered")
    # the owner's installation moved to the other organization
    world.clock.advance(60)
    world.reach("shared/one")
    world.reach("shared/three", "theirs/two", org=OTHER_ORG)
    world.pass_()
    assert world.states() == {"shared/one": "covered", "theirs/two": "retired"}
    assert world.states(OTHER_ORG) == dict.fromkeys(("shared/three", "theirs/two"), "covered")


def test_the_stored_deliveries_are_read_once_and_in_batches(covered: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repos, "BATCH", 2)
    monkeypatch.setattr(repos, "BATCHES", 2)
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    for number in range(5):
        covered.delivered(hook, f"second-org/hidden-{number}")
    covered.pass_()
    assert len(covered.unreadable()) == 4
    covered.pass_(60)
    assert len(covered.unreadable()) == 5
    assert covered.one("SELECT seq FROM hub.covered_cursor") == (5,)


def test_a_deleted_repository_is_retired_until_a_newer_word(covered: World) -> None:
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    covered.pass_()
    covered.clock.advance(30)
    covered.delivered(hook, "second-org/app", "repository", "deleted")
    covered.pass_()
    assert covered.states()["second-org/app"] == "retired"
    # the kept answer of the installation is older than the deletion and still names it
    covered.pass_(60)
    assert covered.states()["second-org/app"] == "retired"
    covered.clock.advance(60)
    covered.reach(HOME, "home-org/tool", "second-org/app", "third-org/app", "fourth-org/app")
    covered.pass_()
    assert covered.states()["second-org/app"] == "covered"
    # the last word of a batch counts: deleted and made again, where no installation reaches the new one
    covered.reach(HOME, "home-org/tool", "third-org/app", "fourth-org/app")
    covered.delivered(hook, "second-org/app", "repository", "deleted")
    covered.pass_(60)
    assert covered.states()["second-org/app"] == "retired"
    covered.delivered(hook, "second-org/app", "repository", "deleted")
    covered.delivered(hook, "second-org/app", "repository", "created")
    covered.pass_(60)
    assert covered.states()["second-org/app"] == "not_installed"


def test_an_old_name_of_a_repository_that_is_reached_is_retired(covered: World) -> None:
    """The stored deliveries go back to before a repository was renamed: GitHub's ID in them tells the old name."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    home = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'home-org'")[0]
    covered.writer.execute("UPDATE hub.core_repo SET github_id = 5 WHERE full_name = %s", (HOME,))
    covered.facts = {"second-org/app": fact(github_id=71)}
    covered.delivered(hook, "second-org/before", github_id=71)
    covered.delivered(home, "home-org/core-before", github_id=5)
    covered.delivered(hook, "second-org/hidden", github_id=99)
    covered.pass_()
    assert covered.unreadable() == [("second-org/hidden", "not_installed")]
    assert (covered.states()["second-org/before"], covered.states()["home-org/core-before"]) == ("retired", "retired")
    assert covered.one("SELECT github_id FROM hub.covered_repo WHERE full_name = 'second-org/hidden'") == (99,)
    # a late delivery under the old name, with and without the ID, does not bring it back
    covered.delivered(hook, "second-org/before", github_id=71)
    covered.pass_(60)
    covered.delivered(hook, "second-org/before")
    covered.pass_(60)
    assert covered.unreadable() == [("second-org/hidden", "not_installed")]
    # nor does one whose body is too long to read: a retired name keeps its ID (`repos._named`)
    covered.delivered(hook, "second-org/before", github_id=71, pad=repos.BODY_MAX)
    covered.pass_(60)
    assert covered.unreadable() == [("second-org/hidden", "not_installed")]
    assert covered.one("SELECT github_id FROM hub.covered_repo WHERE full_name = 'second-org/before'") == (71,)


def test_an_old_name_is_retired_when_the_present_one_is_known_later(covered: World) -> None:
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    covered.delivered(hook, "second-org/before")  # a body without the ID
    covered.pass_()
    assert covered.unreadable() == [("second-org/before", "not_installed")]
    covered.delivered(hook, "second-org/before", github_id=71)
    covered.pass_(60)
    assert covered.unreadable() == [("second-org/before", "not_installed")]  # no reached repository has this ID yet
    covered.facts = {"second-org/app": fact(github_id=71)}
    covered.pass_(60)
    assert covered.unreadable() == []
    assert covered.states()["second-org/before"] == "retired"


def test_of_two_names_nobody_reaches_the_newest_one_is_shown(covered: World) -> None:
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    covered.delivered(hook, "second-org/z-first", github_id=80)
    covered.delivered(hook, "second-org/second", github_id=80)
    covered.pass_()
    assert covered.unreadable() == [("second-org/second", "not_installed")]
    covered.delivered(hook, "second-org/third", github_id=80)
    covered.pass_(60)
    assert covered.unreadable() == [("second-org/third", "not_installed")]


def test_a_delivery_after_the_deletion_does_not_bring_the_name_back(covered: World) -> None:
    """The check of a deleted repository ends after it: its delivery comes behind the one of the deletion."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    covered.delivered(hook, "second-org/gone")
    covered.delivered(hook, "second-org/gone", "repository", "deleted")
    covered.delivered(hook, "second-org/gone", "check_run", "completed")
    covered.pass_()
    # its row keeps the deletion, with the time the hub received it (`repos.SEEN_NEW`), and shows nothing
    assert covered.states()["second-org/gone"] == "retired"
    kept = "SELECT read_at, github_id FROM hub.covered_repo WHERE full_name = 'second-org/gone'"
    assert covered.one(kept) == (covered.clock(), None)
    assert covered.unreadable() == []
    # the answer of the installations is older than the deletion: it does not bring the name back either
    covered.reach(HOME, "home-org/tool", "second-org/app", "second-org/gone", "third-org/app", "fourth-org/app")
    covered.writer.execute("UPDATE hub.installation_reach SET read_at = read_at - interval '1 minute'")
    covered.pass_(60)
    assert covered.states()["second-org/gone"] == "retired"


def test_a_body_that_is_too_long_is_not_read(covered: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repos, "BODY_MAX", 10)
    monkeypatch.setattr(repos, "READ", 1)
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    covered.delivered(hook, "second-org/long", github_id=81)
    covered.delivered(hook, "second-org/other")
    covered.pass_()
    ids = "SELECT array_agg(github_id) FROM hub.covered_repo WHERE state = 'not_installed'"
    assert covered.one(ids) == ([None, None],)


@pytest.mark.parametrize(
    ("body", "found"),
    [
        (b'{"repository": {"id": 7}}', 7),
        (b'{"repository": {"id": "7"}}', None),
        (b'{"repository": {"id": true}}', None),
        (b'{"repository": {"id": 0}}', None),
        (b'{"repository": {"id": 9223372036854775808}}', None),
        (b'{"repository": null}', None),
        (b"[]", None),
        (b"\xff", None),
    ],
)
def test_the_id_in_a_stored_body(body: bytes, found: int | None) -> None:
    assert repos.repository_id(body) == found


# --- what takes a repository away


@pytest.mark.parametrize("case", ["partial", "no_scope", "other_scope", "empty", "other_answer"])
def test_an_incomplete_answer_removes_nothing(covered: World, case: str) -> None:
    covered.pass_()
    before = covered.states()
    if case == "partial":
        covered.reach(HOME, "home-org/tool", "second-org/app", partial=True)
    elif case == "empty":
        covered.reach()
    else:
        covered.reach(HOME)
    if case == "no_scope":  # a process without an answer of its own, such as one that just started
        covered.scope = None
    elif case == "other_scope":
        covered.scope = SimpleNamespace(org_id=OTHER_ORG)  # type: ignore[assignment]
    elif case == "other_answer":
        assert covered.scope is not None
        covered.scope.set_installed(frozenset({HOME, "second-org/app"}))
    covered.pass_(60)
    assert covered.states() == before


def test_a_complete_answer_takes_a_repository_away_and_deletes_no_row(covered: World) -> None:
    covered.facts = {"second-org/app": fact(github_id=71), "third-org/app": fact(github_id=72)}
    covered.pass_()
    covered.reach(HOME, "home-org/tool", "second-org/renamed")
    covered.facts = {"second-org/renamed": fact(github_id=71)}
    covered.pass_(60)
    assert covered.states() == {
        "home-org/tool": "covered",
        "second-org/app": "retired",  # GitHub reaches the same repository under its new name
        "second-org/renamed": "covered",
        "third-org/app": "not_installed",
        "fourth-org/app": "not_installed",
    }
    covered.pass_(60)
    assert covered.states()["second-org/app"] == "retired"


def test_an_owner_whose_webhook_ended_is_no_longer_covered(covered: World) -> None:
    covered.pass_()
    covered.retire_hook("third-org")
    covered.pass_(60)
    assert covered.states()["third-org/app"] == "retired"
    # an old secret that still works for a day keeps the owner covered
    covered.writer.execute(
        "UPDATE hub.github_hook SET retired_at = %s WHERE owner = 'third-org'", (covered.clock() + timedelta(days=1),)
    )
    covered.pass_(60)
    assert covered.states()["third-org/app"] == "covered"


def test_a_refused_repository_stays_refused_until_the_reader_was_answered(covered: World) -> None:
    covered.pass_()
    covered.writer.execute("UPDATE hub.covered_repo SET state = 'forbidden' WHERE full_name = 'second-org/app'")
    covered.pass_(60)
    assert covered.states()["second-org/app"] == "forbidden"
    assert covered.unreadable() == [("second-org/app", "forbidden")]


def test_a_pass_beside_another_one_writes_nothing(covered: World, migrated_db: HubDatabase) -> None:
    with migrated_db.connect(migrated_db.writer_role) as other:
        other.execute(repos.LOCK, (ORG,))
        assert covered.pass_() == 0
    assert covered.states() == {}
    assert covered.pass_() == 4


def test_a_large_set_is_written_in_batches(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repos, "WRITE", 2)
    world.hook("big-org")
    world.reach(*(f"big-org/app-{number}" for number in range(5)))
    assert world.pass_() == 5
    assert len(world.states()) == 5
    # and a change of all of them is taken and written in batches too
    asked = world.clock.advance(1)
    world.facts = {f"big-org/app-{number}": fact(archived=True, asked_at=asked) for number in range(5)}
    assert world.pass_(60) == 5
    assert set(world.states().values()) == {"archived"}


# --- the rows of several repositories are taken in the order of their names

FIRST, SECOND = "second-org/a-z", "second-org/ab"
"""Two names in the order of their bytes, which is the order in which the hub's program sorts them. A database that
compares text by the rules of a language puts the second one first."""
NEW_ROW = (
    "INSERT INTO hub.covered_repo (id, org_id, full_name, state, only_created, read_failure, due_at, first_seen_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)
HELD_ROW = "SELECT id FROM hub.covered_repo WHERE full_name = %s FOR NO KEY UPDATE"


def two_rows(world: World, state: str, *, only_created: bool = False, read_failure: str | None = None) -> None:
    """The rows of `FIRST` and `SECOND`, the later name written first, so a statement that takes the rows as it finds
    them comes to the later name first."""
    now = world.clock()
    for name in (SECOND, FIRST):
        world.writer.execute(NEW_ROW, (uuid4(), ORG, name, state, only_created, read_failure, now, now))


def deleted(world: World) -> Any:
    two_rows(world, "covered")
    at = world.clock().isoformat()

    def work(connection: Any) -> None:  # as a batch of deliveries does: the hold by the names, then the write by ID
        held = repos._hold(connection, UUID(ORG), [SECOND, FIRST])
        rows = [{"id": str(ident), "at": at} for ident in held.values()]
        connection.execute(repos.DELETED, {"rows": Jsonb(rows)})

    return work


def retired(world: World) -> Any:
    two_rows(world, "covered", only_created=True)  # neither has an open pull request the platform created
    return lambda connection: connection.execute(created.RETIRED)


def revived(world: World) -> Any:
    two_rows(world, "retired")
    now = world.clock()
    for name in (SECOND, FIRST):  # a request kept a release pull request in each
        assert created.keep(world.writer, UUID(ORG), (name, 1), HEAD, now=now, home=ORG)
    return lambda connection: connection.execute(created.REVIVED, created.revived_by(now, ORG))


def readerless(world: World) -> Any:
    two_rows(world, "not_installed", read_failure="not_configured")  # the organization took its installation back
    return lambda connection: connection.execute(created.READERLESS, {"home": ORG})


def paused(world: World) -> Any:
    two_rows(world, "covered")  # neither was read completely yet, and the budget holds the reader before both
    ids = [row[0] for row in world.writer.execute("SELECT id FROM hub.covered_repo").fetchall()]

    def work(connection: Any) -> None:
        # whatever plan the database picks: an update alone that went by the index of the names would take the rows
        # in that index's order, which is the order of the names only in a database that compares text by its bytes
        connection.execute("SET LOCAL enable_indexscan = off")
        connection.execute("SET LOCAL enable_bitmapscan = off")
        store.write_paused(connection, ORG, ids)

    return work


@pytest.mark.parametrize("scene", [deleted, retired, revived, readerless, paused])
def test_a_statement_that_writes_several_repositories_takes_their_rows_in_the_order_of_the_names(
    world: World, scene: Any
) -> None:
    """Review 1 of #5442 (to-do 01a2d3de-5295-76e4-88d8-85a4e6a91a1f): a statement of a job that writes the rows of
    several repositories took them as it found them (`repos.DELETED`, `created.RETIRED`, `created.REVIVED`,
    `created.READERLESS`), while every other writer of several rows takes them in the order of their names. Three of
    them take their rows in that order first now, each in its own statement; a batch of deliveries takes them with its
    hold (`repos._hold`) and `DELETED` writes the rows that hold returned, by their IDs.

    Review 2 of #5565 (to-do 01a2d4b8-03c4-72dd-b7df-5a13fc04ed01): the reader's mark of the budget (`store.PAUSED`)
    took its rows as it found them too, and takes them in the order of the names first now (`paused`).

    Three real connections: one holds the row of the earlier name, the statement's own backend is seen waiting for
    that holder (`until_blocked`), and the row of the later name is still free then. Red before: the statement held
    the later name while it waited for the earlier one, so the third connection did not get it."""
    work = scene(world)
    before = world.states()
    errors: list[BaseException] = []
    workers: set[int] = set()

    def run() -> None:
        try:
            with world.pool.connection() as connection, connection.transaction():
                workers.add(connection.info.backend_pid)
                work(connection)
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    with world.pool.connection() as holder:
        holder.execute(HELD_ROW, (FIRST,))  # in a transaction of the holder, open until it lets go
        thread.start()
        try:
            until_blocked(world.writer, holder.info.backend_pid, workers, thread, "the statement")
            with world.writer.transaction(force_rollback=True):
                world.writer.execute(HELD_ROW + " NOWAIT", (SECOND,))
        finally:
            holder.rollback()  # the holder lets go, whatever was seen
            thread.join(30)
    assert not thread.is_alive()
    assert errors == []
    after = world.states()
    assert after[FIRST] == after[SECOND]
    # each wrote both rows; the last two change no state
    assert (after != before) is (scene not in (readerless, paused))
    marked = "SELECT count(*) FROM hub.covered_repo WHERE read_failure IS NOT NULL"
    if scene in (readerless, paused):
        assert world.one(marked) == ((2 if scene is paused else 0),)


def beside_a_holder(world: World, held: str, free: str, work: Any, then: Any = None) -> None:
    """Run `work`, a pass of a job of `world`, on a thread while another connection holds the row of `held`: a backend
    of that pass is seen waiting for that holder (`until_blocked`), and the row of `free` can be taken then (`then`
    looks at what is committed by that time). The holder lets go afterwards, and `work` ends."""
    errors: list[BaseException] = []
    workers = world.lend()

    def run() -> None:
        try:
            work()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    with world.pool.connection() as holder:
        holder.execute(HELD_ROW, (held,))  # in a transaction of the holder, open until it lets go
        thread.start()
        try:
            until_blocked(world.writer, holder.info.backend_pid, workers, thread, "the work")
            with world.writer.transaction(force_rollback=True):
                world.writer.execute(HELD_ROW + " NOWAIT", (free,))
            if then is not None:
                then()
        finally:
            holder.rollback()  # the holder lets go, whatever was seen
            thread.join(30)
    assert not thread.is_alive()
    assert errors == []


def test_the_three_statements_of_a_pass_that_write_repositories_hold_no_row_for_each_other(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5565 (to-do 01a2d43f-cc85-7990-b343-313b4c1d3347): a pass of the job `pulls.covered_created` ran
    `REVIVED`, `RETIRED` and `READERLESS` in one transaction. Each takes its rows in the order of the names, the three
    together did not: the transaction held the later name `REVIVED` wrote while `RETIRED` waited for an earlier one,
    which a writer that goes by the names holds while it waits for the later. Each has a transaction of its own now.
    Three real connections: one holds the row of the earlier name, which the pass is to retire; the pass is seen
    waiting for it, and the row of the later name, which it brought back, is free and committed then. Red before: the
    pass still held the later row, so the third connection did not get it."""
    monkeypatch.setattr(created, "STATE", created._State())
    now = world.clock()
    world.writer.execute(NEW_ROW, (uuid4(), ORG, SECOND, "retired", False, None, now, now))
    world.writer.execute(NEW_ROW, (uuid4(), ORG, FIRST, "covered", True, None, now, now))  # no pull request: retired
    assert created.keep(world.writer, UUID(ORG), (SECOND, 1), HEAD, now=now, home=ORG)  # a request: brought back
    seen: list[str] = []
    beside_a_holder(
        world, FIRST, SECOND, lambda: created.run_job(world.context), lambda: seen.append(world.states()[SECOND])
    )
    assert seen not in ([], ["retired"])  # what the first statement wrote was committed while the second waited
    assert world.states()[FIRST] == "retired"
    assert world.states()[SECOND] == seen[0]


def test_a_repository_delivery_takes_the_rows_of_a_name_in_the_order_of_the_organizations(world: World) -> None:
    """Review 2 of #5565 (to-do 01a2d4b8-03c4-7188-92c9-5641ad38a1a3): a `repository` delivery took the rows of its
    name, one per organization, in the order of the rows' IDs (`delivery.TOLD`), while the job `pulls.covered_created`
    takes the rows of several organizations in the order of the organizations (`created.REVIVED`). With the later
    organization's row the older one, each could hold a row the other waits for. The delivery goes by the
    organizations now. Three real connections: one holds the row of the earlier organization, the delivery's own
    backend is seen waiting for that holder, and the row of the later organization, whose ID is the smaller one, is
    free then. Red before: the delivery held it while it waited."""
    name, now, told = "second-org/app", world.clock(), list[UUID]()
    assert ORG < OTHER_ORG
    rows = {ORG: UUID("00000000-0000-7000-8000-000000000002"), OTHER_ORG: UUID("00000000-0000-7000-8000-000000000001")}
    for org, ident in rows.items():
        world.writer.execute(NEW_ROW, (ident, org, name, "covered", False, None, now, now))
    by_id = "SELECT id FROM hub.covered_repo WHERE id = %s FOR NO KEY UPDATE"
    errors: list[BaseException] = []
    workers: set[int] = set()

    def run() -> None:
        try:
            with world.pool.connection() as connection, connection.transaction():
                workers.add(connection.info.backend_pid)
                payload = {"repository": {"full_name": name}}
                told.extend(delivery.repository_told(connection, "archived", payload, now, now))
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    with world.pool.connection() as holder:
        holder.execute(by_id, (rows[ORG],))  # in a transaction of the holder, open until it lets go
        thread.start()
        try:
            until_blocked(world.writer, holder.info.backend_pid, workers, thread, "the delivery")
            with world.writer.transaction(force_rollback=True):
                world.writer.execute(by_id + " NOWAIT", (rows[OTHER_ORG],))
        finally:
            holder.rollback()  # the holder lets go, whatever was seen
            thread.join(30)
    assert not thread.is_alive()
    assert errors == []
    assert told == [UUID(ORG), UUID(OTHER_ORG)]
    assert (world.states(ORG), world.states(OTHER_ORG)) == ({name: "archived"}, {name: "archived"})
    assert delivery.TOLD.count("ORDER BY c.org_id FOR NO KEY UPDATE") == delivery.TOLD.count("ORDER BY") == 1


def test_a_batch_of_deliveries_takes_every_row_it_writes_in_one_order(covered: World) -> None:
    """The same to-do, for the other job: a batch of the stored deliveries retires the repositories GitHub deleted
    (`DELETED`) and then writes what it learned of other names (`SEEN`), in one transaction. Each statement went by the
    names, the two together did not. The batch takes every row it goes on to write first, in one order (`note`,
    `_hold`). Three real connections: one holds the row of the earlier name, of which the batch learned GitHub's ID;
    the batch is seen waiting for it, and the row of the later name, which GitHub deleted, is free then. Red before:
    the batch had retired the later name and held its row while it waited."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    early, late = "second-org/a-known", "second-org/z-gone"
    covered.delivered(hook, early)
    covered.delivered(hook, late)
    covered.pass_()
    assert (covered.states()[early], covered.states()[late]) == ("not_installed", "not_installed")
    covered.delivered(hook, early, github_id=99)
    covered.delivered(hook, late, "repository", "deleted")
    beside_a_holder(covered, early, late, lambda: covered.pass_(60))
    assert covered.states()[late] == "retired"
    assert covered.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", early) == (99,)


def test_a_batch_of_deliveries_writes_no_row_that_was_added_after_it_took_its_rows(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5565 (merge blocker) and Review 1 at the same head: a batch of the stored deliveries took its rows
    by the names (`_hold`) and retired the deleted ones by the names again (`DELETED`). The hold finds no row of a
    deleted name the hub has none of and takes the row of a later name the batch changes. A batch of the job
    `pulls.covered_created` that adds the row of the deleted name then, takes it and waits for the later one would
    wait for ever: `DELETED` found the new row and waited for it, holding the later one. Both statements write the
    rows the hold returned alone, by their IDs. Two real connections with exactly this order: the batch has taken the
    row of the later name; the other connection adds the row of the earlier, deleted name, commits and holds it as
    that job's batch would; the batch goes on and ends. Red before: the batch waited for the added row, here until
    its lock timeout, as the other side would wait for the later row.

    Review 2 of #5565 (to-do 01a2d4a6-12b6-76ef-a243-9786f85842b1): the batch then moved its cursor past the deletion,
    and the added row stayed `not_installed`, which no later batch retires. A deleted name has a row before the batch
    takes its rows (`unseen`, `SEEN_NEW`); where it has none all the same, as here, where the step that adds the rows
    added none (another hub moved the cursor between the two), the batch writes nothing and keeps its place, and the
    next pass retires the row that was added. Red before: `not_installed` after both passes."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    early, late = "second-org/a-gone", "second-org/z-known"
    covered.delivered(hook, late)
    covered.pass_()
    assert covered.states()[late] == "not_installed"
    assert early not in covered.states()
    before = covered.one("SELECT seq FROM hub.covered_cursor")
    covered.delivered(hook, late, github_id=99)  # the batch changes the row of the later name
    covered.delivered(hook, early, "repository", "deleted")  # and GitHub deleted a repository the hub has no row of
    hold, look = repos._hold, repos.unseen
    monkeypatch.setattr(repos, "unseen", lambda *_given: [])  # the step before added no row of the deleted name
    took: list[list[str]] = []
    with covered.pool.connection() as other:

        def then_added(connection: Any, org_id: Any, names: Any) -> Any:
            held = hold(connection, org_id, names)
            if early in names:
                took.append(sorted(held or ()))
                now = covered.clock()
                other.execute(NEW_ROW, (uuid4(), ORG, early, "not_installed", True, None, now, now))
                other.commit()  # the first transaction of that job's batch: the row of the new name
                other.execute(HELD_ROW, (early,))  # its second one holds that row, and would wait for the later name
                connection.execute("SET LOCAL lock_timeout = '2s'")  # a batch that waits for it fails, and hangs not
            return held

        monkeypatch.setattr(repos, "_hold", then_added)
        try:
            covered.pass_(60)
        finally:
            other.rollback()
    monkeypatch.setattr(repos, "_hold", hold)
    monkeypatch.setattr(repos, "unseen", look)
    assert took == [[late]]  # the hold found the row of the later name alone
    assert covered.states()[early] == "not_installed"  # as it was added: the batch wrote nothing of it
    # and nothing else: it keeps its place, so the deletion is not passed over
    assert covered.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", late) == (None,)
    assert covered.one("SELECT seq FROM hub.covered_cursor") == before
    covered.pass_(60)
    assert covered.states()[early] == "retired"
    assert covered.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", late) == (99,)
    assert covered.one("SELECT seq FROM hub.covered_cursor") == (covered.seq,)
    assert covered.unreadable() == [(late, "not_installed")]


@pytest.mark.parametrize("order", ["before_the_batch", "after_its_hold"])
def test_a_row_another_hub_adds_late_from_an_older_batch_does_not_outlive_the_deletion(
    covered: World, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """Review 2 of #5565 (to-do 01a2d4a6-12b6-76ef-a243-9786f85842b1): another hub read a batch in which a name was
    new and not deleted yet (`unseen`), and commits the row of it (`add_seen`) only after this hub's batch, which holds
    the deletion too, took its rows. That batch found no row, retired none and moved the cursor; the late row stayed
    `not_installed`, and for a covered owner every later pass keeps it so (`_state`). The deletion is kept as a row
    now: this hub adds a `retired` row of the deleted name first, with the time of the deletion, and the late insert
    finds it. Real statements of both hubs, in both orders. Red before, in the order of the finding
    (`after_its_hold`): `not_installed` for ever."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    name, stale = "second-org/a-late", list[dict[str, Any]]()
    covered.pass_()
    covered.delivered(hook, name)
    with monkeypatch.context() as other:  # the other hub reads the batch and is held up before it adds the row
        other.setattr(repos, "add_seen", lambda _pool, _org, rows, _now: stale.extend(rows))
        other.setattr(repos, "note", lambda *_given: False)
        covered.pass_(60)
    assert [(row["name"], row["state"]) for row in stale] == [(name, "not_installed")]
    assert name not in covered.states()
    deleted_at = covered.clock.advance(5)
    covered.delivered(hook, name, "repository", "deleted")

    def late() -> None:
        repos.add_seen(covered.pool, UUID(ORG), stale, covered.clock())

    hold, held = repos._hold, list[list[str]]()

    def then_late(connection: Any, org_id: Any, names: Any) -> Any:
        found = hold(connection, org_id, names)
        if name in names:  # the hold of the batch of deliveries, not the one of the set
            held.append(sorted(found))
            late()  # on a connection of its own, committed while the batch holds its rows
        return found

    if order == "before_the_batch":
        late()
    else:
        monkeypatch.setattr(repos, "_hold", then_late)
    covered.pass_(60)
    monkeypatch.setattr(repos, "_hold", hold)
    assert held == ([] if order == "before_the_batch" else [[name]])  # the batch held the row that keeps the deletion
    row = "SELECT state, read_at FROM hub.covered_repo WHERE full_name = %s"
    assert covered.one(row, name) == ("retired", deleted_at)
    assert covered.one("SELECT seq FROM hub.covered_cursor") == (covered.seq,)
    # GitHub's complete answer does not name it: it stays retired, and is not shown as not installed
    covered.clock.advance(60)
    covered.reach(HOME, "home-org/tool", "second-org/app", "third-org/app", "fourth-org/app")
    covered.pass_()
    assert covered.states()[name] == "retired"
    assert covered.unreadable() == []


def test_a_name_another_repository_takes_between_the_add_and_the_batch_gets_the_id_of_that_repository(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5565 (to-do 01a2d616-024a-7661-9426-423c061ca53e): a pass adds the row of a new name with GitHub's
    ID 1 of its delivery (`add_seen`), and before it reads the batch again (`note`) a delivery of another repository
    comes under the same name, with ID 2. The batch names the row's name with that newer delivery now, and the row
    says an ID already, so its body was passed over: the cursor moved past it with ID 1. A later delivery of
    repository 1 under another name then retired this name as its old one, though repository 2 has it. The pass reads
    the body again where the delivery is no longer the one the row says its ID was read from (`delivery_seq`). Red
    before: ID 1 stayed, and the name was retired."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    reused, renamed = "second-org/a-reused", "second-org/b-renamed"
    covered.pass_()
    covered.delivered(hook, reused, github_id=1)
    add, came = repos.add_seen, list[str]()

    def then_reused(pool: Any, org_id: Any, rows: Any, now: Any) -> None:
        add(pool, org_id, rows, now)
        if rows and not came:  # the row is committed, and the batch is not read again yet
            came.append(reused)
            covered.delivered(hook, reused, github_id=2)

    monkeypatch.setattr(repos, "add_seen", then_reused)
    covered.pass_(60)
    monkeypatch.setattr(repos, "add_seen", add)
    assert came == [reused]
    kept = "SELECT state, github_id FROM hub.covered_repo WHERE full_name = %s"
    assert covered.one(kept, reused) == ("not_installed", 2)
    assert covered.one("SELECT seq FROM hub.covered_cursor") == (covered.seq,)
    read_from = "SELECT delivery_seq FROM hub.covered_repo WHERE full_name = %s"
    assert covered.one(read_from, reused) == (covered.seq,)  # the row says the delivery its ID is of
    # the repository before delivers under another name: the name it had is no old name of it
    covered.delivered(hook, renamed, github_id=1)
    covered.pass_(60)
    assert covered.one(kept, reused) == ("not_installed", 2)
    assert covered.one(kept, renamed) == ("not_installed", 1)
    assert covered.one(read_from, renamed) == (covered.seq,)
    assert {(reused, "not_installed"), (renamed, "not_installed")} <= set(covered.unreadable())


@pytest.mark.parametrize("case", ["after_a_restart", "in_a_later_batch"])
def test_a_name_another_repository_takes_gets_its_id_whichever_hub_reads_the_batch_and_whenever(
    covered: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Review of #5799 (to-do 01a2d65f-7cf4-759b-a5e3-0bafe8b826b4): which delivery a row's ID was read from was kept
    in the memory of the hub process that added the row. A hub that started again, or another hub that took the batch,
    knew nothing of it, and neither did any hub of a row that was added long ago: the row says an ID, so the body of
    the newer delivery, of another repository under the same name, was passed over and the cursor moved on with the
    old ID. The row keeps the delivery itself now (`delivery_seq`), and every newer delivery of the name is read.

    `after_a_restart`: the hub ends after it added the row and before it took the batch; the process that takes the
    batch has no memory of the add. `in_a_later_batch`: the row was taken over completely, and the other repository
    delivers under the name afterwards. Red before, in both: ID 1 stayed, and the delivery of repository 1 under
    another name retired the name."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    reused, renamed = "second-org/a-reused", "second-org/b-renamed"
    kept = "SELECT state, github_id, delivery_seq FROM hub.covered_repo WHERE full_name = %s"
    covered.pass_()
    covered.delivered(hook, reused, github_id=1)
    if case == "after_a_restart":
        before = covered.one("SELECT seq FROM hub.covered_cursor")
        with monkeypatch.context() as ended:  # the row is added and committed; the hub ends before it takes the batch
            ended.setattr(repos, "note", lambda *_given: False)
            covered.pass_(60)
        assert covered.one("SELECT seq FROM hub.covered_cursor") == before
        # what a process knew of its own adds is gone with it; the attribute is the memory of the hub before this change
        monkeypatch.setattr(repos, "ADDED_AT", {}, raising=False)
    else:
        covered.pass_(60)
        assert covered.one("SELECT seq FROM hub.covered_cursor") == (covered.seq,)
    assert covered.one(kept, reused)[:2] == ("not_installed", 1)
    covered.delivered(hook, reused, github_id=2)  # another repository has the name now
    covered.pass_(60)
    assert covered.one(kept, reused) == ("not_installed", 2, covered.seq)
    assert covered.one("SELECT seq FROM hub.covered_cursor") == (covered.seq,)
    covered.delivered(hook, renamed, github_id=1)  # the repository before, under another name
    covered.pass_(60)
    assert covered.one(kept, reused)[:2] == ("not_installed", 2)
    assert covered.one(kept, renamed) == ("not_installed", 1, covered.seq)
    assert {(reused, "not_installed"), (renamed, "not_installed")} <= set(covered.unreadable())


def test_a_batch_another_hub_overtook_writes_nothing(covered: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #5799 (to-do 01a2d6a4-8c0b-7441-a7d4-f7811c94de43): a batch is read without a lock. Hub A reads one
    in which a name the hub has a row of was delivered; before A writes, GitHub deletes the repository and hub B takes
    the deliveries up to the deletion, retires the row and moves the cursor past it. A then read the retired row, and
    wrote what its older batch said: `not_installed` again, with the cursor already past the deletion, which no later
    batch reads. A batch moves the cursor first now, under the locks of its rows and only from the place it was read
    after (`repos.CURSOR`): the overtaken one writes nothing. Real statements of both hubs in exactly this order; this
    is a row that exists, not the late insert of a new one. Red before: `not_installed`, also after GitHub's complete
    answer."""
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    name = "second-org/a-overtaken"
    covered.pass_()
    covered.delivered(hook, name)
    covered.pass_(60)
    assert covered.states()[name] == "not_installed"
    covered.delivered(hook, name)  # what hub A's batch holds: delivered, and not deleted
    read, reads, deleted_at = repos._delivered, list[int](), list[datetime]()

    def then_overtaken(connection: Any, cover: Any) -> Any:
        found = read(connection, cover)
        reads.append(found[0])
        if len(reads) == 2:  # the batch A goes on to write (`note`), read after the step that adds its new rows
            deleted_at.append(covered.clock.advance(5))
            covered.delivered(hook, name, "repository", "deleted")
            monkeypatch.setattr(repos, "_delivered", read)
            repos.run_job(covered.context)  # hub B: a whole pass, committed before A goes on
            assert covered.states()[name] == "retired"
        return found

    monkeypatch.setattr(repos, "_delivered", then_overtaken)
    covered.pass_(60)
    monkeypatch.setattr(repos, "_delivered", read)
    assert len(reads) == 2  # A read its batch once to add and once to write, and ended there
    assert len(deleted_at) == 1
    row = "SELECT state, read_at FROM hub.covered_repo WHERE full_name = %s"
    assert covered.one(row, name) == ("retired", deleted_at[0])
    assert covered.one("SELECT seq FROM hub.covered_cursor") == (covered.seq,)
    # GitHub's complete answer does not name it: it stays retired, and is not shown as not installed
    covered.clock.advance(60)
    covered.reach(HOME, "home-org/tool", "second-org/app", "third-org/app", "fourth-org/app")
    covered.pass_()
    assert covered.states()[name] == "retired"
    assert covered.unreadable() == []


@pytest.mark.parametrize("case", ["between_the_add_and_the_batch", "in_a_later_batch"])
def test_a_name_whose_newer_delivery_is_too_long_to_read_loses_the_id_of_the_repository_before(
    covered: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Review of #5799 (to-do 01a2d6a4-8c0b-7494-adea-7499fb5e5e6f): a name has a row with GitHub's ID 1, and another
    repository, ID 2, delivers under it with a body longer than the hub reads (`repos.BODY_MAX`). The body was left
    out, the row kept ID 1, and the next delivery of the name, a short one, was passed over because the row said an ID.
    A delivery of repository 1 under another name then retired this name as its old one. The ID of a row
    `not_installed` whose newer delivery cannot be read is unknown now (`repos._named`), until a delivery that can be
    read names it. The size bound is the real one. Red before: ID 1 stayed, then the name was retired."""
    assert repos.BODY_MAX == 256 * 1024
    hook = covered.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")[0]
    reused, renamed = "second-org/a-reused", "second-org/b-renamed"
    kept = "SELECT state, github_id, delivery_seq FROM hub.covered_repo WHERE full_name = %s"
    covered.pass_()
    covered.delivered(hook, reused, github_id=1)
    add, came = repos.add_seen, list[str]()

    def then_reused(pool: Any, org_id: Any, rows: Any, now: Any) -> None:
        add(pool, org_id, rows, now)
        if rows and not came:  # the row is committed with ID 1, and the batch is not read again yet
            came.append(reused)
            covered.delivered(hook, reused, github_id=2, pad=repos.BODY_MAX)

    if case == "between_the_add_and_the_batch":
        monkeypatch.setattr(repos, "add_seen", then_reused)
        covered.pass_(60)
        monkeypatch.setattr(repos, "add_seen", add)
        assert came == [reused]
    else:
        covered.pass_(60)
        assert covered.one(kept, reused)[:2] == ("not_installed", 1)
        covered.delivered(hook, reused, github_id=2, pad=repos.BODY_MAX)
        covered.pass_(60)
    assert covered.one("SELECT size > %s FROM hub.github_delivery_raw WHERE seq = %s", repos.BODY_MAX, covered.seq)[0]
    assert covered.one(kept, reused) == ("not_installed", None, covered.seq)
    assert covered.one("SELECT seq FROM hub.covered_cursor") == (covered.seq,)
    covered.pass_(60)  # nothing new: the ID stays unknown
    assert covered.one(kept, reused)[:2] == ("not_installed", None)
    covered.delivered(hook, reused, github_id=2)  # the next delivery of the name, one the hub reads
    covered.pass_(60)
    assert covered.one(kept, reused) == ("not_installed", 2, covered.seq)
    covered.delivered(hook, renamed, github_id=1)  # the repository before, under another name
    covered.pass_(60)
    assert covered.one(kept, reused)[:2] == ("not_installed", 2)
    assert covered.one(kept, renamed) == ("not_installed", 1, covered.seq)
    assert {(reused, "not_installed"), (renamed, "not_installed")} <= set(covered.unreadable())


@pytest.mark.parametrize(
    "statement",
    [
        repos.SEEN_NEW,
        repos.HELD,
        repos.KEEP,
        repos.KEPT_IDS,
        created.KEEP_REPO,
        created.KEEP_NEW_REPO,
        created.RETIRED,
        created.REVIVED,
        created.READERLESS,
        store.PAUSED,
    ],
    ids=[
        *("SEEN_NEW", "HELD", "KEEP", "KEPT_IDS", "KEEP_REPO", "KEEP_NEW_REPO", "RETIRED", "REVIVED", "READERLESS"),
        "PAUSED",
    ],
)
def test_every_statement_that_goes_by_the_names_orders_them_as_the_program_sorts_them(
    world: World, statement: str
) -> None:
    """The same to-do: the chunks of a pass are sorted by the program, by the code points of the names, and a statement
    ordered its rows by the rules of the database's own collation, which can differ for names with a hyphen, a dot or
    a capital letter. Every statement that takes or writes rows in the order of the names names the collation `C`, the
    order of the bytes, which is the program's order. Red before: no statement named it."""
    assert statement.count("ORDER BY") == statement.count('COLLATE "C"') == 1
    names = ["o/a-z", "o/ab", "o/a.b", "o/a_b", "o/Ab", "o/a0", "o/a", "o/ä"]
    rows = world.writer.execute('SELECT n FROM unnest(%s::text[]) AS n ORDER BY n COLLATE "C"', (names,)).fetchall()
    assert [row[0] for row in rows] == sorted(names)


def test_a_name_whose_row_the_pass_could_not_add_is_left_to_the_next_pass(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5442 (to-do 01a2d40d-5ea0-71b7-a2e6-7aef4a94a589): the transaction in which a pass holds rows adds
    no row of a repository. Where the step before it added none, as beside another hub at work, the pass writes
    nothing of that name, and the next one adds it."""
    look = repos.unknown
    monkeypatch.setattr(repos, "unknown", lambda *_given: [])
    assert covered.pass_() == 0
    assert covered.states() == {}
    monkeypatch.setattr(repos, "unknown", look)
    assert covered.pass_(60) == 4
    assert len(covered.states()) == 4


# --- what the page counts


@pytest.mark.parametrize(
    ("read", "interval", "failure", "current"),
    [
        ((0, 0), 300, None, True),
        ((600, 600), 60, None, True),
        ((601, 601), 60, None, False),
        ((3600, 3600), 1800, None, True),
        ((3601, 3601), 1800, None, False),
        ((0, None), 300, None, False),
        ((None, None), 1800, None, False),
        ((0, 0), 300, "timeout", False),
        # Review of #4518: an answer of GitHub after the newest complete reconciliation renews nothing (red before:
        # current), and one that names pull requests still to store takes the count back at once
        ((0, 601), 60, None, False),
        ((0, 3601), 1800, None, False),
        ((0, 0, 0), 300, None, False),
        ((0, 0, 900), 300, None, False),
    ],
)
def test_a_count_is_current_only_after_a_complete_recent_reading(
    world: World, read: tuple[int | None, ...], interval: int, failure: str | None, current: bool
) -> None:
    """`read`: the seconds since GitHub last answered, since the newest complete reconciliation and, where there is a
    third one, since a reconciliation first left pull requests to store."""
    world.hook("a")
    world.reach("a/b")
    world.pass_()

    def ago(seconds: int | None) -> datetime | None:
        return None if seconds is None else world.clock() - timedelta(seconds=seconds)

    world.writer.execute(
        "UPDATE hub.covered_repo SET read_at = %s, reconciled_at = %s, incomplete_since = %s, interval_seconds = %s,"
        " read_failure = %s",
        (ago(read[0]), ago(read[1]), ago(read[2] if len(read) > 2 else None), interval, failure),
    )
    assert repos.countable(world.writer, UUID(ORG), world.clock()) == [("a/b", world.repo("a/b").id, current)]


def test_a_repository_that_enters_another_state_starts_without_its_incomplete_mark(covered: World) -> None:
    covered.pass_()
    name = "third-org/app"
    covered.writer.execute(
        "UPDATE hub.covered_repo SET reconciled_at = %s, incomplete_since = %s WHERE full_name = %s",
        (covered.clock(), covered.clock(), name),
    )
    marks = "SELECT state, reconciled_at, incomplete_since FROM hub.covered_repo WHERE full_name = %s"
    covered.facts = {name: fact(github_id=72)}  # a fact alone changes no state: the mark stays
    covered.pass_(60)
    assert covered.one(marks, name)[0::2] == ("covered", covered.clock() - timedelta(seconds=60))
    covered.facts = {name: fact(github_id=72, archived=True)}
    covered.pass_(60)
    assert covered.one(marks, name) == ("archived", None, None)


# --- what the job stores of the repositories outside the figures


def test_the_job_stores_which_repositories_are_outside_the_figures(covered: World) -> None:
    """Review of #4518: the request counted and listed them itself, without a bound. The job stores the numbers and the
    first names, and the request reads that one row."""
    org = UUID(ORG)
    assert shown.outside(covered.writer, org, True) == {
        "unreadable_total": 0,
        "unreadable": [],
        "pending_total": 0,
        "pending": [],
    }
    covered.facts = {"third-org/app": fact(archived=True)}
    covered.pass_()
    names = ("fourth-org/app", "home-org/tool", "second-org/app")
    expected = {
        "unreadable_total": 1,
        "unreadable": [{"name": "third-org/app", "reason": "archived"}],
        "pending_total": 3,
        "pending": [{"name": name, "reason": "not_read_yet"} for name in names],
    }
    assert shown.outside(covered.writer, org, True) == expected
    # a member gets the numbers alone
    assert shown.outside(covered.writer, org, False) == {**expected, "unreadable": None, "pending": None}
    # the stored row is what the request says until the next pass, and the cursor of the deliveries stays
    covered.writer.execute("UPDATE hub.covered_cursor SET seq = 7 WHERE org_id = %s", (org,))
    covered.writer.execute(
        "UPDATE hub.covered_repo SET reconciled_at = %s WHERE full_name = 'home-org/tool'", (covered.clock(),)
    )
    assert shown.outside(covered.writer, org, True) == expected
    covered.pass_(60)
    after = shown.outside(covered.writer, org, True)
    assert (after["pending_total"], [one["name"] for one in after["pending"]]) == (2, [names[0], names[2]])
    assert covered.one("SELECT seq FROM hub.covered_cursor WHERE org_id = %s", org) == (7,)


def test_the_stored_names_end_at_the_bound_of_the_contract_and_the_numbers_count_all(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repos, "UNREADABLE_MAX", 2)
    monkeypatch.setattr(repos, "PENDING_MAX", 1)
    covered.facts = {f"{owner}/app": fact(archived=True) for owner in ("second-org", "third-org", "fourth-org")}
    covered.reach(HOME, "home-org/tool", "home-org/more", "second-org/app", "third-org/app", "fourth-org/app")
    # a core repository GitHub refuses that the setting does not name is one of the unreadable ones
    covered.writer.execute("UPDATE hub.core_repo SET read_error = 'forbidden', coordinated = true")
    covered.pass_()
    found = shown.outside(covered.writer, UUID(ORG), True)
    assert (found["unreadable_total"], found["pending_total"]) == (4, 2)
    assert found["unreadable"] == [
        {"name": "fourth-org/app", "reason": "archived"},
        {"name": HOME, "reason": "forbidden"},
    ]
    assert found["pending"] == [{"name": "home-org/more", "reason": "not_read_yet"}]
    assert repos.totals(covered.writer, UUID(ORG)) == (3, 2)


def test_a_repository_never_read_whole_is_pending_with_its_reason(covered: World) -> None:
    covered.pass_()
    names = ("fourth-org/app", "home-org/tool", "second-org/app", "third-org/app")
    assert covered.pending() == [(name, "not_read_yet") for name in names]
    failing = "UPDATE hub.covered_repo SET read_failure = %s WHERE full_name = %s"
    covered.writer.execute(failing, ("timeout", "home-org/tool"))
    held = covered.repo("second-org/app").id
    store.write_paused(covered.writer, ORG, [held])
    covered.writer.execute(
        "UPDATE hub.covered_repo SET reconciled_at = %s WHERE full_name = 'third-org/app'", (covered.clock(),)
    )
    assert covered.pending() == [
        ("fourth-org/app", "not_read_yet"),
        ("home-org/tool", "read_failing"),
        ("second-org/app", "budget_pause"),
    ]
    # the pause ends: only its own mark is taken back
    store.write_paused(covered.writer, ORG, [])
    assert dict(covered.pending()) == {
        "fourth-org/app": "not_read_yet",
        "home-org/tool": "read_failing",
        "second-org/app": "not_read_yet",
    }
    # one that was read whole once is counted by its age, not marked
    store.write_paused(covered.writer, ORG, [covered.repo("third-org/app").id])
    assert covered.one("SELECT read_failure FROM hub.covered_repo WHERE full_name = 'third-org/app'") == (None,)
    # neither one that is not read nor one that became a core repository waits for a reading
    covered.writer.execute("UPDATE hub.covered_repo SET state = 'forbidden' WHERE full_name = 'fourth-org/app'")
    covered.core(HOME, "home-org/tool")
    assert covered.pending() == [("second-org/app", "not_read_yet")]


def test_the_facts_come_from_the_scope_and_never_from_the_provider_beside_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one App of DFX Agent: the facts are those of the answer the scope accepted (`reach_answer`), whatever a
    provider would say beside it."""
    held = {"a/b": fact()}
    beside = SimpleNamespace(repository_facts=lambda: {"a/b": fact(archived=True)}, reach_answer=lambda: None)
    monkeypatch.setattr(shared, "current", lambda: beside)
    monkeypatch.setattr(github_access, "process_scope", lambda: None)
    assert FACTS_OF() == {}
    scope = github_access.Scope(ORG, reach=lambda: (frozenset(held), False, held))
    monkeypatch.setattr(github_access, "process_scope", lambda: scope)
    assert FACTS_OF() == {}  # no answer accepted yet
    scope.refresh_installed()
    assert FACTS_OF() == held


def archive_answer(archived: bool) -> tuple[int, Any, dict[str, str]]:
    """GitHub's list of the installation's repositories, with the one repository in this archive state."""
    listed = {"full_name": "DFXswiss/tool", "id": 70, "private": True, "archived": archived, "default_branch": "main"}
    return 200, {"repositories": [listed]}, {}


def test_two_refreshes_of_the_shared_app_that_end_in_reverse_order_leave_the_newer_archive_state(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657, on the real path of the one App of DFX Agent (`DfxAppProvider.reach_answer` behind
    `github_access.Scope`): the provider kept the facts of whichever ask ended last, before the scope accepted its
    names, so an ask that began earlier and ended later left its older archive state behind names of a newer ask. Red
    before: the reconciliation took the repository out of the archive again."""
    path, name = ("GET", "/installation/repositories"), "dfxswiss/tool"
    github = AppGitHub(selected=frozenset({"tool"}))
    held, arrived, asks = threading.Event(), threading.Event(), [0]

    def answered(request: httpx.Request) -> httpx.Response:
        response = github.handler(request)  # what GitHub says at the moment it is asked
        if request.url.path == path[1]:
            asks[0] += 1
            if asks[0] == 2:  # the answer of this ask is on its way for long
                arrived.set()
                assert held.wait(10)
        return response

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    made = app_provider(github, key, transport=httpx.MockTransport(answered))
    tick = [1000.0]
    scope = github_access.Scope(ORG, reach=made.reach_answer, clock=lambda: tick[0])
    world.scope = scope
    monkeypatch.setattr(repos, "facts_of", FACTS_OF)  # the job's own, in place of the world's
    monkeypatch.setattr(github_access, "process_scope", lambda: scope)
    world.hook("dfxswiss")
    world.writer.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)", (ORG, [name], world.clock())
    )
    github.answers[path] = archive_answer(False)
    scope.refresh_installed()
    assert (scope.seen().installed, scope.facts()[name].archived) == (frozenset({name}), False)
    world.pass_()
    assert world.states() == {name: "covered"}
    # the first ask begins while the repository is not archived, and its answer stays on its way
    tick[0] += github_access.INSTALLED_SECONDS
    first = threading.Thread(target=scope.refresh_installed)
    first.start()
    assert arrived.wait(10)
    # GitHub archives the repository; the second ask begins later and ends first
    github.answers[path] = archive_answer(True)
    scope.refresh_installed()
    assert scope.facts()[name].archived
    held.set()
    first.join(10)
    assert not first.is_alive()
    assert asks[0] == 3
    # the first ask's answer came last and is dropped, names and facts alike
    assert (scope.seen().installed, scope.facts()[name].archived) == (frozenset({name}), True)
    assert not hasattr(made, "repository_facts")
    world.pass_(60)
    assert world.states() == {name: "archived"}
    assert world.unreadable() == [(name, "archived")]
    # a refresh that fails changes neither
    tick[0] += github_access.INSTALLED_SECONDS
    github.answers[path] = (502, {"message": "no"}, {})
    scope.refresh_installed()
    assert asks[0] == 4
    assert (scope.seen().installed, scope.facts()[name].archived) == (frozenset({name}), True)
    world.pass_(60)
    assert world.states() == {name: "archived"}


def corrections(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if "corrected" in record.getMessage()]


def test_an_archive_state_the_job_corrects_is_logged_as_a_defect_of_the_event_path(
    covered: World, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 1 of #4657 (CONTRIBUTING.md, the hard rule of events, point 6): GitHub says the archive state with a
    `repository` delivery, and this job's comparison is only the safety net. A state it has to correct is a lost
    event and is logged as a defect of the event path, by GitHub's ID; a first sighting and a state a delivery told are
    none."""
    name, said = "second-org/app", "pulls.covered_repos github_id=71 archived=%s corrected from the list"
    caplog.set_level(logging.WARNING, logger="agent_hub.pulls")
    covered.facts = {name: fact(github_id=71), "third-org/app": fact(github_id=72, archived=True)}
    covered.pass_()
    assert covered.states()["third-org/app"] == "archived"
    assert corrections(caplog) == []  # seen for the first time: no delivery could have said it
    covered.facts[name] = fact(github_id=71, archived=True)
    covered.pass_(60)
    assert covered.states()[name] == "archived"
    [line] = corrections(caplog)
    assert line.startswith(said % "True")
    assert "a defect of the event path" in line
    assert name not in line  # never a name in a log
    covered.pass_(60)
    assert len(corrections(caplog)) == 1  # corrected once
    # the delivery says the next change itself: nothing is corrected, also against an older list
    with covered.writer.transaction():
        payload = {"repository": {"id": 71, "full_name": name}}
        told = delivery.repository_told(covered.writer, "unarchived", payload, covered.clock(), covered.clock())
    assert told == [UUID(ORG)]
    covered.pass_(60)
    assert covered.states()[name] == "covered"
    assert len(corrections(caplog)) == 1
    # no delivery says that it is archived again: the list of a later ask does, and that is logged
    later = covered.clock() + timedelta(seconds=repos.TOLD_SECONDS + 60)
    covered.facts[name] = fact(github_id=71, archived=True, asked_at=later)
    covered.pass_(repos.TOLD_SECONDS + 120)
    assert covered.states()[name] == "archived"
    assert len(corrections(caplog)) == 2


def test_the_word_of_a_delivery_is_not_carried_to_another_repository_that_takes_the_name(covered: World) -> None:
    """Review 2 of #4657 at `54c571f6`: a `repository` delivery's word held against the list of the installations for
    `TOLD_SECONDS`, by the row's name. Where the list names another GitHub ID under the name within that time, a new
    repository took the name, and the old one's word made it archived and left it out of the page. The list's fact of
    the new repository holds at once. Red before: `archived`."""
    name = "second-org/app"
    covered.facts = {name: fact(github_id=71)}
    covered.pass_()
    with covered.writer.transaction():
        payload = {"repository": {"id": 71, "full_name": name}}
        assert delivery.repository_told(covered.writer, "archived", payload, covered.clock(), covered.clock())
    assert covered.states()[name] == "archived"
    covered.facts[name] = fact(github_id=73, asked_at=covered.clock() + timedelta(seconds=5))
    covered.pass_(10)
    assert covered.states()[name] == "covered"
    row = "SELECT github_id, archived, archive_told_at FROM hub.covered_repo WHERE full_name = %s"
    assert covered.one(row, name) == (73, False, None)  # the word of the repository before is forgotten with it
    # the same repository keeps the delivery's word against a list of that time
    with covered.writer.transaction():
        payload = {"repository": {"id": 73, "full_name": name}}
        assert delivery.repository_told(covered.writer, "archived", payload, covered.clock(), covered.clock())
    covered.facts[name] = fact(github_id=73, asked_at=covered.clock() + timedelta(seconds=5))
    covered.pass_(10)
    assert covered.states()[name] == "archived"


def test_a_state_a_delivery_wrote_while_the_job_s_pass_ran_is_no_lost_event(
    covered: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4657 (hint): the job logged a correction before its write, so a delivery that archived the
    repository after the pass had read its row was named a lost event, although the write then left the row to the
    delivery. The line is logged only for a row the pass wrote. Red before: one line."""
    name = "second-org/app"
    caplog.set_level(logging.WARNING, logger="agent_hub.pulls")
    covered.facts = {name: fact(github_id=71)}
    covered.pass_()
    assert covered.states()[name] == "covered"
    read = repos._rows
    reads: list[Any] = []

    def then_told(connection: Any, org_id: Any) -> Any:
        rows = read(connection, org_id)  # the pass has read the row; now the delivery arrives and commits its word
        reads.append(org_id)
        if len(reads) == 2:  # the read of the transaction that writes (`settle`), after the one for new names
            payload = {"repository": {"id": 71, "full_name": name}}
            assert delivery.repository_told(connection, "archived", payload, covered.clock(), covered.clock())
        return rows

    monkeypatch.setattr(repos, "_rows", then_told)
    covered.facts[name] = fact(github_id=71, archived=True)  # the list says the same as the delivery
    covered.pass_(60)
    monkeypatch.setattr(repos, "_rows", read)
    assert len(reads) == 2
    assert corrections(caplog) == []  # the delivery said it: nothing was lost
    told = "SELECT archived, archive_told_at IS NOT NULL FROM hub.covered_repo WHERE full_name = 'second-org/app'"
    assert covered.one(told) == (True, True)


def test_the_facts_come_from_the_reader_app_s_scope_without_the_provider(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4518: with the separate reader App the job got no fact, so an archived repository was read and counted
    as a covered one."""
    monkeypatch.setattr(repos, "facts_of", FACTS_OF)  # the job's own, in place of the world's
    monkeypatch.setattr(shared, "current", lambda: None)
    monkeypatch.setattr(github_access, "process_scope", lambda: None)
    assert repos.facts_of() == {}
    assert github_access.Scope(ORG, reach=lambda: None).facts() == {}  # a source that keeps none
    installed = Installed({"third-org/app": fact(github_id=72, archived=True)})
    scope = github_access.Scope(ORG, installed)
    monkeypatch.setattr(github_access, "process_scope", lambda: scope)
    assert repos.facts_of() == {}  # the scope holds the facts of the answer it took, and it took none yet
    scope.refresh_installed()
    assert repos.facts_of() == installed.facts
    assert covered.pass_() > 0
    assert covered.states()["third-org/app"] == "archived"
    assert covered.unreadable() == [("third-org/app", "archived")]
    assert "third-org/app" not in dict(covered.countable())
    assert "third-org/app" not in [repo.full_name for repo in store.readable(covered.writer, ORG)]


def test_the_jobs_run_beside_the_core_reader() -> None:
    named = {job.name: job for job in jobs.JOBS}
    assert named["pulls.covered_repos"].interval_seconds == repos.PASS_SECONDS
    assert named["pulls.covered_read"].interval_seconds == reader.PASS_SECONDS
    assert named[created.JOB].interval_seconds == created.PASS_SECONDS
    assert named[created.JOB].wakeable
    assert named[created.READ_JOB].wakeable
