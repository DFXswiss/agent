"""U-HUB-evaluation (KONZEPT E-93 points 4 to 6, ADR-1869 part 1): the job `evaluation.decide` keeps one stored decision
per open core pull request with the merge executor's own assessment, read only from the Agent DB - nothing while the
switch is off, every failing rule at once, fail closed on missing, stale, failed or contradictory data, bounded
statements by key, a cycle over every open pull request and the end of the decisions of ended ones.

Red on the old state of the pull request: the job ran whatever the switch said (it tested the switch's name) and took
no context, and its decision rules were a copy of their own beside the executor's assessment.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import review_columns
from agent_hub.crypto.encoding import format_time
from agent_hub.evaluation import decide
from agent_hub.evaluation.jobs import JOBS
from agent_hub.features import (
    E93_AGENT_DB_AUTHORITY,
    FINDING_CLASSES,
    MERGE_CRITERIA_HUB,
    MERGE_EXECUTOR,
    RECORDS_DECIDE,
    Switches,
)
from agent_hub.mergepolicy import contract, engine
from agent_hub.mergepolicy.assess import assess
from agent_hub.mergepolicy.inputs import KEY, config_subset
from agent_hub.merging.policy import Pinned
from agent_hub.registry import JOBS as JOB_POINT
from agent_hub.registry import discover
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW, REPOS, feature_facts

APP = REPOS[1]
REPO_ID = UUID("01a28a0c-0000-7000-8000-000000000001")
ORG_ID = UUID("01a28a0c-0000-7000-8000-000000000002")
OTHER = "b" * 40


@pytest.fixture(autouse=True)
def fresh_position() -> Iterator[None]:
    decide._after[0] = decide.FIRST
    yield
    decide._after[0] = decide.FIRST


def stored(facts: Any) -> dict[str, Any]:
    """The facts as `hub.core_pull_facts.facts` keeps them, with the inputs of the merge assessment."""
    data = dataclasses.asdict(facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    data["head_at"] = format_time(facts.head_at)
    data["merge_methods"] = list(facts.merge_methods)
    data[KEY] = {"config": config_subset(APP.config()), "release_gate": None}
    return data


def row(
    facts: Any,
    *,
    built_head: str | None = HEAD,
    state: str = "open",
    live: bool = True,
    open_blockers: int | None = None,
) -> tuple[Any, ...]:
    """A row of `decide._ROW`, or with `open_blockers` one of `decide._ROW_BLOCKERS` (the switch `finding_classes`)."""
    built = NOW - timedelta(minutes=1)
    kept = facts is not None
    return (
        "develop",
        "feature/x",
        HEAD,
        built_head if kept else None,
        facts,
        True if kept else None,
        None,
        built if kept else None,
        built if kept else None,
        None,
        "ok",
        None,
        None,
        REPO_ID,
        42,
        ORG_ID,
        APP.name,
        "develop",
        state,
        live,
        *(() if open_blockers is None else (open_blockers,)),
    )


SWITCHED = [(False, False), (False, True), (True, False), (True, True)]
"""Each state of the switches `finding_classes` and `records_decide`: off/off, records only, classes only, both."""
ROWS = {decide.row_statement(classes=classes, records=records) for classes, records in SWITCHED}
"""Step 2's statement of each state of the switches `finding_classes` and `records_decide`."""


class FakePool:
    """Answers `decide._OPEN` with `opened`, each statement of `ROWS` with `rows` by number and counts `decide._END`."""

    def __init__(self, opened: list[tuple[UUID, int]], rows: dict[int, tuple[Any, ...] | None], ended: int = 0) -> None:
        self.opened = opened
        self.rows = rows
        self.ended = ended
        self.asked: list[tuple[str, Any]] = []

    @contextmanager
    def connection(self) -> Iterator[Any]:
        pool = self

        class Connection:
            @contextmanager
            def transaction(self) -> Iterator[None]:
                yield

            def execute(self, sql: str, params: Any) -> Any:
                pool.asked.append((sql, params))
                if sql == decide._OPEN:
                    return SimpleNamespace(fetchall=lambda: pool.opened)
                if sql in ROWS:
                    return SimpleNamespace(fetchone=lambda: pool.rows.get(params[1]))
                return SimpleNamespace(rowcount=pool.ended if sql == decide._END else 1)

        yield Connection()

    def written(self) -> list[Any]:
        return [params for sql, params in self.asked if sql == decide._WRITE]


