"""U-HUB-cistart-records (timing, ADR-1191): the device's two routes of the light checks a Review 1 record starts
outside the core repositories (`GET /v1/device/light-starts`, `POST /v1/device/light-starts/{start}`; switch
`pull_records_all_repositories`, `agent_hub.cistart.records`) and the registration that queues the start answer each
call within 100 ms in the hub's process, on a real PostgreSQL, at a volume far above the real one, and so does every
statement under them.

Volume: `PULLS` rows of `hub.pull_record_pull` of the organization, and `hub.ci_start` with `HISTORY` ended starts of
records of other devices, `MINE` ended ones of the measured device (the hub keeps every start, E-66), `EXPIRED` open
starts of the device older than `store.OPEN_FOR_S`, which its read passes over by `ci_start_open_device`,
`SUPERSEDED` open starts of the device of the last hour whose head is no longer its row's head, which the read passes
over by its join, `OPEN` open starts of current heads of the device, more than `records.DEVICE_SHOWN`, so the read is
cut, `ELSEWHERE` open starts of other devices and `PERSON` starts a person asked of the CI controller.

Measured, `ROUNDS` times each: the clean Review 1 record of the round's head (`POST /v1/device/operations`, which
stores the start in its transaction), the device's read (cut), the first end (`taken`), the same end again (the lost
answer), and the end of the round's start after its head was pushed over (`409 not_the_head`, read by `records.ONE`).
Every request and every statement of those routes must hold the bound, no percentile (ADR-1191 section 2); the test
prints the figures of the hub call inventory. The plans of the device's statements read by indexes, never by a
sequential scan of `hub.ci_start`. Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.cistart import records, store
from agent_hub.http import timing
from agent_hub.operations import limits
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.quiet import quiet

PULLS, HISTORY, MINE, EXPIRED, SUPERSEDED, OPEN, ELSEWHERE, PERSON = (
    20_000,
    300_000,
    50_000,
    50_000,
    2_000,
    150,
    20_000,
    100_000,
)
ROUNDS = 20
BOUND_MS = 100.0
REPO = "example-org/measured"
LIGHT = "/v1/device/light-starts"
CLEAN = [{"class": "hint"}]
"""The findings of a clean Review 1: no merge blocker."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
COLUMNS = (
    "id, org_id, wg_id, repo, number, head_sha, checks, origin, task_id, operation_id, for_device, state, created_at"
)
SEED = f"""
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,
  updated_at)
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), n, lpad(to_hex(n), 40, '0'), %(task)s,
  %(now)s - interval '1 day', %(now)s - interval '1 day', %(now)s - interval '1 day'
FROM generate_series(1, %(pulls)s) n;
INSERT INTO hub.ci_start ({COLUMNS}, ended_at, device_id)
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), 1 + n %% %(pulls)s, lpad(to_hex(n), 40, 'f'), '{{}}',
  'record', %(task)s, gen_random_uuid(), gen_random_uuid(), 'taken', %(now)s - interval '2 hours' - n * interval
  '1 second', %(now)s - interval '2 hours', gen_random_uuid()
FROM generate_series(1, %(history)s) n;
INSERT INTO hub.ci_start ({COLUMNS}, ended_at, device_id)
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), 1 + n %% %(pulls)s, lpad(to_hex(n), 40, 'f'), '{{}}',
  'record', %(task)s, gen_random_uuid(), %(device)s, 'taken', %(now)s - interval '2 hours' - n * interval
  '1 second', %(now)s - interval '2 hours', %(device)s
FROM generate_series(1, %(mine)s) n;
INSERT INTO hub.ci_start ({COLUMNS})
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), 1 + n %% %(pulls)s, lpad(to_hex(1 + n %% %(pulls)s),
  40, '0'), '{{}}', 'record', %(task)s, gen_random_uuid(), %(device)s, 'open', %(now)s - interval '2 hours'
  - n * interval '1 second'
FROM generate_series(1, %(expired)s) n;
INSERT INTO hub.ci_start ({COLUMNS})
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), n, lpad(to_hex(n), 40, 'e'), '{{}}', 'record',
  %(task)s, gen_random_uuid(), %(device)s, 'open', %(now)s - interval '50 minutes' - n * interval '1 second'
FROM generate_series(1, %(superseded)s) n;
INSERT INTO hub.ci_start ({COLUMNS})
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), n, lpad(to_hex(n), 40, '0'), '{{}}', 'record',
  %(task)s, gen_random_uuid(), %(device)s, 'open', %(now)s - interval '10 minutes' - n * interval '1 second'
FROM generate_series(%(superseded)s + 1, %(superseded)s + %(open)s) n;
INSERT INTO hub.ci_start ({COLUMNS})
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), n, lpad(to_hex(n), 40, '0'), '{{}}', 'record',
  %(task)s, gen_random_uuid(), gen_random_uuid(), 'open', %(now)s - n * interval '100 milliseconds'
FROM generate_series(1, %(elsewhere)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at,
  ended_at, device_id)
SELECT {V7}, %(org)s, %(wg)s, 'example-org/repo-' || (n %% 50), 1 + n %% %(pulls)s, lpad(to_hex(n), 40, 'd'),
  ARRAY['e2e'], %(user)s, 'refused', 'unknown_check', %(now)s - n * interval '1 second', %(now)s, gen_random_uuid()
FROM generate_series(1, %(person)s) n
"""
"""The other pull requests outside the core repositories and the starts of every kind (module docstring)."""
SEEDED = ("hub.pull_record_pull", "hub.ci_start")
ROUTES = ("POST /v1/device/operations", f"GET {LIGHT}", f"POST {LIGHT}/{{start}}")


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


