"""ADR-695, addendum of 2027-01-02 (the hub merges in the moment the last merge condition is met): the commit of a
review record starts the hub's decision on Ready and merge at once, without a pass of the reader in between
(`agent_hub.automerge.recorddecide`), and every merge of the hub is measured from its last condition
(`agent_hub.automerge.metrics.Lag`). No database: the statements are tested in
`tests/platform/hub/records/test_own_record.py`.

Red before the change: nothing decided after a record but the build that followed the reader's read at GitHub."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubdecide, jobs, metrics, ownrecord, recorddecide
from agent_hub.db import pool as db_pool
from agent_hub.pulls import handoff
from agent_hub.pulls import signals as pull_signals

REPO, OTHER_REPO = UUID(int=7), UUID(int=8)
SEEN = ownrecord.Seen(UUID(int=1), "a" * 40, datetime(2027, 1, 2, 19, 22, 3, 250001, tzinfo=UTC), "d" * 32)
CONTEXT = SimpleNamespace(pool="pool", clock=lambda: datetime(2027, 1, 2, 19, 24, 44, tzinfo=UTC))


@pytest.fixture(autouse=True)
def empty() -> Iterator[None]:
    recorddecide._ASKED.clear()
    yield
    recorddecide._ASKED.clear()


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """What a pass does, in its order: `wake`, `carry`, `decide` and `name`, each with what it was given."""
    found: list[tuple[Any, ...]] = []

    @contextmanager
    def transaction(pool: Any) -> Iterator[str]:
        assert pool == "pool"
        yield "connection"

    def carry(connection: Any, repo: UUID, number: int, seen: ownrecord.Seen) -> bool:
        assert connection == "connection"
        found.append(("carry", repo, number, seen))
        return number != 13

    def decide(pool: Any, clock: Any, *, pulls: list[Any], patient: bool) -> int:
        assert (pool, clock, patient) == ("pool", CONTEXT.clock, True)
        found.append(("decide", tuple(pulls)))
        return len(pulls)

    def name(pool: Any, clock: Any, pulls: list[Any], *, patient: bool, passed: bool) -> None:
        assert (pool, clock, patient, passed) == ("pool", CONTEXT.clock, True, True)
        found.append(("name", tuple(pulls)))

    def wake(job: str) -> bool:
        found.append(("wake", job))
        return True

    monkeypatch.setattr(db_pool, "transaction", transaction)
    monkeypatch.setattr(ownrecord, "carry", carry)
    monkeypatch.setattr(hubdecide, "decide_finished", decide)
    monkeypatch.setattr(hubdecide, "name_waits", name)
    monkeypatch.setattr(recorddecide, "wake", wake)
    return found


def test_a_record_begins_the_pass_and_the_pass_decides_its_pull_request_without_a_read(
    steps: list[tuple[Any, ...]],
) -> None:
    """The order of the event path: the record's commit wakes the job, the job keeps the facts of the head and then
    decides exactly the asked pull request; nothing else lies between, no reader and no timer."""
    recorddecide.ask(REPO, 7, SEEN)
    assert steps == [("wake", recorddecide.JOB)]
    assert recorddecide.run(CONTEXT) == 1
    assert steps[1:] == [("carry", REPO, 7, SEEN), ("decide", ((REPO, 7),)), ("name", ((REPO, 7),))]
    del steps[:]
    assert recorddecide.run(CONTEXT) == 0  # nothing asked: no statement, no decision
    assert steps == []


def test_a_record_without_what_it_saw_is_decided_all_the_same_and_carries_nothing(
    steps: list[tuple[Any, ...]],
) -> None:
    recorddecide.ask(REPO, 7)
    recorddecide.ask(OTHER_REPO, 13, SEEN)  # its carry is refused: decided on what the build kept, as before
    assert recorddecide.run(CONTEXT) == 2
    assert [step for step in steps if step[0] != "wake"] == [
        ("carry", OTHER_REPO, 13, SEEN),
        ("decide", ((REPO, 7), (OTHER_REPO, 13))),
        ("name", ((REPO, 7), (OTHER_REPO, 13))),
    ]


def test_a_carry_that_fails_never_holds_the_decision(
    steps: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any) -> bool:
        raise RuntimeError("no connection")

    monkeypatch.setattr(ownrecord, "carry", broken)
    recorddecide.ask(REPO, 7, SEEN)
    with caplog.at_level(logging.ERROR, logger="agent_hub.automerge"):
        assert recorddecide.run(CONTEXT) == 1
    assert "carry of" in caplog.text
    assert ("decide", ((REPO, 7),)) in steps


def test_a_second_record_of_a_pull_request_replaces_the_first_and_the_list_is_bounded(
    steps: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    later = ownrecord.Seen(UUID(int=2), SEEN.head, SEEN.before, "e" * 32)
    recorddecide.ask(REPO, 7, SEEN)
    recorddecide.ask(REPO, 8, SEEN)
    recorddecide.ask(REPO, 7, later)
    assert list(recorddecide._ASKED.items()) == [((REPO, 8), SEEN), ((REPO, 7), later)]
    monkeypatch.setattr(recorddecide, "ASKED_MAX", 2)
    recorddecide.ask(REPO, 9)
    assert list(recorddecide._ASKED) == [(REPO, 7), (REPO, 9)]  # the oldest is left to the sweep and the build
    monkeypatch.setattr(recorddecide, "PER_PASS", 1)
    del steps[:]
    assert recorddecide.run(CONTEXT) == 1
    assert steps[0] == ("wake", recorddecide.JOB)  # more is asked than one pass takes: the next begins at once
    assert recorddecide.run(CONTEXT) == 1
    assert [step[1] for step in steps if step[0] == "decide"] == [((REPO, 7),), ((REPO, 9),)]


def test_the_signal_of_a_record_asks_the_decision_with_what_the_record_saw(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[Any, ...]] = []
    monkeypatch.setattr(recorddecide, "ask", lambda *found: asked.append(found))
    monkeypatch.setattr(handoff, "enqueue", lambda reads: asked.append(("reader", len(reads))))
    pull_signals.on_recorded(pull_signals.RECORDED, {"repo_id": REPO, "number": 7, **SEEN.ids()})
    pull_signals.on_recorded(pull_signals.RECORDED, {"repo_id": str(REPO), "number": "7"})
    # the decision is asked before the reader's queue, which may refuse a key
    assert asked == [(REPO, 7, SEEN), ("reader", 1), (REPO, 7, None), ("reader", 1)]


def test_the_job_is_wakeable_and_its_period_is_only_a_net() -> None:
    [job] = [job for job in jobs.JOBS if job.name == recorddecide.JOB]
    assert (job.name, job.wakeable, job.interval_seconds) == ("automerge.record_decide", True, 5.0)


# -------------------------------------------------------------------------------------------------- the figure


def test_a_merge_later_than_the_bound_is_counted_late() -> None:
    lag = metrics.Lag()
    assert [lag.merged(seconds) for seconds in (0.4, 30.0, 30.1, 624.0, -2.0)] == [False, False, True, True, False]
    assert lag.late() == 2
    lines = lag.lines()
    assert f'{metrics.LAG_NAME}_bucket{{le="1.0"}} 2' in lines
    assert f'{metrics.LAG_NAME}_bucket{{le="30.0"}} 3' in lines
    assert f'{metrics.LAG_NAME}_bucket{{le="60.0"}} 4' in lines
    assert f'{metrics.LAG_NAME}_bucket{{le="+Inf"}} 5' in lines
    assert f"{metrics.LAG_NAME}_count 5" in lines
    assert f"{metrics.LAG_NAME}_sum 684.5" in lines
    assert f"{metrics.LAG_LATE_NAME} 2" in lines


def test_the_bound_is_seconds_and_a_bucket_of_the_histogram() -> None:
    """The rule's bound: a merge follows its last condition within seconds, never minutes."""
    assert metrics.LAG_BOUND_S == 30.0
    assert metrics.LAG_BOUND_S in metrics.LAG_BUCKETS