class Untouched:
    def connection(self) -> Any:
        raise AssertionError("the job touched the database while the switch is off")


def context(pool: Any, *features: str) -> Any:
    return SimpleNamespace(
        config=SimpleNamespace(features=Switches("dev", frozenset(features))), pool=pool, clock=lambda: NOW
    )


def test_the_job_is_discovered_and_runs_every_minute() -> None:
    found = [job for area, jobs in discover(JOB_POINT) if area == "evaluation" for job in jobs]
    assert [(job.name, job.interval_seconds) for job in found] == [("evaluation.decide", 60.0)]
    assert JOBS[0].run is decide.sweep


def test_off_the_job_reads_and_writes_nothing() -> None:
    assert decide.sweep(context(Untouched())) == {}
    assert decide._after[0] == decide.FIRST


def test_the_decision_is_the_executors_own_assessment_with_every_blocker() -> None:
    clean = decide.decision_of(row(stored(feature_facts(APP, change_class="tests"))), APP.name, "develop", NOW)
    assert clean == decide.Decision("merge", HEAD, ())
    person = decide.decision_of(row(stored(feature_facts(APP, change_class="none"))), APP.name, "develop", NOW)
    assert (person.verdict, person.assessed_sha) == ("person", HEAD)
    red = stored(feature_facts(APP, checks="failure", red_checks=True, review2="defects", mergeable=False))
    blocked = decide.decision_of(row(red), APP.name, "develop", NOW)
    assert blocked.verdict not in ("merge", "person")
    assert len(blocked.blockers) >= 2  # every failing rule, not only the first
    request = Pinned("", APP.name, 42, "develop", HEAD, engine.VERSION, 0, origin=decide.ORIGIN, person=False)
    inputs, _origin = engine.inputs_of((decide.ORIGIN, *row(red)[:15]), request, NOW)
    expected = assess(inputs)
    assert (blocked.verdict, blocked.blockers) == (expected.verdict, engine.failing(expected))


NO_RECORD = (None, None, None, None)
"""The review columns of `decide._ROW_RECORDED` (from `decide.REVIEWS` on) without a review record."""
RECORDED = ("no_defect", True, "no_defect", True)
"""The review columns of a clean Review 1 and Review 2 record of the head."""
ONLY_REVIEW1 = ("no_defect", True, None, False)
"""The review columns of a clean Review 1 record of the head and no Review 2."""


