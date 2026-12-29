"""The version of the evidence the hub's build judges itself (`hubfacts.EVIDENCE_CHECK`, ADR-3826 amendment of
2026-12-29): facts a hub before the current judgement of the aggregate of the platform's light checks and of the
database change notice kept as green may say green where the current build holds the head. So no decision takes facts
of another version, nor facts without one of a repository whose light checks the platform runs (`hubfacts.fresh`,
`kept_many`), and `due` builds them anew at once instead of after `REBUILD_S` (`hubfacts._UNNAMED`), following the
facts that named no state of the rows of the heavy runs (ADR-3478).

Red on the state before: kept facts without the mark stayed fresh for up to `MAX_AGE_S` after the deployment and were
due only as aged facts."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_hubfacts_lifecycle import Scene, scene
from tests.platform.hub.automerge.test_hubfacts_release_due import _ahead, _due
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import _kept

__all__ = ["scene"]

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
HEAD = "a" * 40
BACKEND = "DFXswiss/backend"
"""A repository whose light checks the platform runs (`light.PLATFORM`), as GitHub names it."""
OTHER = "DFXswiss/other"
GREEN = {checks.ROWS: "success", "checks": "success", "red_checks": False}
"""Green facts of a hub before the mark: it names the rows of the heavy runs, no version of the evidence."""
MARKED = {**GREEN, hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION}
OLDER = {**GREEN, hubfacts.EVIDENCE_CHECK: "an earlier version"}


def row(facts: dict[str, Any]) -> tuple[Any, ...]:
    """The columns `hubfacts.fresh` judges: facts built just now for the current head by a reader that reads."""
    return (HEAD, HEAD, facts, None, NOW, NOW, None, "polling", None, None)


@pytest.mark.parametrize(
    ("facts", "repo", "fresh"),
    [
        (GREEN, BACKEND, False),
        (GREEN, BACKEND.upper(), False),
        (GREEN, OTHER, True),
        (GREEN, None, True),
        (MARKED, BACKEND, True),
        (MARKED, OTHER, True),
        (OLDER, BACKEND, False),
        (OLDER, OTHER, False),
        (OLDER, None, False),
    ],
    ids=[
        "a hub before the mark, platform checks",
        "the name in any case",
        "a hub before the mark, another repository",
        "a caller that names no repository",
        "the current version",
        "the current version, another repository",
        "an older version",
        "an older version, another repository",
        "an older version, no repository named",
    ],
)
def test_only_facts_with_the_evidence_of_the_current_version_are_decided_on(
    facts: dict[str, Any], repo: str | None, fresh: bool
) -> None:
    """Another version is never fresh; no version is not fresh where every current build writes one, in a repository
    whose light checks the platform runs; elsewhere facts without one stay fresh as before."""
    assert hubfacts.evidenced(facts, repo) is fresh
    assert hubfacts.fresh(row(facts), NOW, repo=repo) is fresh
    assert hubfacts.decidable(row(facts), NOW, repo=repo) is fresh


class Links:
    """A connection whose one statement (`hubfacts._KEPT_MANY`) finds `rows`."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def execute(self, _statement: str, _params: object = None) -> Links:
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


def link_row(tag: str, repo: str, facts: dict[str, Any]) -> tuple[Any, ...]:
    """The row of `hubfacts._KEPT_MANY` of a link whose pull request of `repo` has `facts` built just now."""
    reads = (None, NOW, NOW, None, "polling", None, None)
    return (str(UUID(int=3)), 1, tag, UUID(int=1), 7, HEAD, HEAD, facts, True, *reads, [], repo, "develop", True)


def test_a_decision_takes_no_facts_a_hub_before_the_mark_kept_for_a_repository_the_platform_checks() -> None:
    """`kept_many` names the repository of each row to `decidable`: the green facts of the platform's repository that
    a hub before the mark kept are absent, so the decision waits for the build `due` makes at once."""
    rows = [
        link_row("old-backend", BACKEND, GREEN),
        link_row("new-backend", BACKEND, MARKED),
        link_row("old-other", OTHER, GREEN),
        link_row("older-other", OTHER, OLDER),
    ]
    keys = [(str(UUID(int=3)), 1, str(found[2])) for found in rows]
    kept = hubfacts.kept_many(cast(Any, Links(rows)), keys, NOW)
    assert sorted(tag for _wg, _epoch, tag in kept) == ["new-backend", "old-other"]


def test_the_version_of_the_evidence_changes_no_key_of_the_facts() -> None:
    """A new version says nothing of the pull request, so no attempt is ordered again for it alone (`UNKEYED`, which
    `facts_of` keys through)."""
    assert hubfacts.EVIDENCE_CHECK in hubfacts.UNKEYED
    assert hubfacts.facts_key(HEAD, GREEN) == hubfacts.facts_key(HEAD, MARKED) == hubfacts.facts_key(HEAD, OLDER)


@pytest.mark.parametrize(
    ("repo", "facts", "due"),
    [
        (BACKEND, {}, True),
        (BACKEND, {hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION}, False),
        (BACKEND, {hubfacts.EVIDENCE_CHECK: "an earlier version"}, True),
        (None, {}, False),
        (None, {hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION}, False),
        (None, {hubfacts.EVIDENCE_CHECK: "an earlier version"}, True),
    ],
    ids=[
        "a hub before the mark, platform checks",
        "the current version",
        "an older version",
        "a hub before the mark, another repository",
        "the current version, another repository",
        "an older version, another repository",
    ],
)
def test_facts_without_the_current_evidence_are_due_at_once(
    scene: Scene, repo: str | None, facts: dict[str, Any], due: bool
) -> None:
    """Facts built just now, after the reader's newest change: due at once only where no decision may take them, so
    after a deployment that changes the version the facts a hub before it kept are rebuilt in its first passes."""
    if repo is not None:  # the reader keeps a repository's name in lower case (`core_repo_full_name_check`)
        scene.desk.execute("UPDATE hub.core_repo SET full_name = %s WHERE id = %s", repo.lower(), str(scene.repo.id))
    _ahead(scene)
    _kept(scene, support.NUMBER, built=scene.desk.hub.clock(), changed=False, facts=json.dumps(facts))
    assert _due(scene) == ([support.NUMBER] if due else [])