def _seed(ops: Ops, owner: psycopg.Connection[Any], task: str) -> None:
    params = {
        "org": ops.desk.org,
        "wg": ops.desk.wg,
        "task": task,
        "now": ops.hub.clock(),
        "device": ops.device.id,
        "user": ops.scene.writer.id,
        "pulls": PULLS,
        "history": HISTORY,
        "mine": MINE,
        "expired": EXPIRED,
        "superseded": SUPERSEDED,
        "open": OPEN,
        "elsewhere": ELSEWHERE,
        "person": PERSON,
    }
    for statement in SEED.split(";"):
        owner.execute(statement, params)
    owner.execute("ANALYZE " + ", ".join(SEEDED))


def _plans(owner: psycopg.Connection[Any], device: str, now: Any) -> dict[str, str]:
    """`EXPLAIN` of the device's statements with the routes' parameters (`EXPLAIN` without `ANALYZE` changes nothing,
    also of the conditional end)."""
    since = now - timedelta(seconds=store.OPEN_FOR_S)
    row = owner.execute("SELECT id FROM hub.ci_start WHERE for_device = %s LIMIT 1", (device,)).fetchone()
    assert row is not None
    start = row[0]
    ended = {"state": "taken", "reason": None, "now": now, "device": device, "start": start, "since": since}
    statements: dict[str, tuple[Any, dict[str, Any]]] = {
        "OPEN": (records.OPEN, {"device": device, "since": since, "limit": records.DEVICE_SHOWN + 1}),
        "END": (records.END, ended),
        "ONE": (records.ONE, {"start": start, "device": device}),
    }
    found = {name: owner.execute("EXPLAIN " + sql, params).fetchall() for name, (sql, params) in statements.items()}
    return {name: "\n".join(str(line[0]) for line in rows) for name, rows in found.items()}


