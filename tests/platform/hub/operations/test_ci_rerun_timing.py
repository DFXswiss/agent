"""`POST /v1/device/operations` with a `ci.rerun` answers within the maximum on every single request (ADR-1191 section
6; ADR-889, addendum of 2026-12-29).

The registration stores the start of a session's rerun or refuses it (`agent_hub.cistart.operations`): the pull
request's facts, the ends of the named checks on its head (`store.ENDED`), the open reruns of the head, the insert and
its audit row. The scene is that of the H3f timing test (`test_review_records_timing._seed`), and each measured head
bears `CHECKS` ended checks, all of them named, the most one rerun takes.

Measured, `ROUNDS` times, each on a new head: an accepted rerun, its repetition, a second one of the same checks
(`duplicate`) and one of a check that never ran (`not_ended`). Every request and every statement of the route must hold
the bound, no percentile and no second round (ADR-1191 section 2). Marked `timing`: it runs only in a measuring run
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.cistart import operations as ci_operations
from agent_hub.cistart.models import CHECKS_MAX
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_ci_rerun import ended
from tests.platform.hub.operations.test_review_records import REPO
from tests.platform.hub.operations.test_review_records_timing import ROUTE, SEEDED, _head, _report, _round, _seed
from tests.platform.hub.quiet import quiet

ROUNDS = 20
CHECKS = [f"check-{number}" for number in range(CHECKS_MAX)]
CASES = ("accepted", "accepted repeated", "duplicate", "not_ended")


@pytest.mark.timing
def test_every_registration_of_a_rerun_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    repo = _seed(owner, ops, task)
    quiet(migrated_db, *SEEDED)
    # the warm-up, not measured
    _head_with_checks(owner, ops, repo, ROUNDS + 1)
    _measured_round(ops, session, ROUNDS + 1)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        _head_with_checks(owner, ops, repo, round_)
        for case, ms in _measured_round(ops, session, round_).items():
            took[case].append(ms)
    # one start per round and the warm-up's
    assert owner.execute("SELECT count(*) FROM hub.ci_start WHERE rerun").fetchone() == (ROUNDS + 1,)
    print(f"{ROUTE}: ci.rerun, {ROUNDS} rounds")
    _report(figures, took)


def _head_with_checks(owner: psycopg.Connection[Any], ops: Ops, repo: Any, round_: int) -> None:
    _round(owner, ops, repo, round_)
    for check in CHECKS:
        ended(ops, str(repo), f"agent/{check}", "failure", head=_head(round_))


def _measured_round(ops: Ops, session: str, round_: int) -> dict[str, float]:
    """The cases of one round (`CASES`, module docstring), in their order, each with its time in ms."""

    def body(*checks: str) -> dict[str, Any]:
        asked = {"repo": REPO, "number": 7, "head_sha": _head(round_), "checks": list(checks)}
        return ops.request(session, ci_operations.TYPE) | {ci_operations.FIELD: asked}

    first = body(*CHECKS)
    cases = (
        ("accepted", first, None),
        ("accepted repeated", first, None),
        ("duplicate", body(*CHECKS), "duplicate"),
        ("not_ended", body("never-ran"), "not_ended"),
    )
    took: dict[str, float] = {}
    for case, asked, reason in cases:
        start = time.perf_counter()
        response = ops.register(asked)
        took[case] = (time.perf_counter() - start) * 1000
        assert response.status_code == 200, response.text
        assert response.json()[ci_operations.ANSWER].get("reason") == reason, case
    return took
