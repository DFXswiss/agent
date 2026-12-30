"""U-HUB-release (timing, ADR-1821 section 13, ADR-1191): every single request, command and pass of the canary stays
below the maximum on a real PostgreSQL. `GET .../release-approvals` with `canary` is measured by
`test_release_timing.py`.

Volume, like production's: the estate of `test_runner_version_timing.py` (300 further online devices of the workgroup,
100,000 tasks and 520,000 main sessions), `OPERATIONS` operations and `TRANSITIONS` transitions over `SESSIONS` of its
sessions (as `test_central_transfers_timing.py`: about 115 operations per session), `CANARIES` ended canaries of other
release requests, and `KEYS` sign-in and as many dedicated approval passkeys of other people, beside the scene's canary,
whose release its creator approved with a sign-in passkey. Calls (each `CALLS` times after `WARM`): `POST /v1/tasks`
with `release_request` (a new task each time; the canary before it is taken away outside the timer), the hold of one
placement (`load.held`), the command (`canary.run`, the binding, rolled back each time) and one pass of the job over the
canary at work after its push (`canary.read_heads` with an answer of GitHub from memory, then `canary.settle`)."""

from __future__ import annotations

import dataclasses
import gc
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.release import canary
from agent_hub.scheduler import load
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.canary_support import COMMIT, Release
from tests.platform.hub.release.support import sign_in_key
from tests.platform.hub.scheduler.test_runner_version_timing import RESTING, SEEDED, TASKS, _estate
from tests.platform.hub.scheduler.test_runner_version_timing import SESSIONS as ESTATE

CALLS, WARM = 100, 10
CANARIES, OPERATIONS, TRANSITIONS, SESSIONS = 20_000, 1_000_000, 1_000_000, 8_680
KEYS = 100_000
FILLED = (
    "hub.release_request",
    "hub.release_canary",
    "hub.operation",
    "hub.session_transition",
    "hub.passkey",
    "hub.approval_passkey",
)
VOLUME = f"""
INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,
  proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)
SELECT {V7}, encode(sha256(convert_to(n::text, 'UTF8')), 'hex'), %(org)s, %(wg)s, 2000 + n %% 500,
  repeat('a', 40), repeat('b', 40), repeat('c', 40), {V7}, n, 'x', 'y', %(now)s, %(now)s, 'void', 'stale_head',
  %(user)s, %(now)s - n * interval '1 second', %(now)s FROM generate_series(1, %(canaries)s) n;
INSERT INTO hub.release_canary (task_id, release_id, org_id, wg_id, person_id, state, reason, created_at, updated_at)
SELECT {V7}, r.id, r.org_id, r.wg_id, %(user)s, 'ended', 'release_void', r.created_at, %(now)s
  FROM hub.release_request r WHERE r.state = 'void';
CREATE TEMPORARY TABLE busy AS SELECT row_number() OVER () - 1 AS n, x.* FROM (
  SELECT id, task_id, org_id, wg_id, device_id, owner_id FROM hub.session WHERE state = 'stopped'
  LIMIT %(sessions)s) x;
INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,
  decided_at, finished_at)
SELECT gen_random_uuid(), s.task_id, s.id, s.org_id, s.wg_id, s.device_id, s.owner_id,
  CASE WHEN i / %(sessions)s %% 2 = 0 THEN 'github.commit' ELSE 'github.push' END, 'succeeded', x.at, x.at, x.at
  FROM generate_series(1, %(operations)s) i JOIN busy s ON s.n = i %% %(sessions)s
  CROSS JOIN LATERAL (SELECT %(now)s - make_interval(secs => i) AS at) x;
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, 1000 + i / %(sessions)s, CASE WHEN i / %(sessions)s %% 2 = 0 THEN 'working' ELSE 'idle' END, x.at, x.at
  FROM generate_series(1, %(transitions)s) i JOIN busy s ON s.n = i %% %(sessions)s
  CROSS JOIN LATERAL (SELECT %(now)s - make_interval(secs => i) AS at) x;
INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)
SELECT decode(md5('p' || n), 'hex'), {V7}, '\\x04'::bytea || decode(repeat('ab', 64), 'hex'), %(now)s, %(now)s
  FROM generate_series(1, %(keys)s) n;
INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)
SELECT decode(md5('a' || n), 'hex'), {V7}, '\\x04'::bytea || decode(repeat('cd', 64), 'hex'), 0, %(now)s
  FROM generate_series(1, %(keys)s) n;
ANALYZE hub.release_request, hub.release_canary, hub.operation, hub.session_transition, hub.passkey,
  hub.approval_passkey
"""


