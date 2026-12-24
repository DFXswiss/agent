"""Check H3e of a Ready outside the core repositories answers within 100 ms at a production-like volume (the owner's
rule for every Agent API endpoint, ADR-1191 section 6; switch `pull_records_all_repositories`,
`agent_hub.records.outside_ready`), measured at the hub (`agent_hub.http.timing`) and from the client's call to its
answer.

Volume: the one of `test_outside_timing` - `PULLS` rows of `hub.pull_record_pull` of the organization, each with
`RECORDS` review records at earlier heads, and `BUSY` earlier records of the measured pull request.

Measured, `ROUNDS` times each, after a push of the round's head and its clean Review 1 and Review 2 records (not
measured): the Ready the records allow (`POST /v1/device/operations`, accepted for the device), its repetition (the
replay, which answers the writer from the decision's audit row, `register.REPLAY_AUDIT`) and a Ready of an earlier head
(refused `stale_head`). Every request and every
statement of the route must hold the bound, no percentile (ADR-1191 section 2); the decision reads the row and its two
review records in one statement (`outside_ready.READY`), which the test finds among the route's statements. The test
prints the figures of the hub call inventory. Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.operations import limits
from agent_hub.records import outside, outside_ready
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.quiet import quiet
from tests.platform.hub.records.test_outside_timing import (
    BOUND_MS,
    BUSY,
    BUSY_RECORDS,
    PULLS,
    RECORDS,
    REPO,
    SEED,
    SEEDED,
    TODOS,
)

ROUNDS = 20
ROUTE = "POST /v1/device/operations"
TYPE = "github.update_pull_request"
CLEAN = {"open": True, "checks": "success", "mergeable": True, "draft_events": [], "auto_ready": False}


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def _head(round_: int) -> str:
    return f"c{round_:039x}"


def _timed[T](call: Callable[[], T]) -> tuple[T, float]:
    """The answer of `call` and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = call()
    return response, (time.perf_counter() - start) * 1000


def _target(head: str) -> dict[str, Any]:
    return {
        "wanted": True,
        "repo": REPO,
        "number": 1,
        "head_sha": head,
        "pull": {"epoch": 1, "tag": tag("measured-1")},
        "outside": CLEAN,
    }


@pytest.mark.timing
def test_a_ready_outside_the_core_repositories_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": 1, "head_sha": _head(ROUNDS + 1)}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "task": task, "now": ops.hub.clock(), "todos": TODOS}
    for statement in SEED.split(";"):
        owner.execute(statement, {**params, "pulls": PULLS, "records": RECORDS, "start": 0})
    owner.execute(BUSY_RECORDS, {**params, "busy": BUSY, "repo": REPO})
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    quiet(migrated_db, *SEEDED)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {}
    earlier = _head(ROUNDS + 1)
    for round_ in range(ROUNDS):
        ops.hub.clock.advance(1)
        head = _head(round_)
        pushed = done(ops, session, "github.push")
        assert involve(ops, session, pushed, "pushed", pull={**pull, "head_sha": head}) == (200, {"replayed": False})
        for run in (1, 2):
            body = verdict(ops, session, repo=REPO, number=1, head_sha=head, run=run, findings=[])
            assert told(ops.register(body).json()) == ACCEPTED
        request = ops.request(session, TYPE, ready_target=_target(head))
        accepted, ms = _timed(partial(ops.register, request))
        assert accepted.json() == {
            "state": "accepted",
            "ready_target": {"accepted": True, "writer": "device", "head_sha": head},
        }
        took.setdefault("accepted", []).append(ms)
        again, ms = _timed(partial(ops.register, request))
        assert again.json()["replayed"] is True
        assert again.json()["ready_target"]["writer"] == "device"
        took.setdefault("repetition", []).append(ms)
        stale, ms = _timed(partial(ops.register, ops.request(session, TYPE, ready_target=_target(earlier))))
        assert stale.json()["ready_target"] == {"refused": "stale_head"}
        took.setdefault("stale head", []).append(ms)
        earlier = head
    _reads_the_records(figures)
    _report(figures, took)


def _reads_the_records(figures: timing.Timings) -> None:
    """The decision reads the organization's list (`outside.LISTED`) and the row with its review records
    (`outside_ready.READY`), compared by the hub's shape digest of each statement (`timing.shape_of`)."""
    digests = {kept.shape.digest for kept in figures.snapshot().statements if kept.owner == ROUTE}
    assert timing.shape_of(outside_ready.READY).digest in digests, digests
    assert timing.shape_of(outside.LISTED).digest in digests, digests


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound."""
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
    hub = max((found.largest for found in snapshot.routes if f"{found.method} {found.route}" == ROUTE), default=0)
    longest = max(statements, key=lambda kept: kept.largest)
    print(
        f"{ROUTE}: slowest {hub * 1000:.1f} ms at the hub; {sum(kept.count for kept in statements)} statements,"
        f" the longest {longest.largest * 1000:.1f} ms ({longest.shape.text[:150]!r})"
    )
    assert hub * 1000 <= BOUND_MS, f"{ROUTE}: a request took {hub * 1000:.1f} ms at the hub"
    assert longest.largest * 1000 <= BOUND_MS, f"{ROUTE}: a statement over {BOUND_MS} ms: {longest}"
    for case, found in took.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} requests, slowest {max(found):.1f} ms, median {median:.1f}")
    assert snapshot.failures == 0
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a request took {slowest:.1f} ms ({took})"
