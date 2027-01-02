"""The names a repository has and had, in memory (`agent_hub.repo_names`): an old name means the renamed repository
until another one takes it, and a versioned list written before the rename still means the renamed one."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from agent_hub import repo_names
from agent_hub.automerge.rules import policy
from agent_hub.coordinator import light
from agent_hub.pulls import lists, renames, result_rows
from agent_hub.repo_names import Former
from tests.platform.hub.conftest import FIXED_NOW

OLD, NEW = "example-org/before", "example-org/after"
KEPT = Former(OLD, NEW, FIXED_NOW)
TAKEN = Former(OLD, NEW, FIXED_NOW, FIXED_NOW + timedelta(days=1))


@pytest.fixture(autouse=True)
def forgotten() -> Iterator[None]:
    yield
    repo_names.learn(())


def test_a_name_without_a_rename_is_itself_in_lower_case() -> None:
    repo_names.learn(())
    assert repo_names.present("Example-Org/Before") == OLD
    assert repo_names.entry({OLD: 1}, "Example-Org/Before") == 1
    assert repo_names.listed("Example-Org/Before", {OLD}) == OLD
    assert not repo_names.renamed(OLD)


def test_an_old_name_means_the_renamed_repository_in_a_question_and_in_a_list() -> None:
    repo_names.learn([KEPT])
    assert (repo_names.present("Example-Org/Before"), repo_names.present(NEW)) == (NEW, NEW)
    assert (repo_names.renamed(NEW), repo_names.renamed(OLD)) == (True, False)
    for known in ({OLD: "rule"}, {NEW: "rule"}):  # a list from before and one from after the rename
        assert repo_names.entry(known, NEW) == "rule"
        assert repo_names.named(set(known), NEW)
        assert repo_names.listed(next(iter(known)), known) == NEW


def test_a_taken_name_means_the_other_repository_and_no_rule_goes_with_it() -> None:
    repo_names.learn([TAKEN])
    assert repo_names.present(OLD) == OLD
    # a list that names the old name alone was written for the renamed repository: the other one gets nothing of it
    assert repo_names.entry({OLD: "rule"}, NEW) == "rule"
    assert repo_names.entry({OLD: "rule"}, OLD) is None
    assert not repo_names.named({OLD}, OLD)
    # a list that names both means each by its own name
    both = {OLD: "other", NEW: "renamed"}
    assert (repo_names.entry(both, OLD), repo_names.entry(both, NEW)) == ("other", "renamed")


def test_an_answer_of_github_from_before_the_rename_is_read_by_the_new_name() -> None:
    repo_names.learn([KEPT])
    before, after = FIXED_NOW.timestamp() - 1, FIXED_NOW.timestamp() + repo_names.SETTLED_SECONDS
    assert repo_names.moved({OLD}, before) == {OLD: NEW}
    assert repo_names.moved({OLD}, after) == {}  # GitHub's newer word decides
    assert repo_names.moved({OLD, NEW}, before) == {}
    assert repo_names.moved({OLD}, None) == {}
    repo_names.learn([TAKEN])
    assert repo_names.moved({OLD}, before) == {}


def test_a_list_means_the_repository_that_had_the_name_first() -> None:
    """Another repository took the name and was renamed too: the entry stays with the one it was written for."""
    days = [FIXED_NOW + timedelta(days=day) for day in range(5)]
    first = Former(OLD, NEW, days[0], days[1], days[0])
    second = Former(OLD, "example-org/second", days[2], None, days[2])
    for rows in ([second, first], [first, second]):
        repo_names.learn(rows)
        assert repo_names.listed(OLD, {OLD}) == NEW
        assert repo_names.entry({OLD: "rule"}, NEW) == "rule"
        assert repo_names.entry({OLD: "rule"}, "example-org/second") is None
        # a list that names the first one by its new name means the next one by the old name
        assert repo_names.listed(OLD, {OLD, NEW}) == "example-org/second"
    # the first one left the name once more: it stays the first one
    repo_names.learn([Former(OLD, NEW, days[4], None, days[0]), Former(OLD, "example-org/second", days[2], days[3])])
    assert repo_names.listed(OLD, {OLD}) == NEW
    # and so it does while it has the name again
    repo_names.learn([Former(OLD, OLD, days[0], days[1]), Former(OLD, "example-org/second", days[2], days[3])])
    assert repo_names.listed(OLD, {OLD}) == repo_names.present(OLD) == OLD
    assert not repo_names.renamed(OLD)


def test_the_entries_of_two_repositories_that_swapped_their_names_each_follow_their_own() -> None:
    """Three renames in the order GitHub delivers them, with both repositories in the list: at every step each entry
    means the repository it was written for, by GitHub's ID."""
    one, other, between = "example-org/one", "example-org/other", "example-org/between"
    known = {one: "rule of 1", other: "rule of 2"}
    days = [FIXED_NOW + timedelta(days=day) for day in range(3)]
    steps: list[tuple[list[Former], dict[int, str]]] = [
        ([Former(one, between, days[0], None, days[0], 1)], {1: between, 2: other}),
        (
            [Former(other, one, days[1], None, days[1], 2), Former(one, between, days[0], days[1], days[0], 1)],
            {1: between, 2: one},
        ),
        (
            [
                Former(between, other, days[2], None, days[2], 1),
                Former(other, one, days[1], days[2], days[1], 2),
                Former(one, other, days[0], days[1], days[0], 1),
            ],
            {1: other, 2: one},
        ),
    ]
    for rows, now in steps:
        repo_names.learn(rows)
        assert {name: repo_names.listed(name, known) for name in known} == {one: now[1], other: now[2]}
        assert {ident: repo_names.entry(known, name) for ident, name in now.items()} == {1: "rule of 1", 2: "rule of 2"}


