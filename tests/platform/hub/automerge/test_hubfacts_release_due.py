"""The facts of the release pull request `staging` -> `main` no task names (`hubfacts._RELEASE`, ADR-1821, amendment of
2026-12-28): the release automation opens it, so no task link, no merge request and no review record makes its facts
due, and the approval of a person waits for them (`release.exception.read`: `checks_unread`). The hub builds and renews
them by itself, before the changes of other pull requests.

Red on the old state: no build was due for DFXswiss/agent#3565, so its release approval stayed locked for good."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy.inputs import KEY, config_subset
from agent_hub.release import exception
from agent_hub.release import text as release_text
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_decision import setting
from tests.platform.hub.automerge.test_hubfacts_lifecycle import BUILT, HEAD, Scene, scene
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import FINISHED, _kept, _many, _row
from tests.platform.hub.mergepolicy import corpus

__all__ = ["scene"]


@pytest.fixture
def release(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """The scene's pull request as the release `staging` -> `main` of `dfxswiss/agent`, which nothing else makes due:
    its link is set off, and the review records are not asked (the switch `records_decide` off)."""
    monkeypatch.setattr(review_columns, "_BOUND", [False])
    status, body = setting(scene.checkpoints, "off")
    assert status == 200, body
    assert _due(scene) == []
    _named(scene)
    return scene


def _named(scene: Scene, *, repo: str = release_text.REPO, base: str = "main", head: str = "staging") -> None:
    scene.desk.execute("UPDATE hub.core_repo SET full_name = %s WHERE id = %s", repo, str(scene.repo.id))
    _row(scene, support.NUMBER, base=base, head=head)


def _due(scene: Scene, **asked: Any) -> list[int]:
    with scene.desk.hub.pool.connection() as connection:
        return [pull.number for pull in hubfacts.due(connection, scene.desk.hub.clock(), **asked)]


def _ahead(scene: Scene) -> None:
    """The hub's time after the times of the seeded rows."""
    [(seeded,)] = scene.desk.rows("SELECT max(GREATEST(read_at, changed_at)) FROM hub.core_pull")
    scene.desk.hub.clock.advance(max(0.0, (seeded - scene.desk.hub.clock()).total_seconds()) + 60)


@pytest.mark.parametrize("records", [False, True], ids=["records-off", "records-on"])
def test_the_release_pull_request_is_due_without_a_task(
    release: Scene, monkeypatch: pytest.MonkeyPatch, *, records: bool
) -> None:
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    assert _due(release) == [support.NUMBER]


@pytest.mark.parametrize(
    "other",
    [{"head": "hotfix"}, {"base": "develop"}, {"base": "staging", "head": "develop"}, {"repo": "dfxswiss/app"}],
    ids=["another-head", "another-base", "develop-to-staging", "another-repository"],
)
def test_no_other_pull_request_becomes_due(release: Scene, other: dict[str, str]) -> None:
    _named(release, **other)
    assert _due(release) == []


def test_a_closed_release_is_not_due(release: Scene) -> None:
    _row(release, support.NUMBER, state="merged")
    assert _due(release) == []


def test_a_fork_with_the_branch_name_is_built_once(release: Scene) -> None:
    """Anyone can open a pull request from a branch `staging` of a fork into `main`. The hub learns that it is a fork's
    with the first build; then it is not due any more, neither aged nor changed, and takes no build from the others."""
    _ahead(release)
    release.run(hubfacts.Built(HEAD, "main", {**BUILT, "fork": True}, hubfacts.Checked(True)))
    assert release.built == [(release_text.REPO, support.NUMBER)]
    release.desk.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    assert _due(release) == []
    release.desk.execute("UPDATE hub.core_pull SET head_sha = %s, changed_at = %s", "e" * 40, release.desk.hub.clock())
    assert _due(release) == []
    assert _due(release, told=(), awaited=True) == []


