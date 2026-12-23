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

from agent_hub.crypto.encoding import format_time
from agent_hub.evaluation import decide
from agent_hub.evaluation.jobs import JOBS
from agent_hub.features import E93_AGENT_DB_AUTHORITY, FINDING_CLASSES, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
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
    facts: Any, *, built_head: str | None = HEAD, state: str = "open", live: bool = True, open_blockers: int = 0
) -> tuple[Any, ...]:
    """A row of `decide._ROW`."""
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
        open_blockers,
    )


class FakePool:
    """Answers `decide._OPEN` with `opened`, `decide._ROW` with `rows` by number and counts `decide._END`."""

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
                if sql == decide._ROW:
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


@pytest.mark.parametrize(("classes", "blockers"), [(False, 0), (False, 2), (True, 0)])
def test_without_an_open_merge_blocker_or_the_switch_the_decision_is_as_before(classes: bool, blockers: int) -> None:
    """Switch `finding_classes` off (ADR-2294): the count of open merge blockers changes no decision; on, a count of
    zero changes none either."""
    found = row(stored(feature_facts(APP, change_class="tests")), open_blockers=blockers)
    assert decide.decision_of(found, APP.name, "develop", NOW, classes=classes) == decide.Decision("merge", HEAD, ())


def test_with_the_switch_on_an_open_merge_blocker_is_a_blocker_of_the_decision() -> None:
    """Switch on: the stored decision names `merge_blockers` exactly as the executor's assessor refuses on it, and the
    job takes the switch from the hub's features."""
    found = row(stored(feature_facts(APP, change_class="tests")), open_blockers=1)
    on = decide.decision_of(found, APP.name, "develop", NOW, classes=True)
    assert on == decide.Decision("wait", HEAD, ("merge_blockers",))
    switches = (E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB)
    off_pool = FakePool([(REPO_ID, 42)], {42: found})
    assert decide.sweep(context(off_pool, *switches)) == {"merge": 1}
    decide._after[0] = decide.FIRST
    on_pool = FakePool([(REPO_ID, 42)], {42: found})
    assert decide.sweep(context(on_pool, *switches, FINDING_CLASSES)) == {"wait": 1}
    assert on_pool.written()[0][5:7] == ("wait", ["merge_blockers"])


@pytest.mark.parametrize(("classes", "verdict"), [(False, "merge"), (True, "wait")])
def test_one_pull_request_decided_outside_the_pass_follows_the_same_switches(classes: bool, verdict: str) -> None:
    """`decide_switched` stores the decision the pass would store under the same switches, in both states of
    `finding_classes` (ADR-2294)."""
    found = row(stored(feature_facts(APP, change_class="tests")), open_blockers=1)
    names = {MERGE_EXECUTOR, MERGE_CRITERIA_HUB} | ({FINDING_CLASSES} if classes else set())
    pool = FakePool([], {42: found})
    with pool.connection() as connection:
        assert decide.decide_switched(connection, REPO_ID, 42, NOW, Switches("dev", frozenset(names))) == verdict
    assert pool.written()[0][5:7] == (verdict, ["merge_blockers"] if classes else [])
    gated = FakePool([], {42: found})
    with gated.connection() as connection:
        assert decide.decide_switched(connection, REPO_ID, 42, NOW, Switches("prd")) == "blocked"
    assert gated.written()[0][6][:2] == [decide.UNASSESSED, engine.CRITERIA]


def test_a_full_batch_moves_the_position_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decide, "BATCH", 2)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {})
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert decide._after[0] == (REPO_ID, 43)
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert pool.asked[-4] == (decide._OPEN, (REPO_ID, 43, 2))


def test_one_failing_pull_request_never_stops_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(connection: Any, repo_id: UUID, number: int, now: Any, hub_gates: Any, *, classes: bool) -> str:
        raise RuntimeError("lost connection")

    monkeypatch.setattr(decide, "decide_one", broken)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {})
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY)) == {"failed": 2}
    assert pool.asked[-1][0] == decide._END


def test_every_statement_is_by_a_key_or_bounded() -> None:
    assert decide._OPEN.endswith("LIMIT %s")
    assert "p.state = 'open'" in decide._OPEN
    assert "LIMIT %s)" in decide._END
    assert "d.verdict <> 'ended'" in decide._END
    assert decide._ROW.endswith("WHERE p.repo_id = %s AND p.number = %s")
    assert "ON CONFLICT (repo_id, number)" in decide._WRITE
    assert "DELETE" not in " ".join((decide._OPEN, decide._ROW, decide._WRITE, decide._END)).upper()
    assert {*contract.VERDICTS, "ended"} == decide.VERDICTS