class Stored:
    """A connection whose table of the former names has one row."""

    def execute(self, statement: str, _asked: Any = None) -> Any:
        assert statement == repo_names.READ
        return SimpleNamespace(fetchall=lambda: [(OLD, NEW, FIXED_NOW, None, FIXED_NOW, 1)])


def beside() -> str:
    """What another thread of the process, a writer with a transaction of its own, takes the old name for."""
    found: list[str] = []
    writer = threading.Thread(target=lambda: found.append(repo_names.present(OLD)))
    writer.start()
    writer.join()
    return found[0]


def test_the_names_of_a_transaction_are_the_process_s_own_after_its_commit() -> None:
    repo_names.learn(())
    with repo_names.until_commit():
        repo_names.load(Stored())
        assert (repo_names.present(OLD), beside()) == (NEW, OLD)
    assert (repo_names.present(OLD), beside()) == (NEW, NEW)


def rolled_back() -> None:
    with repo_names.until_commit():
        repo_names.load(Stored())
        assert (repo_names.present(OLD), beside()) == (NEW, OLD)
        raise RuntimeError


def test_a_rollback_leaves_the_process_none_of_the_names() -> None:
    repo_names.learn(())
    with pytest.raises(RuntimeError):
        rolled_back()
    assert (repo_names.present(OLD), beside()) == (OLD, OLD)


def test_every_rule_by_a_constant_name_follows_the_repository() -> None:
    agent, app = "dfxswiss/platform", "dfxswiss/wallet"
    repo_names.learn([Former("dfxswiss/agent", agent, FIXED_NOW), Former("dfxswiss/app", app, FIXED_NOW)])
    for name in (agent, "DFXswiss/agent"):
        assert light.manual_retry(name)
        assert lists.specs(name, ("develop",))[0].path == lists.PATHS["dfxswiss/agent"][lists.TESTS]
        assert policy._names(name, ("DFXswiss/agent",))
        assert result_rows.alone([{"filename": "docs/platform/test-results.csv"}], name)
    assert light.takes_base(app, "pr.yml")
    assert not light.takes_base(app, "other.yml")
    assert not light.manual_retry(app)


class Recorded:
    """A connection that answers the questions of `renames.compare` and keeps the names of the tables it moves to the
    new name, and of those whose remaining rows it holds, each with the time they are bound to."""

    def __init__(self, holder: tuple[datetime | None] | None) -> None:
        self.holder = holder
        self.moved: set[str] = set()
        self.held: dict[str, datetime | None] = {}

    def execute(self, statement: str, asked: Any = None) -> Any:
        if statement.startswith("UPDATE hub.") and " t SET repo = " in statement:
            table = statement.split()[1].removeprefix("hub.")
            if " t SET repo = %(held)s" in statement:
                assert asked["held"].endswith(".git")  # no repository of GitHub has such a name
                self.held[table] = asked["taken"]
            else:
                self.moved.add(table)
        answers: dict[str, list[Any]] = {
            renames.HELD: [(OLD, 1, None, None, None)],
            renames.RELISTED: [(OLD, 1, NEW)],
            renames.OWNER: [("example-org",)],
            renames.HOLDERS: [(uuid4(),)],
            renames.NAME_TAKEN: [] if self.holder is None else [self.holder],
        }
        found = answers.get(statement, [])
        return SimpleNamespace(fetchall=lambda: found, fetchone=lambda: found[0] if found else None, rowcount=0)


ORDERS = {table.name for table in renames.TABLES if table.orders} | {"orchestrator_lead"}
ONE_COUNTS = {table.name for table in renames.TABLES if table.held} | {"orchestrator_lead"}
RENAMED = {
    "action": "renamed",
    "repository": {"id": 1, "full_name": NEW},
    "changes": {"repository": {"name": {"from": "before"}}},
}


