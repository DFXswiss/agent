"""U-HUB-guestlink (timing, ML-06 first part, rule E-87, ADR-1191): the four routes of the guest's own link answer each
call within 100 ms in the hub's process, on a real PostgreSQL, at the volume below, and so does each of their
statements.

Volume (`seed`), the rows a long use of a fleet leaves, since the hub never deletes one (E-66): `DEVICES` further
platform devices and `LINKS` enrolled and heard links over every device, `OWN_LINKS` of them of the measured device, all
older than `store.RECENT`; and `store.LINKS_MAX` recent links of the measured device, so its read answers the largest
list.

Calls, each measured by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`, ADR-1191
section 2), `CALLS` after `WARM` (the launcher's figures, `tests/platform/hub/launcher/timing.py`): `GET` of the
measured device with the largest answer; `POST /v1/device/guest-links` of the other device (its clock moved on before
each call, so its recent links stay below the bound); the guest's enrollment with a new code each time; and its report
with the next number each time. Statements, each on a new connection (`timing.statement_figures`): the recent count,
the insert, the enrollment, the key, the report, the read, and the one statement of the section `guest_links` of
`GET /v1/device/state` (`launcher.orders._PLATFORM`, the device's kind among the `DEVICES` seeded platform devices). The
whole request `GET /v1/device/state` is not timed here: it is the open violation V1 of the hub call inventory, and this
test shows only the figure of the statement the section adds to it.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.guestlink import store
from agent_hub.guestlink.models import LinkRequest
from agent_hub.http import limits
from agent_hub.launcher import orders
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.guestlink.support import ENROLL, HEALTH, LINKS, Bench, Guest
from tests.platform.hub.launcher import timing
from tests.platform.hub.quiet import quiet

DEVICES = 200
LINKS_SEEDED, OWN_LINKS = 1_000_000, 20_000
SEEDED = ("hub.guest_link", "hub.device", "hub.principal")
SEED = """
INSERT INTO hub.principal (id, kind, created_at)
SELECT gen_random_uuid(), 'device', %(now)s FROM generate_series(1, %(devices)s);
INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity, updated_at)
SELECT p.id, 'platform', decode(repeat('01', 32), 'hex'), decode(repeat('02', 32), 'hex'), 'active', %(now)s, '0.1.0',
  'macos', 'arm64', '{}'::jsonb, %(now)s
FROM hub.principal p WHERE p.kind = 'device' AND NOT EXISTS (SELECT 1 FROM hub.device d WHERE d.id = p.id);
INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, public_key, created_at,
  enrolled_at, seen_at, seq, heard_at, uptime_s, jobs_running, helper_ok)
SELECT gen_random_uuid(), CASE WHEN n <= %(own)s THEN %(device)s::uuid ELSE d.a[1 + n %% cardinality(d.a)] END, 'work',
  'wvm-' || lpad(to_hex(n), 8, '0'), sha256(int8send(n::bigint)),
  %(old)s - n * interval '1 second' + interval '10 minutes',
  decode(repeat('03', 32), 'hex'), %(old)s - n * interval '1 second', %(old)s - n * interval '1 second',
  %(old)s - n * interval '1 second', 1, %(old)s - n * interval '1 second', 100, 0, true
FROM (SELECT array_agg(id) AS a FROM hub.device WHERE kind = 'platform' AND id <> %(device)s) d,
  generate_series(1, %(links)s) n;
INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, public_key, created_at,
  enrolled_at, seen_at, seq, heard_at, uptime_s, jobs_running, helper_ok)
SELECT gen_random_uuid(), %(device)s::uuid, 'work', 'wvm-f' || lpad(to_hex(n), 7, '0'),
  sha256(int8send(-n::bigint)), %(now)s + interval '10 minutes', decode(repeat('04', 32), 'hex'),
  %(now)s - n * interval '1 second', %(now)s - n * interval '1 second', %(now)s - n * interval '1 second', 1,
  %(now)s - n * interval '1 second', 100, 0, true
