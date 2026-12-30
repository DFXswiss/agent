"""U-HUB-release (timing, ADR-1821 section 14, ADR-1191): every single request of a runner device about its update and
every call of `agent-hub release update` stays below the maximum on a real PostgreSQL.

Volume, like production's and beyond: the estate of `test_runner_version_timing.py` (300 further online devices of the
workgroup, 100,000 tasks and 520,000 main sessions) and `UPDATES` ended updates of `REQUESTS` other release requests.
Calls (each `CALLS` times after `WARM`): the order of a device with one, the answer for a device without one, each kind
of report - the write log's repeat and one after the time limit included - and the command."""

from __future__ import annotations

import gc
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.release import update
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.canary_support import COMMIT, Release
from tests.platform.hub.release.test_release_canary_timing import CALLS, WARM, _timed
from tests.platform.hub.release.test_release_update import ORDER, REPORT
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, _estate

REQUESTS, UPDATES = 20_000, 240_000
VOLUME = f"""
INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,
  proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)
SELECT {V7}, encode(sha256(convert_to(n::text, 'UTF8')), 'hex'), %(org)s, %(wg)s, 2000 + n %% 500,
  repeat('a', 40), repeat('b', 40), repeat('c', 40), {V7}, n, 'x', 'y', %(now)s, %(now)s, 'void', 'stale_head',
  %(user)s, %(now)s - n * interval '1 second', %(now)s FROM generate_series(1, %(requests)s) n;
INSERT INTO hub.release_update (release_id, device_id, org_id, wg_id, commit_sha, state, runner_sha, ordered_at,
  updated_at)
SELECT r.id, d.id, r.org_id, r.wg_id, repeat('d', 40), 'done', repeat('d', 40), r.created_at, r.created_at
  FROM hub.release_request r CROSS JOIN (SELECT id FROM hub.device ORDER BY (id = %(device)s) DESC, id LIMIT 12) d
  WHERE r.state = 'void';
ANALYZE hub.release_request, hub.release_update
"""


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_every_call_of_an_update_stays_below_the_maximum(  # noqa: PLR0915 - one measurement per call
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    release = Release.approved(checkpoints)
    hub, desk = release.hub, release.desk
    _estate(desk, owner)
    values = {"org": desk.org, "wg": desk.wg, "now": hub.clock(), "user": desk.scene.writer.id}
    values |= {"requests": REQUESTS, "device": release.device.id}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    assert owner.execute("SELECT count(*) FROM hub.release_update").fetchall() == [(UPDATES,)]
    quiet(migrated_db, *SEEDED, "hub.release_request", "hub.release_update")
    release.merge()
    release.close()
    online, device = hub.config.device_online_seconds, UUID(release.device.id)

    def command(connection: Any) -> None:
        with connection.transaction(force_rollback=True):
            assert update.run(connection, device, COMMIT, release.request, now=hub.clock(), online=online).running

    with hub.pool.connection() as connection:
        measured = {"the command, first": _timed(lambda: command(connection))}
        connection.commit()
        with connection.transaction():
            update.run(connection, device, COMMIT, release.request, now=hub.clock(), online=online)
        measured["the command, repeated"] = _timed(lambda: command(connection))

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    mine, other = checkpoints.client(release.device), checkpoints.client(desk.scene.other_device)

    def measure(name: str, call: Callable[[], Any], before: Callable[[], Any] = lambda: None) -> None:
        for count in range(WARM + CALLS):
            before()
            if count == WARM:
                timer.seen.clear()
                gc.collect()
            answer = call()
            assert answer.status_code == 200, answer.text
        assert len(timer.seen) == CALLS
        measured[name] = list(timer.seen)

    def reported(state: str, **more: Any) -> Callable[[], Any]:
        body = {"request": release.request, "state": state, "reason": None, "exit": None, "runner": None, **more}
        return lambda: mine.post(REPORT, json=body)

    def fresh() -> None:
        owner.execute(
            "UPDATE hub.release_update SET state = 'ordered', reason = NULL, exit_status = NULL, runner_sha = NULL"
            " WHERE commit_sha = %s",
            (COMMIT,),
        )

    measure("GET release-update (an order)", lambda: mine.get(ORDER))
    measure("GET release-update (none)", lambda: other.get(ORDER))
    measure("POST report (started)", reported("started"), fresh)
    measure("POST report (repeated)", reported("started"))
    measure("POST report (done)", reported("done", exit=0, runner=COMMIT), fresh)
    measure("POST report (failed)", reported("failed", reason="signature_invalid"), fresh)

    def overdue() -> None:
        fresh()
        late = (hub.clock() - update.START_MAX, COMMIT)
        owner.execute("UPDATE hub.release_update SET ordered_at = %s WHERE commit_sha = %s", late)

    measure("POST report (late)", reported("started"), overdue)
    ended = owner.execute("SELECT state, reason FROM hub.release_update WHERE commit_sha = %s", (COMMIT,)).fetchall()
    assert ended == [("failed", "not_started")]
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in seen if v >= BOUND_SECONDS] for name, seen in measured.items()}
    assert not any(over.values()), {name: seen for name, seen in over.items() if seen}
