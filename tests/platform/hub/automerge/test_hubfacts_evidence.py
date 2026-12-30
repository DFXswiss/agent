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

from agent_hub.automerge import holds, hubfacts, mergerules, review_columns
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import store as coordinator_store
from agent_hub.mergepolicy import constraints
from agent_hub.merging import conditions as merging_conditions
from agent_hub.merging import executor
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
PREVIOUS = {**GREEN, hubfacts.EVIDENCE_CHECK: "unidentified-creator-moved-files"}
"""Facts of the version before the forms of a login and of a file entry (Review 2 of #4212)."""
AT_BASE_SHA = {**GREEN, hubfacts.EVIDENCE_CHECK: "login-form-full-pages"}
"""Facts of the version that judged the aggregate by the definition at GitHub's `base.sha` (#4579): green under an old
definition, so nothing decides on them."""
NOTICED = {**GREEN, mergerules.NOTICE_OWED: True}
"""Facts without the mark as a deciding statement reads them for a repository a rule of the notice selects now."""
UNNOTICED = {**GREEN, mergerules.NOTICE_OWED: False}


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
        (PREVIOUS, BACKEND, False),
        (PREVIOUS, OTHER, False),
        (AT_BASE_SHA, BACKEND, False),
        (NOTICED, OTHER, False),
        (NOTICED, None, False),
        ({**NOTICED, **MARKED}, OTHER, True),
        (UNNOTICED, OTHER, True),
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
        "the version before the forms, platform checks",
        "the version before the forms, another repository",
        "the version that judged the definition at GitHub's recorded base",
        "a repository the notice selects",
        "a repository the notice selects, no name",
        "a repository the notice selects, current version",
        "a repository the notice does not select",
    ],
)
def test_only_facts_with_the_evidence_of_the_current_version_are_decided_on(
    facts: dict[str, Any], repo: str | None, fresh: bool
) -> None:
    """Another version is never fresh, the one before the forms of a login and of a file entry included; no version is
    not fresh where every current build writes one, in a repository whose light checks the platform runs or that a
    rule of the notice selects (`mergerules.NOTICE_OWED`, Review 2 of #4212: before, facts an older hub kept there
    were decided on); elsewhere facts without one stay fresh as before."""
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
    assert mergerules.NOTICE_OWED in hubfacts.UNKEYED  # the rule's, added as the statement reads (Review 2 of #4212)
    keys = {hubfacts.facts_key(HEAD, facts) for facts in (GREEN, MARKED, OLDER, PREVIOUS, NOTICED, UNNOTICED)}
    assert len(keys) == 1


@pytest.mark.parametrize(
    ("repo", "facts", "due"),
    [
        (BACKEND, {}, True),
        (BACKEND, {hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION}, False),
        (BACKEND, {hubfacts.EVIDENCE_CHECK: "an earlier version"}, True),
        (BACKEND, {hubfacts.EVIDENCE_CHECK: "login-form-full-pages"}, True),
        (None, {}, False),
        (None, {hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION}, False),
        (None, {hubfacts.EVIDENCE_CHECK: "an earlier version"}, True),
    ],
    ids=[
        "a hub before the mark, platform checks",
        "the current version",
        "an older version",
        "the version that judged the definition at GitHub's recorded base",
        "a hub before the mark, another repository",
        "the current version, another repository",
        "an older version, another repository",
    ],
)
def test_facts_without_the_current_evidence_are_due_at_once(
    scene: Scene, repo: str | None, facts: dict[str, Any], due: bool
) -> None:
    """Facts built just now, after the reader's newest change: due at once only where no decision may take them, so
    after a deployment that changes the version the facts a hub before it kept are rebuilt in its first passes. So the
    heads the hub held under an old definition of the checks (#4579) are judged anew without a push of their own."""
    if repo is not None:  # the reader keeps a repository's name in lower case (`core_repo_full_name_check`)
        scene.desk.execute("UPDATE hub.core_repo SET full_name = %s WHERE id = %s", repo.lower(), str(scene.repo.id))
    _ahead(scene)
    _kept(scene, support.NUMBER, built=scene.desk.hub.clock(), changed=False, facts=json.dumps(facts))
    assert _due(scene) == ([support.NUMBER] if due else [])