@pytest.mark.parametrize("records", [False, True])
def test_with_records_the_stored_verdict_follows_the_record_not_the_comment(records: bool) -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, "The record decides"): on, the stored decision
    takes Review 1 and Review 2 from the pull request's review columns, which only review records set; a comment the
    kept facts were built from counts for nothing. Off, the comments decide and the columns are not read."""
    commented = (*row(stored(feature_facts(APP, change_class="tests"))), *NO_RECORD)
    unread = stored(feature_facts(APP, change_class="tests", review1="missing", review2="missing"))
    recorded = (*row(unread), *RECORDED)
    by_comment = decide.decision_of(commented, APP.name, "develop", NOW, records=records)
    by_record = decide.decision_of(recorded, APP.name, "develop", NOW, records=records)
    merged = decide.Decision("merge", HEAD, ())
    assert (by_comment == merged, by_record == merged) == (not records, records)
    assert (by_record if not records else by_comment).blockers  # what does not count names why


def test_the_statement_of_the_switch_off_is_the_one_from_before_and_the_switched_one_adds_the_review_columns() -> None:
    """Review 2 of #2296, defect 4: with the switch off the job reads exactly the statement from before the switch
    (`_ROW`, `REVIEWS` columns); only with it on does it read `_ROW_RECORDED`, the same statement with the review
    columns appended (`review_columns.COLUMNS`)."""
    columns, rest = decide._ROW.split(" FROM ", 1)
    assert len(columns.split(",")) == decide.REVIEWS
    assert "review" not in columns
    assert "open_blockers" not in decide._ROW + decide._ROW_RECORDED
    assert columns + ", " + review_columns.COLUMNS + " FROM " + rest == decide._ROW_RECORDED
    assert decide.row_statement(classes=False, records=False) == decide._ROW
    assert decide.row_statement(classes=False, records=True) == decide._ROW_RECORDED


def test_the_statements_of_finding_classes_add_open_blockers_before_the_review_columns() -> None:
    """ADR-2294: only while the switch `finding_classes` is on does step 2 read `p.open_blockers`, at `OPEN_BLOCKERS`,
    and the review columns of `records_decide` follow it (`reviews_at`)."""
    columns, rest = decide._ROW.split(" FROM ", 1)
    assert decide.row_statement(classes=True, records=False) == columns + ", p.open_blockers FROM " + rest
    assert decide.row_statement(classes=True, records=True) == (
        columns + ", p.open_blockers, " + review_columns.COLUMNS + " FROM " + rest
    )
    assert decide.OPEN_BLOCKERS == decide.REVIEWS
    assert (decide.reviews_at(False), decide.reviews_at(True)) == (decide.REVIEWS, decide.REVIEWS + 1)
    assert len(ROWS) == len(SWITCHED)


@pytest.mark.parametrize("review2", ["missing", "waived"])
def test_with_records_a_one_review_author_with_only_review_1_is_no_merge(review2: str) -> None:
    """`one_review_authors` waives no Review 2 for a merge (ADR-1153, `automerge.conditions`): with the switch on, a
    clean Review 1 record alone - whoever opened the pull request, whatever the kept facts say of Review 2 (the guard's
    `waived` of an older runner, or missing) - leaves Review 2 missing, and the stored decision is no merge."""
    unread = stored(feature_facts(APP, change_class="tests", review1="missing", review2=review2))
    found = decide.decision_of((*row(unread), *ONLY_REVIEW1), APP.name, "develop", NOW, records=True)
    assert found.verdict != "merge"
    assert "review2" in found.blockers
    assert "review1" not in found.blockers  # the record's Review 1 counts


@pytest.mark.parametrize(
    "found",
    [
        row(None),  # no facts kept: missing data
        row(stored(feature_facts(APP, change_class="tests")), built_head=OTHER),  # facts of another head: stale
    ],
)
def test_missing_or_stale_facts_block_and_name_no_head(found: tuple[Any, ...]) -> None:
    decision = decide.decision_of(found, APP.name, "develop", NOW)
    assert decision.verdict != "merge"
    assert decision.assessed_sha is None
    assert decision.blockers


def test_a_contradictory_merge_is_stored_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def moved(inputs: Any) -> contract.Assessment:
        return dataclasses.replace(assess(inputs), head_sha=OTHER)

    monkeypatch.setattr(decide, "assess", moved)
    found = decide.decision_of(row(stored(feature_facts(APP, change_class="tests"))), APP.name, "develop", NOW)
    assert found == decide.Decision("unknown", OTHER, (decide.CONTRADICTORY,))


def test_a_failed_assessment_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(inputs: Any) -> contract.Assessment:
        raise ValueError("broken facts")

    monkeypatch.setattr(decide, "assess", broken)
    found = decide.decision_of(row(stored(feature_facts(APP))), APP.name, "develop", NOW)
    assert found == decide.Decision("unknown", None, (decide.FAILED,))


def test_the_hub_wide_gates_follow_the_executors_switches() -> None:
    assert decide.gates(Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))) == ()
    assert decide.gates(Switches("dev", frozenset({MERGE_EXECUTOR}))) == (engine.CRITERIA,)
    assert decide.gates(Switches("dev", frozenset({MERGE_CRITERIA_HUB}))) == (decide.UNASSESSED,)
    assert decide.gates(Switches("prd")) == (decide.UNASSESSED, engine.CRITERIA)


def test_without_the_kept_constraints_check_merge_criteria_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "WORKGROUP_CRITERIA", engine.no_kept_criteria)
    assert decide.gates(Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))) == (engine.CRITERIA,)


@pytest.mark.parametrize("change_class", ["tests", "none"])
def test_a_closed_gate_never_leaves_merge_or_person(change_class: str) -> None:
    """The executor refuses every request on `merge_criteria` while `merge_criteria_hub` is off (ADR-1316 D-7), so the
    decision never reads `merge` or `person` then: the gate is the first blocker, the pull request's own rules
    follow."""
    found = row(stored(feature_facts(APP, change_class=change_class)))
    gated = decide.decision_of(found, APP.name, "develop", NOW, (engine.CRITERIA,))
    assert gated == decide.Decision("blocked", HEAD, (engine.CRITERIA,))
    red = row(stored(feature_facts(APP, checks="failure", red_checks=True, review2="defects")))
    open_rules = decide.decision_of(red, APP.name, "develop", NOW)
    both = decide.decision_of(red, APP.name, "develop", NOW, (decide.UNASSESSED, engine.CRITERIA))
    assert both.blockers == (decide.UNASSESSED, engine.CRITERIA, *open_rules.blockers)
    assert both.verdict == open_rules.verdict


def test_a_pass_writes_one_decision_per_open_pull_request_by_its_key_and_ends_the_ended() -> None:
    facts = stored(feature_facts(APP, change_class="tests"))
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43), (REPO_ID, 44)], {42: row(facts), 43: row(facts, state="closed")}, 2)
    counted = decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB))
    assert counted == {"merge": 1, "not_open": 2, "ended": 2}
    written = pool.written()
    assert len(written) == 1
    repo_id, number, org_id, head, assessed, verdict, blockers, version, at = written[0][:9]
    assert (repo_id, number, org_id, head, assessed, verdict, blockers) == (
        REPO_ID,
        42,
        ORG_ID,
        HEAD,
        HEAD,
        "merge",
        [],
    )
    assert (version, at) == (engine.VERSION, NOW)
    assert pool.asked[0] == (decide._OPEN, (*decide.FIRST, decide.BATCH))
    assert pool.asked[-1] == (decide._END, (NOW, decide.ENDED_BATCH))
    assert decide._after[0] == decide.FIRST  # a short batch reached the end: the next pass starts a new cycle
    gated = FakePool([(REPO_ID, 42)], {42: row(facts)})
    assert decide.sweep(context(gated, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR)) == {"blocked": 1}
    assert gated.written()[0][5:7] == ("blocked", [engine.CRITERIA])


@pytest.mark.parametrize(("classes", "blockers"), [(False, None), (True, 0)])
def test_without_an_open_merge_blocker_or_the_switch_the_decision_is_as_before(
    classes: bool, blockers: int | None
) -> None:
    """Switch `finding_classes` off (ADR-2294): the row carries no count of open merge blockers and the decision is the
    one from before; on, a count of zero changes none either."""
    found = row(stored(feature_facts(APP, change_class="tests")), open_blockers=blockers)
    assert decide.decision_of(found, APP.name, "develop", NOW, classes=classes) == decide.Decision("merge", HEAD, ())


@pytest.mark.parametrize(("classes", "records"), SWITCHED)
def test_each_state_of_the_two_switches_takes_its_columns_of_its_row(classes: bool, records: bool) -> None:
    """The source of Review 1 and Review 2 is the switch `records_decide`'s, what blocks a merge the switch
    `finding_classes`'s: with `records` the clean review record of the head stands for the missing comments, with
    `classes` an open merge blocker holds the merge, also when both are on (the review columns follow the count)."""
    unread = feature_facts(APP, change_class="tests", review1="missing", review2="missing")
    facts = stored(unread if records else feature_facts(APP, change_class="tests"))
    found = (*row(facts, open_blockers=1 if classes else None), *(RECORDED if records else ()))
    expected = decide.Decision("wait", HEAD, ("merge_blockers",)) if classes else decide.Decision("merge", HEAD, ())
    assert decide.decision_of(found, APP.name, "develop", NOW, classes=classes, records=records) == expected
    if classes:
        cleared = (*row(facts, open_blockers=0), *(RECORDED if records else ()))
        merged = decide.decision_of(cleared, APP.name, "develop", NOW, classes=classes, records=records)
        assert merged == decide.Decision("merge", HEAD, ())


def test_with_the_switch_on_an_open_merge_blocker_is_a_blocker_of_the_decision() -> None:
    """Switch on: the decision names `merge_blockers` exactly as the executor's assessor refuses on it; the stored
    decision on a real database is `tests/platform/hub/automerge/test_merge_blockers_lifecycle.py`."""
    found = row(stored(feature_facts(APP, change_class="tests")), open_blockers=1)
    on = decide.decision_of(found, APP.name, "develop", NOW, classes=True)
    assert on == decide.Decision("wait", HEAD, ("merge_blockers",))


@pytest.mark.parametrize("records", [False, True])
def test_a_pass_stores_the_verdict_of_the_record_with_the_switch_on(records: bool) -> None:
    """The job's next cycle stores the verdict the record decides (switch `records_decide`): a comment without a record
    no longer merges, a record without a comment does; off, as before."""
    switches = (E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB, *((RECORDS_DECIDE,) if records else ()))
    commented = (*row(stored(feature_facts(APP, change_class="tests"))), *NO_RECORD)
    unread = stored(feature_facts(APP, change_class="tests", review1="missing", review2="missing"))
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {42: commented, 43: (*row(unread), *RECORDED)})
    decide.sweep(context(pool, *switches))
    verdicts = [params[5] for params in pool.written()]
    assert (verdicts[0] == "merge", verdicts[1] == "merge") == (not records, records)
    read = {sql for sql, _params in pool.asked if sql in ROWS}
    assert read == {decide._ROW_RECORDED if records else decide._ROW}


@pytest.mark.parametrize(("classes", "records"), SWITCHED)
def test_a_pass_reads_the_one_statement_of_the_switches_through_decide_switched(
    classes: bool, records: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every pull request of a pass is decided through `decide_switched`, the one reader of the switches, and its row is
    the statement of exactly their state (both off: `decide._ROW`, the one from before both)."""
    called: list[Switches] = []
    switched = decide.decide_switched

    def counted(connection: Any, repo_id: UUID, number: int, now: Any, switches: Switches) -> str:
        called.append(switches)
        return switched(connection, repo_id, number, now, switches)

    monkeypatch.setattr(decide, "decide_switched", counted)
    on = (*((FINDING_CLASSES,) if classes else ()), *((RECORDS_DECIDE,) if records else ()))
    facts = stored(feature_facts(APP, change_class="tests"))
    found = (*row(facts, open_blockers=0 if classes else None), *(RECORDED if records else ()))
    pool = FakePool([(REPO_ID, 42)], {42: found})
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB, *on)) == {"merge": 1}
    assert len(called) == 1
    read = [sql for sql, _params in pool.asked if sql in ROWS]
    assert read == [decide.row_statement(classes=classes, records=records)]


