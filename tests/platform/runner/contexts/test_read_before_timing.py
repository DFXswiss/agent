"""The question whether a session read a pull request before (`agent_runner.contexts.store.read_before`) stays within
the statement budget of the default maximum at a long history of this device's `runner.operation` (ADR-1191, for every
statement).

Volume: `ROWS` succeeded reads of `SESSIONS` other sessions, each of a task of its own, and `READS` of the measured
one, all of ONE pull request:
half of its rows name the old pull request of the number, half name neither fact (`github.list_commits`). Asked for the
first read of the new one, no row ends the search early, so the statement reads every row of the session; asked for the
old one, a row answers. The test marked `timing` holds the bound in a measuring run of the response times
(`-p response_times_recorder`); the test of every run (ADR-3753) judges the answers on the smaller volume `PLANNED`, no
time."""

from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.http import maximum
from agent_runner.contexts import store

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .kit import ckit
from .test_involvement import BRANCH, REPO, UP

ROWS = 200_000
SESSIONS = 200
READS = 20_000
ROUNDS = 20
PLANNED = {"ROWS": 400, "SESSIONS": 4, "READS": 200, "ROUNDS": 1}
BOUND_MS = maximum.DEFAULT_MS
NEW_ID = 2002
SEED = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), CASE WHEN i <= %(reads)s THEN %(session)s::uuid"
    " ELSE ('01930003-0000-7000-9000-' || lpad(mod(i, %(sessions)s)::text, 12, '0'))::uuid END,"
    " CASE WHEN i <= %(reads)s THEN %(task)s::uuid"
    " ELSE ('01930004-0000-7000-9000-' || lpad(mod(i, %(sessions)s)::text, 12, '0'))::uuid END,"
    " %(wg)s::uuid, %(org)s::uuid,"
    " CASE WHEN mod(i, 2) = 0 THEN 'github.get_pull_request' ELSE 'github.list_commits' END, 'succeeded',"
    " jsonb_build_object('repo', %(repo)s::text, 'number', 544),"
    " CASE WHEN mod(i, 2) = 0 THEN jsonb_build_object('head', jsonb_build_object('ref', %(branch)s::text),"
    " 'head_repo_id', %(head)s::bigint) ELSE '{}'::jsonb END,"
    " %(start)s::timestamptz + make_interval(secs => i * 0.01)"
    " FROM generate_series(1, %(rows)s + %(reads)s) AS i"
)


def _touch(at: datetime, head_id: int) -> store.Touch:
    return store.Touch(
        operation_id="01930007-0000-7000-8000-00000000ffff",
        session_id=session_id(1),
        task_id=TASK,
        wg_id=WG,
        org_id=ORG,
        type="github.get_pull_request",
        params={"repo": REPO, "number": 544},
        result={"head": {"ref": BRANCH}, "head_repo_id": head_id},
        created_at=at,
        attempts=0,
        waits=0,
    )


def _asked(rig: Rig) -> dict[str, list[float]]:
    """The ms of every call for the new pull request and for the old one, each judged by its answer, the first call
    after the seeding included."""
    times: dict[str, list[float]] = {"new": [], "old": []}

    async def body(env: Any) -> None:
        ck = await ckit(env)
        now = ck.contexts.now()
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute(
                SEED,
                {
                    "reads": READS,
                    "rows": ROWS,
                    "sessions": SESSIONS,
                    "session": session_id(1),
                    "task": TASK,
                    "wg": WG,
                    "org": ORG,
                    "repo": REPO,
                    "branch": BRANCH,
                    "head": UP,
                    "start": now - timedelta(seconds=(ROWS + READS) * 0.01 + 60),
                },
            )
            await conn.execute("ANALYZE runner.operation")
        for _round in range(ROUNDS + 1):
            for name, head_id, expected in (("new", NEW_ID, False), ("old", UP, True)):
                async with ck.contexts.sessions.transaction() as conn:
                    began = time.perf_counter()
                    found = await store.read_before(conn, _touch(now, head_id), REPO, 544)
                    times[name].append((time.perf_counter() - began) * 1000)
                assert found is expected, name

    run(rig, body)
    return times


def test_a_long_session_tells_the_first_read_of_a_new_pull_request(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, small in PLANNED.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    _asked(rig)


@pytest.mark.timing
def test_a_long_session_tells_it_within_the_statement_budget(rig: Rig) -> None:
    for name, took in _asked(rig).items():
        print(f"read_before {name}: {READS} reads of the session, first {took[0]:.1f} ms, slowest {max(took):.1f} ms")
        assert max(took) <= BOUND_MS, (name, took)
