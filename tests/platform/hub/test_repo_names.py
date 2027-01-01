"""The names a repository has and had, in memory (`agent_hub.repo_names`): an old name means the renamed repository
until another one takes it, and a versioned list written before the rename still means the renamed one."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from agent_hub import repo_names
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