FROM generate_series(1, %(recent)s) n
"""


def seed(owner: psycopg.Connection[Any], device: str, now: datetime) -> None:
    values = {
        "now": now,
        "old": now - timedelta(days=1),
        "device": device,
        "devices": DEVICES,
        "links": LINKS_SEEDED,
        "own": OWN_LINKS,
        "recent": store.LINKS_MAX - 1,
    }
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values)


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


class Run:
    """The seeded hub with the timer in place."""

    def __init__(self, bench: Bench) -> None:
        self.bench, self.hub = bench, bench.hub
        self.timer = Timer(bench.hub.app.middleware_stack)
        bench.hub.app.middleware_stack = self.timer

    def measure(self, call: Any, reset: Any = lambda: None) -> list[float]:
        for _ in range(timing.WARM):
            reset()
            call()
        found = []
        for _ in range(timing.CALLS):
            reset()
            before = len(self.timer.seen)
            call()
            assert len(self.timer.seen) == before + 1
            found.append(self.timer.seen[-1])
        return found

    def calls(self) -> dict[str, list[float]]:
        bench = self.bench
        found: dict[str, list[float]] = {}
        guest = bench.enrolled()  # the measured device's newest link: its read answers LINKS_MAX links
        found["GET links (largest answer)"] = self.measure(lambda: _ok(bench.client.get(LINKS)))
        vm = iter(f"wvm-e{index:07x}" for index in range(10**6))
        found["POST guest-links"] = self.measure(
            lambda: _ok(bench.other_client.post(LINKS, json={"vm_kind": "work", "vm_id": next(vm)})),
            lambda: self.hub.clock.advance(store.RECENT.total_seconds() / 100),
        )
        fresh: list[Guest] = []

        def new_code() -> None:
            self.hub.clock.advance(store.RECENT.total_seconds() / 100)  # its device's recent links stay below the bound
            with self.hub.pool.connection() as connection, connection.transaction():
                answer = store.issue(
                    connection,
                    uuid.UUID(bench.other.id),
                    LinkRequest(vm_kind="work", vm_id=next(vm)),
                    now=self.hub.clock(),
                    hub="https://agent.example.org",
                )
            fresh.append(Guest(code=answer["code"]))

        found["POST enroll"] = self.measure(
            lambda: _ok(bench.guest_client.post(ENROLL, json=fresh[-1].enroll_body())), new_code
        )
        found["POST health"] = self.measure(
            lambda: _ok(bench.guest_client.post(HEALTH, json=guest.health_body(self.hub)))
        )
        return found

    def statements(self) -> dict[str, list[float]]:
        pool, now = self.hub.pool, self.hub.clock()

        def connect() -> psycopg.Connection[Any]:
            return psycopg.connect(pool.conninfo, **(pool.kwargs or {}))

        device = uuid.UUID(self.bench.device.id)
        [(link,)] = self.bench.rows(
            "SELECT id FROM hub.guest_link WHERE device_id = %s::uuid ORDER BY seen_at DESC LIMIT 1", str(device)
        )
        code = secrets.token_bytes(store.CODE_BYTES)
        return {
            "recent count": timing.statement_figures(connect, store._RECENT_COUNT, (device, now - store.RECENT, 128)),
            "insert": timing.statement_figures(
                connect,
                store._INSERT,
                {
                    "id": uuid.UUID(uuid7()),
                    "device": device,
                    "kind": "work",
                    "vm": "wvm-dddddddd",
                    "hash": hashlib.sha256(code).digest(),
                    "expires": now + store.ENROLL_TTL,
                    "now": now,
                },
            ),
            "enroll": timing.statement_figures(
                connect, store._ENROLL, {"key": bytes(32), "now": now, "hash": hashlib.sha256(b"seeded").digest()}
            ),
            "key": timing.statement_figures(connect, store._KEY, (link,)),
            "report": timing.statement_figures(
                connect,
                store._HEALTH,
                {"seq": 2**40, "now": now, "uptime": 1, "jobs": 0, "helper": True, "id": link},
            ),
            "read": timing.statement_figures(connect, store._STATES, (device, now - store.RECENT, store.LINKS_MAX)),
            # the one statement of the section `guest_links` of `GET /v1/device/state` while the switch is on: the
            # device's kind by its primary key, among the seeded platform devices (`guestlink.device_state`)
            "device state section": timing.statement_figures(connect, orders._PLATFORM, (device,)),
        }


@pytest.mark.timing
def test_every_guest_link_route_and_statement_stays_below_100_ms(
    bench: Bench, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the routes are measured, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    seed(owner, bench.device.id, bench.hub.clock())
    quiet(migrated_db, *SEEDED)
    run = Run(bench)
    calls = run.calls()
    statements = run.statements()
    for line in timing.lines(calls):
        print("ms max/p99/median", line)
    for line in timing.statement_lines(statements):
        print("ms statement", line)
    assert not any(timing.over(calls).values()), {name: found for name, found in timing.over(calls).items() if found}
    slow = {name: found for name, found in timing.over(statements).items() if found}
    assert not slow, slow