def _timed(call: Callable[[], object]) -> list[float]:
    """The durations of `CALLS` calls after `WARM` not counted and a collection of the garbage left before."""
    for _ in range(WARM):
        call()
    gc.collect()
    found = []
    for _ in range(CALLS):
        started = time.perf_counter()
        call()
        found.append(time.perf_counter() - started)
    return found


def _volume(desk: Any, owner: psycopg.Connection[Any]) -> None:
    """Fill the volume of the module docstring and hold its rows to it, so the measured calls meet it."""
    _estate(desk, owner)
    values = {"org": desk.org, "wg": desk.wg, "now": desk.hub.clock(), "user": desk.scene.writer.id}
    values |= {"canaries": CANARIES, "operations": OPERATIONS, "transitions": TRANSITIONS, "sessions": SESSIONS}
    values |= {"keys": KEYS}
    for statement in VOLUME.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    least = {"task": TASKS, "session": ESTATE + RESTING, "operation": OPERATIONS, "session_transition": TRANSITIONS}
    for table, rows in (least | {"release_canary": CANARIES}).items():
        [(stored, size)] = owner.execute(
            f"SELECT count(*), pg_total_relation_size('hub.{table}') FROM hub.{table}"
        ).fetchall()
        print(f"volume hub.{table}: {stored} rows, {size // 2**20} MiB")
        assert stored >= rows, table


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_every_call_of_the_canary_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    release = Release.approved(checkpoints, sign_in_key)
    hub, desk = release.hub, release.desk
    _volume(desk, owner)
    quiet(migrated_db, *SEEDED, *FILLED)
    release.merge()

    timer, stack = Timer(hub.app.middleware_stack), hub.app.middleware_stack
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    tasks: list[str] = []
    for count in range(WARM + CALLS):
        owner.execute("DELETE FROM hub.release_canary WHERE state = 'waiting'")
        tasks.append(new_id())
        body = dataclasses.replace(release, task=tasks[-1]).body()
        ok(desk.scene.writer.browser.post("/v1/tasks", json=body))
        if count == WARM - 1:
            timer.seen.clear()
            gc.collect()
    measured = {"POST tasks (canary)": list(timer.seen)}
    assert len(timer.seen) == CALLS
    monkeypatch.setattr(hub.app, "middleware_stack", stack)

    owner.execute("DELETE FROM hub.release_canary WHERE state = 'waiting'")
    # the measured tasks are no canaries any more and would be placed before the scene's
    ended = "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = ANY(%s::uuid[])"
    owner.execute(ended, (hub.clock(), tasks))
    release.create()
    release.settle()
    release.close()
    online = hub.config.device_online_seconds

    def bind(connection: Any) -> None:
        with connection.transaction(force_rollback=True):
            device, now = UUID(release.device.id), hub.clock()
            assert canary.run(connection, device, COMMIT, release.request, now=now, online=online).running

    with hub.pool.connection() as connection:
        found = load.candidates(connection, UUID(str(desk.wg)), hub.clock(), online)
        measured["the hold"] = _timed(lambda: load.held(connection, found, release.task, hub.clock(), online))
        connection.commit()
        measured["the command"] = _timed(lambda: bind(connection))

    assert release.bind().running
    assert release.place() == release.device.id
    desk.walk(release.session, "prompt_delivering", "working")
    release.did("github.commit", "github.push")
    measured["one pass of the job"] = _timed(release.settle)
    assert release.stored() == ("waiting", None)
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in seen if v >= BOUND_SECONDS] for name, seen in measured.items()}
    assert not any(over.values()), {name: seen for name, seen in over.items() if seen}
