"""U-HUB-cistart (timing, ADR-1191): every route of the starts of heavy checks answers each call within 100 ms in the
hub's process, on a real PostgreSQL, at a volume far above the real one, and so does every statement under it.

The estate is the core pull requests' timing seed (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50
repositories with 1,000 pull requests each and their task links), the measured pull request `REPO#NUMBER` of it open
at `HEAD` with a defect-free Review 1 of that head and linked to the scene's task, and `hub.ci_start` with:

- `HISTORY` ended starts of the scene's workgroup spread over 1,000 pull requests, and `MINE` of the measured one (the
  hub keeps every start, E-66), so the person's read takes the newest `store.SHOWN` of many;
- `EXPIRED` starts of the organization no controller ended (open, older than `store.OPEN_FOR_S`), which the device's
  read must pass over by its index, and `OPEN` recent open starts of other pull requests, more than
  `store.DEVICE_SHOWN`, so the device's read is cut;
- `OTHERS` ended starts of other organizations.

Measured, `CALLS` calls each, by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`,
`Bench`, ADR-1191 section 2), every one below 100 ms (section 1); each call starts from its path's state, set through
the owner's connection before the call and outside the timer (`Bench.resets`):

- `POST /v1/workgroups/{wg}/ci-starts`: a new start stored (the head's earlier start ended by the reset), and the
  `duplicate` refusal with its audit row in a transaction of its own;
- `GET /v1/workgroups/{wg}/ci-starts`: the newest starts of the measured pull request (`cut`);
- `GET /v1/device/ci-starts`: the oldest open starts of the device's organization (`cut`);
- `POST /v1/device/ci-starts/{start}`: the first end (`taken`) and the same end again (the lost answer).

The plans of the statements on the hub's own table are asserted to read by its indexes, never by a sequential scan."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.cistart import store
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, SEEDED_PULLS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED
from tests.platform.hub.quiet import quiet

REPO, NUMBER = "dfxswiss/repo-25", 501
HEAD = "c" * 40
HISTORY, MINE, EXPIRED, OPEN, OTHERS = 300_000, 5_000, 50_000, 150, 200_000
VOLUME = """
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at,
  ended_at, device_id)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 1 + n %% 1000, lpad(to_hex(n), 40, '0'), ARRAY['e2e'], %(user)s,
  'taken', NULL, %(now)s - interval '2 hours' - n * interval '1 second', %(now)s - interval '2 hours',
  gen_random_uuid() FROM generate_series(1, %(history)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at,
  ended_at, device_id)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, %(number)s, lpad(to_hex(n), 40, '0'), ARRAY['e2e'], %(user)s,
  'refused', 'unknown_check', %(now)s - interval '3 hours' - n * interval '1 second', %(now)s - interval '3 hours',
  gen_random_uuid() FROM generate_series(1, %(mine)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 2000 + n, lpad(to_hex(n), 40, '0'), ARRAY[]::text[], %(user)s,
  'open', %(now)s - interval '2 hours' - n * interval '1 second' FROM generate_series(1, %(expired)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 60000 + n, lpad(to_hex(n), 40, '0'), ARRAY[]::text[], %(user)s,
  'open', %(now)s - n * interval '1 second' FROM generate_series(1, %(open)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at,
  ended_at, device_id)
SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), %(repo)s, 1 + n %% 1000, lpad(to_hex(n), 40, '0'),
  ARRAY['e2e'], gen_random_uuid(), 'taken', NULL, %(now)s - n * interval '1 second', %(now)s, gen_random_uuid()
  FROM generate_series(1, %(others)s) n;
ANALYZE hub.ci_start
"""
SEEDED = (*SEEDED_PULLS, "hub.ci_start")
"""The tables `prepare` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume, make the measured pull request and put the timer around the app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, wg, now = str(scene_.org), str(scene_.wg), hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": org, "user": scene_.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    task, _session = checkpoints.outbox.session()
    where = (
        "org_id = %(org)s AND number = %(number)s"
        " AND repo_id = (SELECT id FROM hub.core_repo WHERE org_id = %(org)s AND full_name = %(repo)s)"
    )
    values = {"org": org, "number": NUMBER, "repo": REPO, "task": task, "head": HEAD, "now": now}
    owner.execute(
        "UPDATE hub.core_pull SET state = 'open', head_sha = %(head)s, review1_count = 1, review1_result = 'no_defect',"
        f" review1_head_sha = %(head)s WHERE {where}",
        values,
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) SELECT gen_random_uuid(),"
        f" org_id, repo_id, number, %(task)s, 'title', %(now)s FROM hub.core_pull WHERE {where}",
        values,
    )
    seeded = {"org": org, "wg": wg, "repo": REPO, "number": NUMBER, "user": scene_.writer.id, "now": now} | {
        "history": HISTORY,
        "mine": MINE,
        "expired": EXPIRED,
        "open": OPEN,
        "others": OTHERS,
    }
    for statement in VOLUME.split(";"):
        owner.execute(statement, seeded)
    writer, reader, device = scene_.writer.browser, scene_.reader.browser, checkpoints.client()
    path = f"/v1/workgroups/{wg}/ci-starts"
    body = {"repo": REPO, "number": NUMBER, "head_sha": HEAD, "checks": ["e2e"]}
    hub.clock.advance(1)
    made = ok(writer.post(path, json=body))
    end = f"/v1/device/ci-starts/{made['id']}"
    device_id = checkpoints.outbox.device.id

    def create() -> Any:
        hub.clock.advance(1)  # no two signed requests carry the same time
        assert ok(writer.post(path, json=body))["state"] == "open"

    def duplicate() -> Any:
        hub.clock.advance(1)
        refused = writer.post(path, json=body, extensions=NOT_CONTRACT)
        assert refused.status_code == 409, refused.text

    def listed() -> Any:
        hub.clock.advance(1)
        page = ok(reader.get(path, params={"repo": REPO, "number": str(NUMBER)}, extensions=NOT_CONTRACT))
        assert (len(page["starts"]), page["cut"]) == (store.SHOWN, True)

    def device_open() -> Any:
        hub.clock.advance(1)
        page = ok(device.get("/v1/device/ci-starts", extensions=NOT_CONTRACT))
        assert (len(page["starts"]), page["cut"]) == (store.DEVICE_SHOWN, True)

    def taken() -> Any:
        hub.clock.advance(1)
        answer = device.post(end, json={"outcome": "taken", "reason": None}, extensions=NOT_CONTRACT)
        assert ok(answer) == {"state": "taken"}

    def ended_open() -> None:
        """Every start of the measured head ended, so a new one may be asked (owner's connection, outside the
        timer)."""
        owner.execute(
            "UPDATE hub.ci_start SET state = 'taken', ended_at = %s, device_id = %s"
            " WHERE org_id = %s AND repo = %s AND number = %s AND state = 'open'",
            (hub.clock(), device_id, org, REPO, NUMBER),
        )

    def opened() -> None:
        """The measured start open again, as asked a moment ago."""
        ended_open()
        owner.execute(
            "UPDATE hub.ci_start SET state = 'open', ended_at = NULL, device_id = NULL, created_at = %s WHERE id = %s",
            (hub.clock(), made["id"]),
        )

    def taken_before() -> None:
        """The measured start taken by the scene's device a moment ago (the lost answer)."""
        opened()
        owner.execute(
            "UPDATE hub.ci_start SET state = 'taken', ended_at = %s, device_id = %s WHERE id = %s",
            (hub.clock(), device_id, made["id"]),
        )

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)
    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "POST /v1/workgroups/{wg}/ci-starts (stored)": (create, ended_open),
        "POST /v1/workgroups/{wg}/ci-starts (duplicate)": (duplicate, opened),
        "GET /v1/workgroups/{wg}/ci-starts": (listed, lambda: None),
        "GET /v1/device/ci-starts": (device_open, lambda: None),
        "POST /v1/device/ci-starts/{start} (taken)": (taken, opened),
        "POST /v1/device/ci-starts/{start} (repeated)": (taken, taken_before),
    }
    bench.routes = {name: pair[0] for name, pair in routes.items()}
    bench.resets = {name: pair[1] for name, pair in routes.items()}
    return bench


def plans(owner: psycopg.Connection[Any], org: str, wg: str, now: Any) -> dict[str, str]:
    """`EXPLAIN` of the statements on `hub.ci_start` with the routes' parameters."""
    since = now - timedelta(seconds=store.OPEN_FOR_S)
    found = {
        "OPEN_HEAD": owner.execute("EXPLAIN " + store.OPEN_HEAD, (org, REPO, NUMBER, HEAD, since)).fetchall(),
        "OF_PULL": owner.execute("EXPLAIN " + store.OF_PULL, (wg, REPO, NUMBER, store.SHOWN + 1)).fetchall(),
        "OPEN_OF_ORGS": owner.execute(
            "EXPLAIN " + store.OPEN_OF_ORGS, ([org], since, store.DEVICE_SHOWN + 1)
        ).fetchall(),
    }
    return {name: "\n".join(str(row[0]) for row in rows) for name, rows in found.items()}


@pytest.mark.timing
def test_every_route_of_the_starts_stays_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    scene_ = checkpoints.scene
    for name, plan in plans(owner, str(scene_.org), str(scene_.wg), checkpoints.outbox.hub.clock()).items():
        print(f"plan {name}\n{plan}")
        assert "seq scan on ci_start" not in plan.lower(), (name, plan)
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