def test_it_comes_before_every_other_change_and_while_the_budget_is_scarce(release: Scene) -> None:
    """Rank 0 beside a live merge request's: before a finished pull request that changed, also when its own facts merely
    aged; it is one of the few the job `pulls.ready` builds while the budget is scarce (`awaited`)."""
    _many(release, 2)
    _ahead(release)
    now = release.desk.hub.clock()
    release.desk.execute("UPDATE hub.pr_link_auto_merge SET setting = 'on'")
    others = [support.NUMBER + 1, support.NUMBER + 2]
    for number in others:
        _row(release, number, base="develop", head="feature", **FINISHED)
        _kept(release, number, built=now - timedelta(minutes=1), changed=True)
    aged = now - timedelta(seconds=hubfacts.REBUILD_S + 1)
    _kept(release, support.NUMBER, built=aged, changed=False)
    assert _due(release) == [support.NUMBER, *others]
    assert _due(release, told=()) == [support.NUMBER, *others]
    assert _due(release, told=(), awaited=True)[0] == support.NUMBER
    with release.desk.hub.pool.connection() as connection:
        first = hubfacts.due(connection, now, limit=1)
    assert [pull.first for pull in first] == [True]


@pytest.mark.parametrize("turn", [{}, {"renew": True}, {"told": ()}], ids=["a-pass", "a-renewal", "the-job"])
def test_every_filter_holds_for_the_whole_query(release: Scene, turn: dict[str, Any]) -> None:
    """The name of the release's repository is looked up with an order of its own (`repo_names.stands`); what `due` is
    asked to leave out counts for the order of the pull requests (`hubfacts._ORDERED`)."""
    _ahead(release)
    repo, now = UUID(str(release.repo.id)), release.desk.hub.clock()
    _kept(release, support.NUMBER, built=now - timedelta(seconds=hubfacts.REBUILD_S + 1), changed=False)
    assert _due(release, **turn) == [support.NUMBER]
    assert _due(release, repos=(repo,), skip=((repo, support.NUMBER + 1),), **turn) == [support.NUMBER]
    assert _due(release, repos=(uuid7(),), **turn) == []
    assert _due(release, skip=((repo, support.NUMBER),), **turn) == []
    assert _due(release, overdue=True, **turn) == []
    overdue = now - timedelta(seconds=hubfacts.OVERDUE_S + 1)
    release.desk.execute("UPDATE hub.core_pull_facts SET built_at = %s", overdue)
    assert _due(release, overdue=True, **turn) == [support.NUMBER]


def test_an_asked_build_after_a_failed_one_is_due_at_once(release: Scene) -> None:
    """A build that failed waits for its retry (`FAILED_RETRY_S`); one that is asked for once more does not."""
    _ahead(release)
    now = release.desk.hub.clock()
    _kept(release, support.NUMBER, built=now, changed=False, failure="unreachable")
    key = (UUID(str(release.repo.id)), support.NUMBER)
    assert _due(release, told=()) == []
    assert _due(release, told=(), asked=(key,), awaited=True) == [support.NUMBER]


def test_the_hub_builds_and_renews_the_facts_until_the_approval_reads_the_checks(release: Scene) -> None:
    """The whole way to the release page's lock: before the pass the hub knows nothing of the head's checks
    (`checks_unread`), after one pass of the reader it does, and it reads them again once they aged."""
    desk = release.desk

    def lock() -> str | None:
        with desk.hub.pool.connection() as connection:
            found = exception.read(connection, UUID(str(desk.org)), support.NUMBER, desk.hub.clock())
        return exception.refusal(found)

    _ahead(release)
    assert lock() == "checks_unread"
    inputs = {"config": config_subset(corpus.REPOS[0].config()), "release_gate": "success"}
    facts = hubfacts.Built(HEAD, "main", {**BUILT, KEY: inputs}, hubfacts.Checked(True))
    release.run(facts)
    assert release.built == [(release_text.REPO, support.NUMBER)]
    assert release.row() == (HEAD, True, None, None, True)
    assert lock() != "checks_unread"
    release.run()
    assert len(release.built) == 1  # fresh: nothing due
    desk.hub.clock.advance(hubfacts.REBUILD_S + 1)
    release.run(facts)
    assert len(release.built) == 2
    assert lock() != "checks_unread"
