"""ADR-2294 through the hub's records and a real PostgreSQL: a Review 1 and a Review 2 record stored by the records
storage (`agent_hub.records.store.insert_record`) name the open merge blockers of the pull request's head, and the
merge executor's assessment (`engine.HubAssessor`, statement `engine._ROW`) and the stored decision
(`evaluation.decide.decide_switched`, the one path, statements `decide.row_statement` and `decide._WRITE` or
`decide._WRITE_GUARDED`) count them at the head they read (`engine.HEAD_BLOCKERS`, #2383) only while the switch
`finding_classes` is on: then an open merge blocker, or no review record of the head at all (an unknown count),
refuses the request with `merge_blockers` and is a blocker of `hub.core_pull_decision`; to-dos and hints never hold a
merge. Beside
the switch `records_decide` (the source of Review 1 and Review 2) each of the four states of both reads its one
statement, and with both off the statements and the decision are those from before both.

Red on the old state: the assessment and the decision took no count of merge blockers, so a stored review with a merge
blocker let the head pass."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import holds, mergereleases, review_columns
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.features import (
    E93_AGENT_DB_AUTHORITY,
    FINDING_CLASSES,
    MERGE_CRITERIA_HUB,
    MERGE_EXECUTOR,
    RECORDS_DECIDE,
    Switches,
)
from agent_hub.mergepolicy import engine
from agent_hub.merging.policy import Pinned
from agent_hub.pulls import store as pulls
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


def _rebuilt(scene: Scene) -> None:
    """The facts of the head anew (the review rows moved the pull request's time of change), as a hub of the switch
    `records_decide` keeps them (`review_columns.BUILT`): its decision takes no facts a build without it made."""
    scene.run(built())
    scene.desk.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s::jsonb WHERE repo_id = %s AND number = %s",
        json.dumps({review_columns.BUILT: True}),
        str(scene.repo.id),
        support.NUMBER,
    )


def _store(scene: Scene, run: int, *found: Finding, decided: bool = False) -> None:
    """A review record of `run` at `HEAD` with `found`, stored by the records storage in its own transaction; `decided`:
    with its review row and the review columns of the pull request, as the record's path writes them while the switch
    `records_decide` is on (`store.decide_review`)."""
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
        stored = store.insert_record(connection, new)
        if decided:
            switches = Switches("dev", frozenset({RECORDS_DECIDE}))
            store.decide_review(connection, stored, switches=switches, now=scene.desk.hub.clock())
            written = connection.execute("SELECT 1 FROM hub.core_review WHERE record_id = %s", (stored.record.id,))
            assert written.fetchone() is not None  # the record's review row


class _Asked:
    """A connection of the real database that keeps the text of every statement it runs."""

    def __init__(self, connection: Any, asked: list[str]) -> None:
        self.connection = connection
        self.asked = asked

    def execute(self, sql: Any, params: Any = None) -> Any:
        self.asked.append(str(sql))
        return self.connection.execute(sql, params)

    def transaction(self) -> Any:
        return self.connection.transaction()


class _Recording:
    """The hub's pool, whose connections keep the statements they run (`_Asked`)."""

    def __init__(self, pool: Any) -> None:
        self.pool = pool
        self.asked: list[str] = []

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self.pool.connection() as connection:
            yield _Asked(connection, self.asked)


def _assessed(
    scene: Scene, request: str, *, classes: bool, records: bool = False, asked: list[str] | None = None
) -> Any:
    pool = _Recording(scene.desk.hub.pool)
    assessor = engine.HubAssessor(
        pool,
        scene.desk.hub.clock,
        criteria_on_hub=True,
        criteria=lambda _connection, _request: None,
        classes=classes,
        records=records,
    )
    found = assessor.assess(Pinned(request, "dfxswiss/app", support.NUMBER, "develop", HEAD, engine.VERSION, 0))
    if asked is not None:
        asked.extend(pool.asked)
    return found


def _decided(
    scene: Scene, repo: UUID, switches: Switches, asked: list[str] | None = None
) -> tuple[str, str, list[str]]:
    """`decide_switched` on the real database, then the stored decision: the verdict it answered and the kept verdict
    and blockers of `hub.core_pull_decision`; `asked` takes the statements it ran."""
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        kept_asked = _Asked(connection, [] if asked is None else asked)
        verdict = decide.decide_switched(kept_asked, repo, support.NUMBER, scene.desk.hub.clock(), switches)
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
    # no review record of the head yet: the count is unknown, which holds the merge (#2383)
    unrecorded = _assessed(scene, request, classes=True)
    assert (unrecorded.passes, unrecorded.reasons) == (False, ("merge_blockers",))
    assert _assessed(scene, request, classes=False).passes is True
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


# ------------------------------------------------------------------ the two switches: finding_classes, records_decide

DEVELOP_ROW = (
    "SELECT r.default_branch, p.head, p.head_sha, f.head_sha, "
    + holds.FACTS
    + ", f.checks_read, f.failure, f.built_at,"
    " f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, r.id, p.number,"
    " r.org_id, r.full_name, p.base, p.state, (r.unlisted_at IS NULL AND r.coordinated), "
    + mergereleases.STANDING
    + " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""The stored decision's read of a pull request as it was before both switches, word for word, with the two holds of
every decision (`holds.FACTS`) and, as its last column, the admin's release that stands (`mergereleases.STANDING`)."""
DEVELOP_ENGINE_ROW = (
    "SELECT m.origin, r.default_branch, p.head, p.head_sha, f.head_sha, " + holds.FACTS + ", f.checks_read, f.failure,"
    " f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, r.id, p.number"
    " FROM hub.merge_request m JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number"
    " WHERE m.id = %s"
)
"""The merge executor's read of a request as it was before both switches, word for word, with the same two holds."""
STATES = [(False, False), (False, True), (True, False), (True, True)]
"""(`finding_classes`, `records_decide`): both off, records only, classes only, both on."""


@pytest.fixture
def unnamed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The records' Review 2 counts without a Review 2 model of the approval policy (as in
    `tests/platform/hub/records/test_decide.py`): the records name two models."""
    monkeypatch.setattr(pulls, "review2_model", lambda repo, base: None)


def _switches(classes: bool, records: bool) -> Switches:
    on = {name for name, wanted in ((FINDING_CLASSES, classes), (RECORDS_DECIDE, records)) if wanted}
    return Switches("dev", SWITCHED | on)


def _in_each_state(scene: Scene, repo: UUID, request: str) -> dict[tuple[bool, bool], tuple[Any, ...]]:
    """For each state of the two switches: the stored decision through `decide_switched` (verdict, blockers) with the
    statement it read, and the executor's assessment (passes, reasons) with the statement it read."""
    found: dict[tuple[bool, bool], tuple[Any, ...]] = {}
    for classes, records in STATES:
        asked: list[str] = []
        verdict, _kept, blockers = _decided(scene, repo, _switches(classes, records), asked)
        # beside the write, `_KEPT_VIEW` and `_EXCUSED` are for the view of the page alone
        beside = (decide._WRITE, decide._WRITE_GUARDED, decide._KEPT_VIEW, decide._EXCUSED)
        read = [sql for sql in asked if sql not in beside]
        assessed: list[str] = []
        assessment = _assessed(scene, request, classes=classes, records=records, asked=assessed)
        found[classes, records] = (verdict, blockers, read, assessment.passes, assessment.reasons, assessed)
    return found


def _statements_are_those_of_the_states(found: dict[tuple[bool, bool], tuple[Any, ...]]) -> None:
    for (classes, records), (_verdict, _blockers, read, _passes, _reasons, assessed) in found.items():
        assert read == [decide.row_statement(classes=classes, records=records)]
        assert assessed == [engine.row_statement(classes=classes, records=records)]
    assert found[False, False][2] == [DEVELOP_ROW]
    assert found[False, False][5] == [DEVELOP_ENGINE_ROW]


def test_in_each_state_of_the_two_switches_the_one_path_reads_its_statement_and_a_merge_blocker_holds_by_classes(
    scene: Scene, stub_inputs: list[str], unnamed: None
) -> None:
    """The one decision path (`decide_switched`) and the executor on the real database, in the four states of the
    switches `finding_classes` and `records_decide`, for a head whose Review 2 record names an open merge blocker
    while its comments were clean. Both off: the statements are word for word those from before both switches and
    the decision is the one from before the record. `records_decide` decides the source of Review 1 and Review 2 (the
    record's Review 2 with defects), `finding_classes` what blocks a merge (`merge_blockers`); both on, both hold."""
    repo, request = _prepared(scene)
    before, _kept, blockers_before = _decided(scene, repo, _switches(False, False))
    assert _assessed(scene, request, classes=False).passes is True
    _store(scene, 1, Finding("hint"), decided=True)
    _store(scene, 2, Finding("merge_blocker", harm="data"), decided=True)
    _rebuilt(scene)
    assert _open_blockers(scene) == 1
    found = _in_each_state(scene, repo, request)
    _statements_are_those_of_the_states(found)
    assert found[False, False][:2] == (before, blockers_before)  # both off: exactly as before
    assert found[False, False][3:5] == (True, ())
    for state, (review2, merge_blockers) in {
        (False, True): (True, False),
        (True, False): (False, True),
        (True, True): (True, True),
    }.items():
        verdict, blockers, _read, passes, reasons, _assessed_read = found[state]
        assert verdict != "merge"
        assert ("review2" in blockers, "merge_blockers" in blockers) == (review2, merge_blockers), state
        assert passes is False
        assert ("merge_blockers" in reasons) is (merge_blockers and not review2), state


def test_in_each_state_of_the_two_switches_clean_records_decide_as_the_clean_comments(
    scene: Scene, stub_inputs: list[str], unnamed: None
) -> None:
    """Clean review records of the head beside clean comments: every state of the two switches stores the decision
    from before the records, and the executor passes in each; to-dos hold nothing."""
    repo, request = _prepared(scene)
    before, _kept, blockers_before = _decided(scene, repo, _switches(False, False))
    _store(scene, 1, Finding("hint"), decided=True)
    _store(scene, 2, Finding("task_todo"), decided=True)
    _rebuilt(scene)
    assert _open_blockers(scene) == 0
    found = _in_each_state(scene, repo, request)
    _statements_are_those_of_the_states(found)
    for state, (verdict, blockers, _read, passes, reasons, _assessed_read) in found.items():
        assert (verdict, blockers, passes, reasons) == (before, blockers_before, True, ()), state