RULE = (
    "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, database_notice, set_by, set_at)"
    " SELECT org_id, lower(full_name), 'develop', 'both', 'all', %s, NULL, now() FROM hub.core_repo WHERE id = %s"
)
"""A rule of the scene's repository, whose light checks the platform does not run, with the notice or without."""
CURRENT = {hubfacts.EVIDENCE_CHECK: hubfacts.EVIDENCE_VERSION}


@pytest.mark.parametrize(
    ("notice", "facts", "due"),
    [(True, {}, True), (True, CURRENT, False), (False, {}, False), (None, {}, False)],
    ids=["the notice, no mark", "the notice, the current version", "a rule without the notice", "no rule"],
)
def test_facts_without_the_mark_of_a_repository_the_notice_selects_are_due_at_once(
    scene: Scene, notice: bool | None, facts: dict[str, Any], due: bool
) -> None:
    """Review 2 of #4212: a repository only a rule of the notice selects owes the mark as well (`hubfacts._OWED`,
    `mergerules.NOTICED`), so the facts an older hub, or a build before the rule, kept there are rebuilt at once instead
    of standing until they age; a rule without the notice, or none, leaves them as they are. Before, only the
    platform's repositories owed it."""
    if notice is not None:
        scene.desk.execute(RULE, notice, str(scene.repo.id))
    _ahead(scene)
    _kept(scene, support.NUMBER, built=scene.desk.hub.clock(), changed=False, facts=json.dumps(facts))
    assert _due(scene) == ([support.NUMBER] if due else [])


@pytest.mark.parametrize("records", [False, True], ids=["records-off", "records-on"])
@pytest.mark.parametrize(
    ("notice", "facts", "found"),
    [(True, {}, False), (True, CURRENT, True), (False, {}, True), (None, {}, True)],
    ids=["the notice, no mark", "the notice, the current version", "a rule without the notice", "no rule"],
)
def test_the_reader_of_the_links_takes_the_rule_of_the_notice_as_it_is_now(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, notice: bool | None, facts: dict[str, Any], *, found: bool,
    records: bool,
) -> None:  # fmt: skip
    """The real reader of the kept facts of pull requests with a link (`hubfacts.kept_many` on PostgreSQL, both of its
    statements): the deciding statement adds whether a rule of the notice selects the repository now
    (`holds.FACTS`, `mergerules.NOTICE_OWED`), so facts without the mark of such a repository decide nothing, and facts
    of every other repository are decided on as before (Review 2 of #4212)."""
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    if notice is not None:
        scene.desk.execute(RULE, notice, str(scene.repo.id))
    _ahead(scene)
    # with the mark a build of the switch `records_decide` adds (`review_columns.mark`), as the scene's builds do
    kept_facts = {**facts, **review_columns.mark()}
    _kept(scene, support.NUMBER, built=scene.desk.hub.clock(), changed=False, facts=json.dumps(kept_facts))
    keys = [
        (str(wg), int(epoch), str(tag))
        for wg, epoch, tag in scene.desk.rows(
            "SELECT i.wg_id::text, i.epoch, i.tag FROM hub.pr_involvement i JOIN hub.core_pull_task ct ON ct.id = i.id"
            " WHERE ct.repo_id = %s",
            str(scene.repo.id),
        )
    ]
    assert keys
    with scene.desk.hub.pool.connection() as connection:
        kept = hubfacts.kept_many(connection, keys, scene.desk.hub.clock(), records=records)
    assert bool(kept) is found
    assert all(one.facts[mergerules.NOTICE_OWED] is (notice is True) for one in kept.values())


def test_every_deciding_statement_reads_whether_the_repository_owes_the_mark() -> None:
    """The statements that ask `hubfacts.fresh` without `holds.FACTS` add the same fact (`mergerules.with_notice`), and
    the view of the merge conditions carries what `fresh` reads of the facts (the rows, the mark and the notice): before
    #4212's mark it named no state of the rows, and afterwards no mark, so `fresh` never held its facts fresh."""
    owed = mergerules.owes_notice("f.repo_id")
    assert mergerules.owes_notice("p.repo_id") in holds.FACTS
    assert owed in coordinator_store._PULLS
    assert owed in constraints.FACTS
    assert owed in executor._waiting()
    for name in (checks.ROWS, hubfacts.EVIDENCE_CHECK, mergerules.NOTICE_OWED):
        assert f"'{name}'" in merging_conditions.PULL
    assert owed in merging_conditions.PULL