@pytest.mark.timing
def test_every_route_of_the_light_starts_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": 1, "head_sha": _head(ROUNDS + 1)}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    _seed(ops, owner, task)
    quiet(migrated_db, *SEEDED)
    for name, plan in _plans(owner, str(ops.device.id), ops.hub.clock()).items():
        print(f"plan {name}\n{plan}")
        assert "seq scan on ci_start" not in plan.lower(), (name, plan)
    device = ops.fleet.client(ops.device)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {}
    for round_ in range(ROUNDS):
        head = _head(round_)
        ops.hub.clock.advance(1)
        pushed = done(ops, session, "github.push")
        assert involve(ops, session, pushed, "pushed", pull={**pull, "head_sha": head}) == (200, {"replayed": False})
        body = verdict(ops, session, repo=REPO, number=1, head_sha=head, findings=CLEAN)
        registered, ms = _timed(partial(ops.register, body))
        assert told(registered.json()) == ACCEPTED
        took.setdefault("record", []).append(ms)
        start = _started(owner, ops, head)
        ops.hub.clock.advance(1)
        listed, ms = _timed(partial(device.get, LIGHT))
        assert listed.status_code == 200, listed.text
        assert (len(listed.json()["starts"]), listed.json()["cut"]) == (records.DEVICE_SHOWN, True)
        took.setdefault("read", []).append(ms)
        _ends(ops, device, start, took)
        _superseded(ops, owner, device, session, pull, round_, took)
    _report(figures, took)


def _started(owner: psycopg.Connection[Any], ops: Ops, head: str) -> UUID:
    """The start the round's record queued for the device (not measured)."""
    row = owner.execute(
        "SELECT id FROM hub.ci_start WHERE for_device = %s AND head_sha = %s AND state = 'open'",
        (ops.device.id, head),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _ends(ops: Ops, device: Any, start: UUID, took: dict[str, list[float]]) -> None:
    """The first end of the round's start and the same end again (the lost answer)."""
    body = {"outcome": "taken", "reason": None}
    for case in ("taken", "repeated"):
        ops.hub.clock.advance(1)
        answer, ms = _timed(partial(device.post, f"{LIGHT}/{start}", json=body))
        assert (answer.status_code, answer.json()) == (200, {"state": "taken"}), answer.text
        took.setdefault(case, []).append(ms)


def _superseded(
    ops: Ops,
    owner: psycopg.Connection[Any],
    device: Any,
    session: str,
    pull: dict[str, Any],
    round_: int,
    took: dict[str, list[float]],
) -> None:
    """A start of the round's head opened again (not measured), the head pushed over, then its end: `not_the_head`."""
    head = _head(round_)
    owner.execute(
        "UPDATE hub.ci_start SET state = 'open', ended_at = NULL, device_id = NULL WHERE for_device = %s"
        " AND head_sha = %s",
        (ops.device.id, head),
    )
    start = _started(owner, ops, head)
    ops.hub.clock.advance(1)
    pushed = done(ops, session, "github.push")
    moved = {**pull, "head_sha": f"d{round_:039x}"}
    assert involve(ops, session, pushed, "pushed", pull=moved) == (200, {"replayed": False})
    ops.hub.clock.advance(1)
    body = {"outcome": "taken", "reason": None}
    answer, ms = _timed(partial(device.post, f"{LIGHT}/{start}", json=body, extensions=NOT_CONTRACT))
    assert (answer.status_code, answer.json()["detail"]["reason"]) == (409, "not_the_head"), answer.text
    took.setdefault("not_the_head", []).append(ms)


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound."""
    snapshot = figures.snapshot()
    for route in ROUTES:
        statements = [kept for kept in snapshot.statements if kept.owner == route]
        hub = max((found.largest for found in snapshot.routes if f"{found.method} {found.route}" == route), default=0)
        longest = max(statements, key=lambda kept: kept.largest)
        print(
            f"{route}: slowest {hub * 1000:.1f} ms at the hub; {sum(kept.count for kept in statements)} statements,"
            f" the longest {longest.largest * 1000:.1f} ms ({longest.shape.text[:150]!r})"
        )
        assert hub * 1000 <= BOUND_MS, f"{route}: a request took {hub * 1000:.1f} ms at the hub"
        assert longest.largest * 1000 <= BOUND_MS, f"{route}: a statement over {BOUND_MS} ms: {longest}"
    for case, found in took.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} requests, slowest {max(found):.1f} ms, median {median:.1f}")
    assert snapshot.failures == 0
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a request took {slowest:.1f} ms ({took})"