@pytest.mark.parametrize("holder", [None, (None,), (FIXED_NOW - timedelta(hours=1),)])
def test_no_grant_and_no_order_moves_while_the_time_of_the_taken_name_is_unknown(
    holder: tuple[datetime | None] | None,
) -> None:
    connection = Recorded(holder)
    facts = {
        NEW: SimpleNamespace(github_id=1, asked_at=FIXED_NOW),
        OLD: SimpleNamespace(github_id=2, asked_at=FIXED_NOW),
    }
    assert renames.compare(connection, uuid4(), facts, FIXED_NOW)
    assert {"merge_grant", "auto_merge_order", "merge_request"} <= ORDERS
    known = holder is not None and holder[0] is not None
    assert connection.moved & ORDERS == (ORDERS if known else set())
    assert {"core_merge_rule", "pr_link_pull"} <= connection.moved
    # what stays behind is held: with an unknown time every grant and every order, whatever its own time
    assert set(connection.held) == (ONE_COUNTS if known else ONE_COUNTS | ORDERS)
    if not known:
        assert {connection.held[table] for table in ORDERS} == {None}


class Swapped(Recorded):
    """Two listed repositories whose names GitHub swapped without a delivery reaching the hub."""

    def __init__(self) -> None:
        super().__init__(None)
        self.names = {1: OLD, 2: NEW}

    def execute(self, statement: str, asked: Any = None) -> Any:
        found: list[Any] | None = None
        if statement == renames.HELD:
            found = [(name, ident, None, None, None) for ident, name in self.names.items()]
        elif statement == renames.ROWS:
            both = (asked["old"], asked["new"])
            found = [(ident, name, ident, FIXED_NOW, None) for ident, name in self.names.items() if name in both]
        elif statement == renames.NAME:
            self.names.update(dict.fromkeys(asked["rows"], asked["new"]))
            assert len(set(self.names.values())) == 2
        if found is None:
            return super().execute(statement, asked)
        return SimpleNamespace(fetchall=lambda: found)


def test_the_comparison_swaps_two_names_by_a_name_of_its_own() -> None:
    connection = Swapped()
    facts = {
        NEW: SimpleNamespace(github_id=1, asked_at=FIXED_NOW),
        OLD: SimpleNamespace(github_id=2, asked_at=FIXED_NOW),
    }
    assert renames.compare(connection, uuid4(), facts, FIXED_NOW)
    assert connection.names == {1: NEW, 2: OLD}


def test_a_name_of_the_hub_s_own_fits_every_table() -> None:
    long = "example-org/" + "a" * 100
    for name in (OLD, long):
        for why in ("held", "moving"):
            found = renames.aside(name, 2**63 - 1, FIXED_NOW, why)
            assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}", found), found
            assert found.endswith(".git")


@pytest.mark.parametrize("holder", [None, (None,), (FIXED_NOW - timedelta(hours=1),)])
def test_the_list_and_a_late_delivery_hold_to_the_same(holder: tuple[datetime | None] | None) -> None:
    """Without another repository under the old name everything moves; with one only by a known time."""
    by_list, by_delivery = Recorded(holder), Recorded(holder)
    assert renames.from_list(by_list, uuid4(), [NEW], FIXED_NOW)
    assert renames.from_delivery(by_delivery, uuid4(), RENAMED, at=FIXED_NOW, now=FIXED_NOW)
    for connection in (by_list, by_delivery):
        assert connection.moved & ORDERS == (set() if holder == (None,) else ORDERS)
        assert {"core_merge_rule", "pr_link_pull"} <= connection.moved


class Failing(Recorded):
    """One whose first move of a table fails: the savepoint takes back the former name written before it."""

    def __init__(self) -> None:
        super().__init__(None)
        self.kept = False

    def transaction(self) -> AbstractContextManager[None]:
        return nullcontext()

    def execute(self, statement: str, asked: Any = None) -> Any:
        self.kept = self.kept or statement == renames.KEEP
        if statement == repo_names.READ:
            return SimpleNamespace(fetchall=lambda: [(OLD, NEW, FIXED_NOW, None, FIXED_NOW)] if self.kept else [])
        if " t SET repo = " in statement:
            assert repo_names.present(OLD) == NEW  # the rules hold under both names before the first row moves
            self.kept = False
            raise RuntimeError
        return super().execute(statement, asked)


def test_a_delivery_that_fails_leaves_the_names_as_they_are_stored() -> None:
    assert renames.from_delivery_safely(Failing(), uuid4(), RENAMED, at=FIXED_NOW, now=FIXED_NOW) == []
    assert (repo_names.present(OLD), repo_names.renamed(NEW)) == (OLD, False)