def test_a_full_batch_moves_the_position_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decide, "BATCH", 2)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {})
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert decide._after[0] == (REPO_ID, 43)
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert pool.asked[-4] == (decide._OPEN, (REPO_ID, 43, 2))


def test_one_failing_pull_request_never_stops_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(
        connection: Any, repo_id: UUID, number: int, now: Any, hub_gates: Any, *, classes: bool, records: bool
    ) -> str:
        raise RuntimeError("lost connection")

    monkeypatch.setattr(decide, "_decide", broken)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {})
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY)) == {"failed": 2}
    assert pool.asked[-1][0] == decide._END


def test_every_statement_is_by_a_key_or_bounded() -> None:
    assert decide._OPEN.endswith("LIMIT %s")
    assert "p.state = 'open'" in decide._OPEN
    assert "LIMIT %s)" in decide._END
    assert "d.verdict <> 'ended'" in decide._END
    assert all(statement.endswith("WHERE p.repo_id = %s AND p.number = %s") for statement in ROWS)
    assert "ON CONFLICT (repo_id, number)" in decide._WRITE
    statements = (decide._OPEN, *ROWS, decide._WRITE, decide._END)
    assert "DELETE" not in " ".join(statements).upper()
    assert {*contract.VERDICTS, "ended"} == decide.VERDICTS
