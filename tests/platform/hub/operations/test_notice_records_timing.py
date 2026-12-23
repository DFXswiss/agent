"""Check H3h of `POST /v1/device/operations` answers within 100 ms at a production-like volume (the owner's rule for
every Agent API endpoint, ADR-1191 section 6; docs/platform/pull-request-records.md, "Closing and notice records").

The registration of a `github.update_issue` or `github.update_pull_request` with `notice_record` adds the statements of
check H3h (`agent_hub.operations.notice_records`): the repository by its name (`review_records.REPO`), the pull
request's row held with the link of the session's task (`review_records.PULL_HELD`), and for an accepted one the record
(`agent_hub.records.hub_records.INSERT`, by the pull request's key and the task's primary key). A repetition answers
what its registration decided, read with the audit row the repetition reads anyway. One state of the switches is
measured (the test hub's own, every feature on): `records_decide` changes nothing of H3h.

The volume is that of the H3f timing test (`test_review_records_timing._seed`): `REPOS` coordinated core repositories
of `PULLS` pull requests, each with links and review records of several heads, and the measured pull request with
`BUSY_HEADS` earlier heads and `BUSY_LINKS` links of other tasks; besides, `NOTICES` notice records of the measured
pull request.

Measured, `ROUNDS` times, each on a new head: an accepted close, its repetition, an accepted person-wait, a notice of a
pull request the hub keeps no row of (`not_kept`, accepted without a record) and one without what it records
(`notice_facts`, refused) - every single request through the hub app and at the hub (`agent_hub.http.timing`): every
request and every statement of the route must hold the bound, no percentile and no second round (ADR-1191 section 2).
The test prints the figures of the hub call inventory. Marked `timing`: CI runs it without coverage tracing
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_notice_records import ACCEPTED, CLOSE, WAIT, told, update
from tests.platform.hub.operations.test_review_records_timing import BUSY_HEADS, ROUTE, SEEDED, _report, _round, _seed
from tests.platform.hub.quiet import quiet

ROUNDS = 20
NOTICES = 2000
NOTICE_HISTORY = """
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, codes)
SELECT overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid, %(org)s, %(wg)s, %(repo)s, 7, 'notice',
  lpad(to_hex(n %% 300), 40, '0'), NULL, %(task)s, %(now)s - make_interval(secs => n), ARRAY['told']
FROM generate_series(1, %(notices)s) n
"""
"""The hub's notices of the measured pull request at its earlier heads."""
CASES = ("accepted", "accepted repeated", "waits_for", "not_kept", "notice_facts")


@pytest.mark.timing
def test_every_registration_of_a_notice_record_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    repo = _seed(owner, ops, task)
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "now": ops.hub.clock(), "repo": repo, "task": task}
    owner.execute(NOTICE_HISTORY, {**params, "notices": NOTICES})
    owner.execute("ANALYZE hub.pull_record")
    quiet(migrated_db, *SEEDED)
    # the warm-up, not measured
    _round(owner, ops, repo, ROUNDS + 1)
    assert told(ops.register(update(ops, session)).json()) == ACCEPTED
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        _round(owner, ops, repo, round_)
        for case, ms in _measured_round(ops, session).items():
            took[case].append(ms)
    stored = owner.execute(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 AND session_id IS NOT NULL"
        " AND kind = 'notice'",
        (repo,),
    ).fetchone()
    # two records per round (the close and the person-wait) and the warm-up's
    assert stored == (2 * ROUNDS + 1,)
    print(f"{ROUTE}: {NOTICES} notices and {BUSY_HEADS} earlier heads of the measured pull request")
    _report(figures, took)


def _measured_round(ops: Ops, session: str) -> dict[str, float]:
    """The cases of one round (`CASES`, module docstring), in their order, each with its time in ms."""
    close = update(ops, session)
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("accepted", close, ACCEPTED),
        ("accepted repeated", close, (*ACCEPTED[:3], True)),
        ("waits_for", update(ops, session, WAIT, closes=False, waits_for="owner-login"), ACCEPTED),
        ("not_kept", update(ops, session, CLOSE, number=8), ("accepted", None, {"refused": "not_kept"}, False)),
        (
            "notice_facts",
            update(ops, session, WAIT, closes=False),
            ("rejected", "params_invalid", {"refused": "notice_facts"}, False),
        ),
    ]
    took: dict[str, float] = {}
    for case, body, expected in cases:
        answer, ms = _timed(ops, body)
        assert answer == expected, case
        took[case] = ms
    return took


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    """What H3h decided of one registration (`told`) and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took
