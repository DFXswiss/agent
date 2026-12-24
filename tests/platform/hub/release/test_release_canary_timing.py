"""U-HUB-release (timing, ADR-1821 section 13, ADR-1191): every single request, command and pass of the canary stays
below 100 ms on a real PostgreSQL. `GET .../release-approvals` with `canary` is measured by `test_release_timing.py`.

Volume: `CANARIES` ended canaries of other release requests and `OPERATIONS` operations of other sessions, beside the
scene's canary. Calls (each `CALLS` times after `WARM`): `POST /v1/tasks` with `release_request` (a new task each time;
the canary before it is taken away outside the timer), the hold of one placement (`load.held`), the command
(`canary.run`, the binding, rolled back each time) and one pass of the job over the canary at work after its push
(`canary.read_heads` with an answer of GitHub from memory, then `canary.settle`)."""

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

CALLS, WARM = 100, 10
CANARIES, OPERATIONS = 20_000, 100_000
VOLUME = f"""
INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,
  proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)
SELECT {V7}, encode(sha256(convert_to(n::text, 'UTF8')), 'hex'), %(org)s, %(wg)s, 2000 + n %% 500,
  repeat('a', 40), repeat('b', 40), repeat('c', 40), {V7}, n, 'x', 'y', %(now)s, %(now)s, 'void', 'stale_head',
  %(user)s, %(now)s - n * interval '1 second', %(now)s FROM generate_series(1, %(canaries)s) n;
INSERT INTO hub.release_canary (task_id, release_id, org_id, wg_id, person_id, state, reason, created_at, updated_at)
SELECT {V7}, r.id, r.org_id, r.wg_id, %(user)s, 'ended', 'release_void', r.created_at, %(now)s
  FROM hub.release_request r WHERE r.state = 'void';
INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,
  decided_at)
SELECT md5('op-' || n)::uuid, md5('task-' || n %% 2000)::uuid, md5('session-' || n %% 2000)::uuid, %(org)s, %(wg)s,
  %(device)s, %(user)s, CASE WHEN n %% 2 = 0 THEN 'github.commit' ELSE 'github.push' END, 'succeeded',
  %(now)s - make_interval(secs => n), %(now)s - make_interval(secs => n) FROM generate_series(1, %(operations)s) n;
ANALYZE hub.release_request, hub.release_canary, hub.operation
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


@pytest.mark.timing
def test_every_call_of_the_canary_stays_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    release = Release.approved(checkpoints)
    hub, desk = release.hub, release.desk
    values = {"org": desk.org, "wg": desk.wg, "now": hub.clock(), "user": desk.scene.writer.id}
    values |= {"device": release.device.id, "canaries": CANARIES, "operations": OPERATIONS}
    for statement in VOLUME.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, "hub.release_request", "hub.release_canary", "hub.operation")
    release.merge()

    timer, stack = Timer(hub.app.middleware_stack), hub.app.middleware_stack
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    for count in range(WARM + CALLS):
        owner.execute("DELETE FROM hub.release_canary WHERE state = 'waiting'")
        body = dataclasses.replace(release, task=new_id()).body()
        ok(desk.scene.writer.browser.post("/v1/tasks", json=body))
        if count == WARM - 1:
            timer.seen.clear()
            gc.collect()
    measured = {"POST tasks (canary)": list(timer.seen)}
    assert len(timer.seen) == CALLS
    monkeypatch.setattr(hub.app, "middleware_stack", stack)

    owner.execute("DELETE FROM hub.release_canary WHERE state = 'waiting'")
    release.create()
    release.settle()
    release.close()
    config = hub.config
    online = config.device_online_seconds

    def bind(connection: Any) -> None:
        with connection.transaction(force_rollback=True):
            found = canary.run(
                connection,
                UUID(release.device.id),
                COMMIT,
                release.request,
                now=hub.clock(),
                online=online,
                switches=config.features,
            )
            assert found.running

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
