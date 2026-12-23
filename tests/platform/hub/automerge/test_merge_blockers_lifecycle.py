"""ADR-2294 through the hub's records and a real PostgreSQL: a Review 1 and a Review 2 record stored by the records
storage (`agent_hub.records.store.insert_record`) count the open merge blockers of the pull request's head
(`core_pull.open_blockers`), and the merge executor's assessment (`engine.HubAssessor`, statement `engine._ROW`) and
the stored decision (`evaluation.decide.decide_one` and `decide_switched`, statements `decide._ROW` and `decide._WRITE`)
read that count only while the switch `finding_classes` is on: then an open merge blocker refuses the request with
`merge_blockers` and is a blocker of `hub.core_pull_decision`; to-dos and hints never hold a merge.

Red on the old state: the assessment and the decision took no count of merge blockers, so a stored review with a merge
blocker let the head pass."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.features import E93_AGENT_DB_AUTHORITY, FINDING_CLASSES, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine
from agent_hub.merging.policy import Pinned
from agent_hub.records import store
from agent_hub.records.store import Finding, NewRecord
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, built, scene
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import _request, stub_inputs

__all__ = ["scene", "stub_inputs"]

SWITCHED = frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})
"""The executor's own switches, under which the hub-wide gates are open (`decide.gates`)."""


def _prepared(scene: Scene) -> tuple[UUID, str]:
    """The scene's pull request with kept facts of `HEAD` in a coordinated repository, and a live merge request of the
    hub's own path for it: the repository's key and the request's ID."""
    scene.desk.execute(
        "UPDATE hub.core_repo SET full_name = 'dfxswiss/app', default_branch = 'develop', coordinated = true"
        " WHERE id = %s",
        str(scene.repo.id),
    )
    scene.context.config = type(scene.context.config)(features=Switches("dev", frozenset({MERGE_EXECUTOR})))
    scene.run(built())
    return UUID(str(scene.repo.id)), _request(scene)


def _store(scene: Scene, run: int, *found: Finding) -> None:
    """A review record of `run` at `HEAD` with `found`, stored by the records storage in its own transaction."""
    [task] = scene.desk.rows(
        "SELECT t.id, t.wg_id FROM hub.task t WHERE t.org_id = %s ORDER BY t.created_at LIMIT 1", scene.desk.org
    )
    new = NewRecord(
        org=UUID(str(scene.desk.org)),
        wg=UUID(str(task[1])),
        repo=UUID(str(scene.repo.id)),
        number=support.NUMBER,
        kind="review",
        head=HEAD,
        session=UUID(uuid7()),
        task=UUID(str(task[0])),
        at=scene.desk.hub.clock(),
        run=run,
        passes=1,
        models=("model-one", "model-two"),
        findings=found,
    )
    with scene.desk.hub.pool.connection() as connection:
        store.insert_record(connection, new)


def _assessed(scene: Scene, request: str, *, classes: bool) -> Any:
    assessor = engine.HubAssessor(
        scene.desk.hub.pool,
        scene.desk.hub.clock,
        criteria_on_hub=True,
        criteria=lambda _connection, _request: None,
        classes=classes,
    )
    return assessor.assess(Pinned(request, "dfxswiss/app", support.NUMBER, "develop", HEAD, engine.VERSION, 0))


def _decided(scene: Scene, repo: UUID, switches: Switches) -> tuple[str, str, list[str]]:
    """`decide_switched` on the real database, then the stored decision: the verdict it answered and the kept verdict
    and blockers of `hub.core_pull_decision`."""
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        verdict = decide.decide_switched(connection, repo, support.NUMBER, scene.desk.hub.clock(), switches)
    [kept] = scene.desk.rows(
        "SELECT verdict, blockers FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s",
        str(repo),
        support.NUMBER,
    )
    assert kept[0] == verdict
    return verdict, str(kept[0]), list(kept[1])


def _open_blockers(scene: Scene) -> int:
    [found] = scene.desk.rows(
        "SELECT open_blockers FROM hub.core_pull WHERE repo_id = %s AND number = %s", str(scene.repo.id), support.NUMBER
    )
    return int(found[0])


def test_a_stored_merge_blocker_holds_the_merge_only_with_the_switch_on(scene: Scene, stub_inputs: list[str]) -> None:
    repo, request = _prepared(scene)
    assert _assessed(scene, request, classes=True).passes is True  # no review record yet: nothing is open
    _store(scene, 1, Finding("hint"))
    _store(scene, 2, Finding("merge_blocker", harm="data"))
    assert _open_blockers(scene) == 1
    off = _assessed(scene, request, classes=False)
    assert (off.passes, off.reasons) == (True, ())
    on = _assessed(scene, request, classes=True)
    assert (on.passes, on.head_sha, on.reasons) == (False, HEAD, ("merge_blockers",))
    _verdict, _kept, blockers_off = _decided(scene, repo, Switches("dev", SWITCHED))
    assert "merge_blockers" not in blockers_off
    verdict_on, _kept, blockers_on = _decided(scene, repo, Switches("dev", SWITCHED | {FINDING_CLASSES}))
    assert verdict_on != "merge"
    assert set(blockers_on) - set(blockers_off) == {"merge_blockers"}
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        one = decide.decide_one(connection, repo, support.NUMBER, scene.desk.hub.clock(), classes=True)
    assert one == verdict_on
    # Review 1 of #2294 (D3): the job's pass takes the switch from its features
    query = "SELECT blockers FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s"
    for names, blocked in ((SWITCHED, False), (SWITCHED | {FINDING_CLASSES}, True)):
        decide._after[0] = decide.FIRST
        switches = Switches("dev", names | {E93_AGENT_DB_AUTHORITY})
        context = SimpleNamespace(
            pool=scene.desk.hub.pool, clock=scene.desk.hub.clock, config=SimpleNamespace(features=switches)
        )
        assert decide.sweep(context)
        [kept] = scene.desk.rows(query, str(repo), support.NUMBER)
        assert ("merge_blockers" in kept[0]) is blocked


@pytest.mark.parametrize("classes", [False, True])
def test_a_review_with_only_to_dos_and_hints_stays_mergeable(
    scene: Scene, stub_inputs: list[str], classes: bool
) -> None:
    """A missing test is a to-do, never a merge blocker (owner decision 3): in both states of the switch the head
    passes and the stored decision names no `merge_blockers`."""
    repo, request = _prepared(scene)
    _store(scene, 1, Finding("task_todo"), Finding("hint"))
    _store(scene, 2, Finding("task_todo"))
    assert _open_blockers(scene) == 0
    found = _assessed(scene, request, classes=classes)
    assert (found.passes, found.reasons) == (True, ())
    names = SWITCHED | ({FINDING_CLASSES} if classes else set())
    _verdict, _kept, blockers = _decided(scene, repo, Switches("dev", names))
    assert "merge_blockers" not in blockers
