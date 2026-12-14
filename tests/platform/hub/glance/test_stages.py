"""U-HUB-glance-stages: whether a merged change is on `staging` and `main` (`agent_hub.glance.stages`), decided from the
answers of real git repositories (`gitrepo.GitSource`, GitHub's comparison computed by git)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_hub.glance import stages
from agent_hub.glance.stages import Compared, Outcome, Release
from tests.platform.hub.glance.gitrepo import GitRepo, GitSource

FLOW = ("develop", "staging", "main")
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
NOW = T0 + timedelta(days=1)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def repo(tmp_path: Path) -> GitRepo:
    return GitRepo(tmp_path / "repo")


def decide(
    source: GitSource,
    merge_sha: str | None,
    releases: list[Release],
    *,
    base: str = "develop",
    previous: dict[str, datetime] | None = None,
) -> list[Outcome]:
    return asyncio.run(
        stages.decide(
            source,
            flow=FLOW,
            base=base,
            merge_sha=merge_sha,
            merged_at=at(0),
            releases=releases,
            previous=previous or {},
            now=NOW,
        )
    )


def merged(repo: GitRepo) -> str:
    """A feature merged into develop with a merge commit; the merge commit."""
    return repo.merge("develop", repo.feature("feature"))


def by_branch(outcomes: list[Outcome]) -> dict[str, tuple[str, str | None, str | None, int | None]]:
    return {o.branch: (o.state, o.via, o.reason, o.release_number) for o in outcomes}


def test_merged_on_develop_only_is_outstanding_on_staging_and_main(repo: GitRepo) -> None:
    merge = merged(repo)
    found = decide(GitSource(repo), merge, [])
    assert by_branch(found) == {
        "staging": ("outstanding", None, None, None),
        "main": ("outstanding", None, None, None),
    }
    assert found[0].branch_sha == repo.head("staging")


def test_a_release_with_a_merge_commit_reaches_staging_at_its_merge_time(repo: GitRepo) -> None:
    merge = merged(repo)
    head = repo.head("develop")
    staging = repo.merge("staging", "develop")
    release = Release(11, "staging", "develop", head, at(10))
    found = decide(GitSource(repo, {11: staging}), merge, [release])
    assert by_branch(found) == {
        "staging": ("reached", "ancestor", None, 11),
        "main": ("outstanding", None, None, None),
    }
    assert found[0].reached_at == at(10)
    assert found[0].carrier_sha == merge


def test_without_a_carrier_on_staging_main_is_unknown_not_outstanding(repo: GitRepo) -> None:
    """Review 2 of #1175: staging is reached through the merge commit of a release develop -> staging the hub does not
    know (no carrier on staging's line), and staging -> main is squash-merged. The change is on main, but its merge
    commit is not contained there and no commit to ask for is known: main is `carrier_unknown`, never `outstanding`."""
    merge = merged(repo)
    repo.merge("staging", "develop")
    repo.squash("main", "staging")
    assert not repo.ancestor(merge, repo.head("main"))
    assert (repo.root / "feature.txt").exists()
    found = decide(GitSource(repo), merge, [])
    assert by_branch(found) == {
        "staging": ("reached", "ancestor", None, None),
        "main": ("unknown", None, "carrier_unknown", None),
    }
    assert found[1].branch_sha == repo.head("main")


def test_without_the_merge_commit_of_the_carrying_release_main_is_unknown(repo: GitRepo) -> None:
    merge = merged(repo)
    head = repo.head("develop")
    repo.merge("staging", "develop")
    found = decide(GitSource(repo, {11: None}), merge, [Release(11, "staging", "develop", head, at(10))])
    assert by_branch(found)["main"] == ("unknown", None, "carrier_unknown", None)


def test_after_an_outstanding_stage_a_later_one_stays_knowable(repo: GitRepo) -> None:
    merge = merged(repo)
    repo.commit("main", "hotfix.txt")
    found = decide(GitSource(repo), merge, [])
    assert [o.state for o in found] == ["outstanding", "outstanding"]


def test_both_releases_reach_production(repo: GitRepo) -> None:
    merge = merged(repo)
    develop = repo.head("develop")
    staging = repo.merge("staging", "develop")
    repo.merge("main", "staging")
    main = repo.head("main")
    releases = [Release(11, "staging", "develop", develop, at(10)), Release(12, "main", "staging", staging, at(20))]
    found = decide(GitSource(repo, {11: staging, 12: main}), merge, releases)
    assert by_branch(found) == {"staging": ("reached", "ancestor", None, 11), "main": ("reached", "ancestor", None, 12)}
    assert [o.reached_at for o in found] == [at(10), at(20)]
    # main is asked with the merge commit of release 11, the commit on staging's line that carries the change
    assert found[1].carrier_sha == staging


def test_without_the_merge_commit_of_the_release_main_is_only_asked_for_the_change(repo: GitRepo) -> None:
    merge = merged(repo)
    develop = repo.head("develop")
    staging = repo.merge("staging", "develop")
    repo.merge("main", "staging")
    releases = [Release(11, "staging", "develop", develop, at(10)), Release(12, "main", "staging", staging, at(20))]
    found = decide(GitSource(repo, {11: None}), merge, releases)
    # the change is contained in main; with no commit on staging's line no release into main is asked
    assert by_branch(found) == {
        "staging": ("reached", "ancestor", None, 11),
        "main": ("reached", "ancestor", None, None),
    }
    assert found[1].carrier_sha == merge


def test_an_older_release_into_main_does_not_carry_a_change_that_reached_staging_later(repo: GitRepo) -> None:
    """Review 1 of #1175: after staging is reached through a merge commit, the merge commit of the change lies on
    develop's line, and on staging its `behindBy` counts earlier release merges; a release staging -> main merged
    before the change reached staging must not be taken as carrying it."""
    for index in range(5):
        repo.commit("develop", f"earlier-{index}.txt")
        repo.merge("staging", "develop")
    merge = merged(repo)
    staging_then = repo.head("staging")
    main_merge = repo.merge("main", "staging")
    develop = repo.head("develop")
    staging_merge = repo.merge("staging", "develop")
    releases = [
        Release(12, "main", "staging", staging_then, at(5)),
        Release(11, "staging", "develop", develop, at(10)),
    ]
    found = decide(GitSource(repo, {11: staging_merge, 12: main_merge}), merge, releases)
    assert not repo.ancestor(merge, repo.head("main"))
    assert by_branch(found) == {
        "staging": ("reached", "ancestor", None, 11),
        "main": ("outstanding", None, None, None),
    }


def test_a_squash_merged_release_carries_the_change_by_its_head(repo: GitRepo) -> None:
    merge = merged(repo)
    develop = repo.head("develop")
    squashed = repo.squash("staging", "develop")
    staging = repo.head("staging")
    repo.merge("main", "staging")
    releases = [Release(11, "staging", "develop", develop, at(10)), Release(12, "main", "staging", staging, at(20))]
    source = GitSource(repo, {11: squashed})
    direct = source.compare("staging", merge)
    # the change's own commit never reaches staging: only the squash commit's content does
    assert isinstance(direct, Compared)
    assert direct.status == "DIVERGED"
    found = decide(source, merge, releases)
    assert by_branch(found) == {
        "staging": ("reached", "release_pull", None, 11),
        "main": ("reached", "ancestor", None, 12),
    }
    assert found[0].carrier_sha == squashed
    assert found[1].carrier_sha == squashed


def test_a_squash_release_whose_head_is_older_than_the_change_does_not_carry_it(repo: GitRepo) -> None:
    older = repo.head("develop")
    merge = merged(repo)
    # the release pull request's head was the head of develop before the change, merged later
    squashed = repo.squash("staging", older) if older != repo.head("staging") else repo.commit("staging", "other")
    found = decide(GitSource(repo, {11: squashed}), merge, [Release(11, "staging", "develop", older, at(10))])
    assert by_branch(found)["staging"] == ("outstanding", None, None, None)


def test_a_release_merged_before_the_change_is_never_asked(repo: GitRepo) -> None:
    merge = merged(repo)
    source = GitSource(repo)
    decide(source, merge, [Release(9, "staging", "develop", merge, at(-5))])
    assert all(9 not in pulls for _, pulls in source.asked)


def test_a_squash_release_without_a_merge_commit_is_unknown(repo: GitRepo) -> None:
    merge = merged(repo)
    develop = repo.head("develop")
    repo.squash("staging", "develop")
    found = decide(GitSource(repo, {11: None}), merge, [Release(11, "staging", "develop", develop, at(10))])
    assert by_branch(found)["staging"] == ("unknown", None, "merge_commit_unknown", 11)


def test_a_squash_release_whose_commit_left_staging_is_history_rewritten(repo: GitRepo) -> None:
    merge = merged(repo)
    develop = repo.head("develop")
    before = repo.head("staging")
    squashed = repo.squash("staging", "develop")
    repo.reset("staging", before)
    repo.commit("staging", "elsewhere")
    found = decide(GitSource(repo, {11: squashed}), merge, [Release(11, "staging", "develop", develop, at(10))])
    assert by_branch(found)["staging"] == ("unknown", None, "history_rewritten", 11)


def test_a_change_no_longer_on_develop_is_history_rewritten(repo: GitRepo) -> None:
    before = repo.head("develop")
    merge = merged(repo)
    repo.reset("develop", before)
    repo.commit("develop", "after")
    found = decide(GitSource(repo), merge, [])
    assert by_branch(found)["staging"] == ("unknown", None, "history_rewritten", None)
    # a later stage is only asked whether the commit is contained; it is not, and no carrier is known
    assert by_branch(found)["main"] == ("unknown", None, "carrier_unknown", None)


def test_main_reached_directly_while_staging_is_outstanding(repo: GitRepo) -> None:
    merge = merged(repo)
    repo.merge("main", "develop")
    found = decide(GitSource(repo), merge, [])
    assert by_branch(found) == {
        "staging": ("outstanding", None, None, None),
        "main": ("reached", "ancestor", None, None),
    }
    assert found[1].reached_at == NOW


def test_a_stage_reached_again_keeps_the_time_it_was_found(repo: GitRepo) -> None:
    merge = merged(repo)
    repo.merge("staging", "develop")
    found = decide(GitSource(repo), merge, [], previous={"staging": at(3)})
    assert found[0].reached_at == at(3)


def test_without_a_merge_commit_every_stage_is_unknown(repo: GitRepo) -> None:
    source = GitSource(repo)
    found = decide(source, None, [])
    assert by_branch(found) == {
        "staging": ("unknown", None, "merge_commit_unknown", None),
        "main": ("unknown", None, "merge_commit_unknown", None),
    }
    assert source.asked == []


def test_a_commit_github_does_not_know_is_compare_failed(repo: GitRepo) -> None:
    found = decide(GitSource(repo), "f" * 40, [])
    assert by_branch(found)["staging"] == ("unknown", None, "compare_failed", None)


def test_a_missing_branch_is_compare_failed(repo: GitRepo) -> None:
    merge = merged(repo)
    repo.git("branch", "-D", "main")
    found = decide(GitSource(repo), merge, [])
    assert by_branch(found)["main"] == ("unknown", None, "compare_failed", None)


def test_a_repository_with_develop_and_main_has_one_stage(repo: GitRepo) -> None:
    merge = merged(repo)
    repo.merge("main", "develop")
    found = asyncio.run(
        stages.decide(
            GitSource(repo),
            flow=("develop", "main"),
            base="develop",
            merge_sha=merge,
            merged_at=at(0),
            releases=[],
            previous={},
            now=NOW,
        )
    )
    assert by_branch(found) == {"main": ("reached", "ancestor", None, None)}


def test_later_branches() -> None:
    assert stages.later_branches(FLOW, "develop") == ("staging", "main")
    assert stages.later_branches(FLOW, "main") == ()
    assert stages.later_branches(FLOW, "feature") == ()


class _Silent:
    """A source that answers every comparison of the branch before with None (GitHub answered none)."""

    def __init__(self, inner: GitSource) -> None:
        self.inner = inner

    async def ask(self, compares: Sequence[tuple[str, str]], pulls: Sequence[int]) -> stages.Answer:
        found = await self.inner.ask(compares, pulls)
        first = compares[0][0]
        return stages.Answer(
            {key: (value if key[0] == first else None) for key, value in found.compares.items()},
            found.merges,
            found.heads,
        )


def test_no_answer_for_the_branch_before_is_compare_failed(repo: GitRepo) -> None:
    merge = merged(repo)
    found = asyncio.run(
        stages.decide(
            _Silent(GitSource(repo)),
            flow=FLOW,
            base="develop",
            merge_sha=merge,
            merged_at=at(0),
            releases=[],
            previous={},
            now=NOW,
        )
    )
    assert by_branch(found)["staging"] == ("unknown", None, "compare_failed", None)


class _NoSecond:
    """A source that answers the first question and no comparison after it."""

    def __init__(self, inner: GitSource) -> None:
        self.inner, self.calls = inner, 0

    async def ask(self, compares: Sequence[tuple[str, str]], pulls: Sequence[int]) -> stages.Answer:
        self.calls += 1
        found = await self.inner.ask(compares, pulls)
        if self.calls == 1:
            return found
        return stages.Answer(dict.fromkeys(found.compares), found.merges, found.heads)


def test_no_answer_for_the_squash_commit_is_compare_failed(repo: GitRepo) -> None:
    merge = merged(repo)
    develop = repo.head("develop")
    squashed = repo.squash("staging", "develop")
    source = _NoSecond(GitSource(repo, {11: squashed}))
    found = asyncio.run(
        stages.decide(
            source,
            flow=("develop", "staging"),
            base="develop",
            merge_sha=merge,
            merged_at=at(0),
            releases=[Release(11, "staging", "develop", develop, at(10))],
            previous={},
            now=NOW,
        )
    )
    assert by_branch(found) == {"staging": ("unknown", None, "compare_failed", 11)}
