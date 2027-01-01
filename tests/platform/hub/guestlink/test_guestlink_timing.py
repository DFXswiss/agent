"""U-HUB-guestlink (timing, ML-06 first part, rule E-87, ADR-1191): the five routes of the guest's own link answer each
call within the maximum in the hub's process, on a real PostgreSQL, at the volume below, and so does each of their
statements.

Volume (`seed`), the rows a long use of a fleet leaves, since the hub never deletes one (E-66): `DEVICES` further
platform devices and `LINKS` enrolled and heard links over every device, `OWN_LINKS` of them of the measured device, all
older than `store.RECENT`; and `store.LINKS_MAX - 1` recent links of the measured device, and the one the calls make
first, so its read answers the largest list (`store.LINKS_MAX` links, asserted); and `LAPSED` codes of the VM whose
supersession and end are measured that lapsed unused long ago and never ended. Every ID is a UUIDv7.

Calls, each measured by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`, ADR-1191
section 2), `CALLS` after `WARM` (the launcher's figures, `tests/platform/hub/launcher/timing.py`): `GET` of the
measured device with the largest answer; `POST /v1/device/guest-links` of the other device (its clock moved on before
each call, so its recent links stay below the bound); the guest's enrollment with a new code each time; and its report
with the next number each time; and the end of a VM's link with a new link each time. Statements, each on a new
connection (`timing.statement_figures`), measured first, while the measured device's `LINKS_MAX - 1` seeded recent
links are still recent (the calls move the clock on): the code's device and VM, the VM's link lock, the issuance lock,
the recent count, the insert, the enrollment of a real code of the other device that has not signed in (its row found
and updated in every rolled back execution, asserted), the supersession, the end, the key, the report and the read.
The section `guest_links` of `GET /v1/device/state` runs no statement; its share of that request is
`test_guestlink_state_timing.py`.

ML-06 second part: `SESSION_VMS` session VMs in `hub.vm` over every device, half deleted; the calls add a session VM's
link of the other device on a VM placed on it before each call and the read of its session links (`kind=session`), and
the statements the probe of the placement (`store._SESSION_VM`); the recent count and the read take the kind.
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
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.guestlink.support import ENROLL, HEALTH, LINKS, SESSION_VM, Bench, Guest
from tests.platform.hub.launcher import timing
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import V7

END = LINKS + "/end"

DEVICES = 200
LINKS_SEEDED, OWN_LINKS = 1_000_000, 20_000
LAPSED = 100_000
"""Codes of the measured VM (`wvm-f0000001`, the measured device's newest enrolled link) that lapsed unused over many
issuance windows, never ended: the supersession and the end of that VM must not read them (Review 2 of #2235 at
94bde651)."""
SESSION_VMS = 200_000
"""Session VMs over every device, half of them deleted (ML-06 second part): the probe of a session VM's placement
(`store._SESSION_VM`) reads one of them by its primary key."""
SEEDED = ("hub.guest_link", "hub.device", "hub.principal", "hub.vm")
SEED = """
INSERT INTO hub.principal (id, kind, created_at)
SELECT {V7}, 'device', %(now)s FROM generate_series(1, %(devices)s);
INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity, updated_at)
SELECT p.id, 'platform', decode(repeat('01', 32), 'hex'), decode(repeat('02', 32), 'hex'), 'active', %(now)s, '0.1.0',
  'macos', 'arm64', '{}'::jsonb, %(now)s
FROM hub.principal p WHERE p.kind = 'device' AND NOT EXISTS (SELECT 1 FROM hub.device d WHERE d.id = p.id);
INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, public_key, created_at,
  enrolled_at, seen_at, seq, heard_at, uptime_s, jobs_running, helper_ok)
SELECT {V7}, CASE WHEN n <= %(own)s THEN %(device)s::uuid ELSE d.a[1 + n %% cardinality(d.a)] END, 'work',
  'wvm-' || lpad(to_hex(n), 8, '0'), sha256(int8send(n::bigint)),
  %(old)s - n * interval '1 second' + interval '10 minutes',
  decode(repeat('03', 32), 'hex'), %(old)s - n * interval '1 second', %(old)s - n * interval '1 second',
  %(old)s - n * interval '1 second', 1, %(old)s - n * interval '1 second', 100, 0, true
FROM (SELECT array_agg(id) AS a FROM hub.device WHERE kind = 'platform' AND id <> %(device)s) d,
  generate_series(1, %(links)s) n;
INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, public_key, created_at,
  enrolled_at, seen_at, seq, heard_at, uptime_s, jobs_running, helper_ok)
SELECT {V7}, %(device)s::uuid, 'work', 'wvm-f' || lpad(to_hex(n), 7, '0'),
  sha256(int8send(-n::bigint)), %(now)s + interval '10 minutes', decode(repeat('04', 32), 'hex'),
  %(now)s - n * interval '1 second', %(now)s - n * interval '1 second', %(now)s - n * interval '1 second', 1,
  %(now)s - n * interval '1 second', 100, 0, true
FROM generate_series(1, %(recent)s) n;
INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, created_at, seen_at)
SELECT {V7}, %(device)s::uuid, 'work', 'wvm-f0000001', sha256(int8send(1000000000 + n::bigint)),
  %(old)s - n * interval '1 second' + interval '10 minutes', %(old)s - n * interval '1 second',
  %(old)s - n * interval '1 second'
FROM generate_series(1, %(lapsed)s) n;
INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(n), 8, '0'), d.a[1 + n %% cardinality(d.a)], NULL,
  CASE WHEN n %% 2 = 0 THEN 'deleted' ELSE 'running' END, 'golden-1', 1, 2048, 15, %(old)s, %(old)s
FROM (SELECT array_agg(id) AS a FROM hub.device WHERE kind = 'platform') d, generate_series(1, %(vms)s) n
""".replace("{V7}", V7)
"""The volume of the module docstring; every ID a UUIDv7 (`V7`), as the contracts take no other (the read answers the
measured device's link IDs)."""


def seed(owner: psycopg.Connection[Any], device: str, now: datetime) -> None:
    values = {
        "now": now,
        "old": now - timedelta(days=1),
        "device": device,
        "devices": DEVICES,
        "links": LINKS_SEEDED,
        "own": OWN_LINKS,
        "recent": store.LINKS_MAX - 1,
        "lapsed": LAPSED,
        "vms": SESSION_VMS,
    }
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values)


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


class Run:
    """The seeded hub with the timer in place; `url` is the hub's writer, on which each statement is timed."""

    def __init__(self, bench: Bench, url: str) -> None:
        self.bench, self.hub, self.url = bench, bench.hub, url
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
        largest = _ok(bench.client.get(LINKS))["links"]
        assert len(largest) == store.LINKS_MAX, len(largest)  # the real largest answer, one link per VM
        found["GET links (largest answer)"] = self.measure(lambda: _ok(bench.client.get(LINKS)))
        vm = iter(f"wvm-e{index:07x}" for index in range(10**6))
        found["POST guest-links"] = self.measure(
            lambda: _ok(bench.other_client.post(LINKS, json={"vm_kind": "work", "vm_id": next(vm)})),
            lambda: self.hub.clock.advance(store.RECENT.total_seconds() / 100),
        )
        placed: list[str] = []
        session_vm = iter(f"vm-e{index:07x}" for index in range(10**6))

        def place() -> None:
            self.hub.clock.advance(store.RECENT.total_seconds() / 100)
            placed.append(next(session_vm))
            bench.place(placed[-1], device=bench.other)

        found["POST guest-links (session VM)"] = self.measure(
            lambda: _ok(bench.other_client.post(LINKS, json={"vm_kind": "session", "vm_id": placed[-1]})), place
        )
        unplaced = iter(f"vm-d{index:07x}" for index in range(10**6))  # no `hub.vm` row: the refusal with its delay

        def refused() -> None:
            answer = bench.other_client.post(LINKS, json={"vm_kind": "session", "vm_id": next(unplaced)})
            assert (answer.status_code, answer.headers["Retry-After"]) == (404, str(store.UNPLACED_AFTER_S))

        found["POST guest-links (session VM not placed)"] = self.measure(refused)
        found["GET links (session VMs)"] = self.measure(lambda: _ok(bench.other_client.get(LINKS + "?kind=session")))
        fresh: list[Guest] = []

        def new_code() -> None:
            self.hub.clock.advance(store.RECENT.total_seconds() / 100)  # its device's recent links stay below the bound
            name = next(vm)
            with self.hub.pool.connection() as connection, connection.transaction():
                answer = store.issue(
                    connection,
                    uuid.UUID(bench.other.id),
                    LinkRequest(vm_kind="work", vm_id=name),
                    clock=self.hub.clock,
                    hub="https://agent.example.org",
                )
            fresh.append(Guest(code=answer["code"], vm=name))

        found["POST enroll"] = self.measure(
            lambda: _ok(bench.guest_client.post(ENROLL, json=fresh[-1].enroll_body())), new_code
        )
        found["POST health"] = self.measure(
            lambda: _ok(bench.guest_client.post(HEALTH, json=guest.health_body(self.hub)))
        )
        found["POST end"] = self.measure(
            lambda: _ok(bench.other_client.post(END, json={"vm_id": fresh[-1].vm})), new_code
        )
        return found

    def statements(self) -> dict[str, list[float]]:
        """Every statement of the routes on the seeded volume, measured before the calls move the clock on, so the
        measured device's recent links are still recent; the enrollment on a real code that has not signed in (its row
        found and updated in every execution, each rolled back), the report on a recent enrolled link."""
        pool, now, url = self.hub.pool, self.hub.clock(), self.url

        def connect() -> psycopg.Connection[Any]:
            return psycopg.connect(url)

        device = uuid.UUID(self.bench.device.id)
        [(link, vm_id)] = self.bench.rows(
            "SELECT id, vm_id FROM hub.guest_link WHERE device_id = %s::uuid AND enrolled_at IS NOT NULL"
            " ORDER BY seen_at DESC LIMIT 1",
            str(device),
        )
        recent = self.bench.rows(
            "SELECT count(*) FROM hub.guest_link WHERE device_id = %s::uuid AND seen_at > %s",
            str(device),
            now - store.RECENT,
        )
        assert recent == [(store.LINKS_MAX - 1,)]  # the intended recent volume of the measured device
        assert vm_id == "wvm-f0000001"  # the VM that holds the lapsed codes: its supersession and end are measured
        code = secrets.token_bytes(store.CODE_BYTES)
        unused = hashlib.sha256(b"an unused code of the timing").digest()
        other = uuid.UUID(self.bench.other.id)  # not the measured device: its recent links stay `LINKS_MAX - 1`
        with pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, created_at,"
                " seen_at) VALUES (%s, %s, 'work', 'wvm-cccccccc', %s, %s, %s, %s)",
                (uuid.UUID(uuid7()), other, unused, now + store.ENROLL_TTL, now, now),
            )
        enroll_values = {"key": bytes(range(32)), "now": now, "hash": unused}
        with pool.connection() as connection, connection.transaction(force_rollback=True):
            assert connection.execute(store._ENROLL, enroll_values).fetchone() is not None
        made = self.bench.rows(
            "SELECT count(*) FROM hub.guest_link WHERE device_id = %s::uuid AND created_at > %s",
            str(device),
            now - store.RECENT,
        )
        assert made == [(store.LINKS_MAX - 1,)]  # the measured device can still make the one link `calls` makes
        self.bench.place()  # the session VM whose placement is probed, on the measured device
        return {
            "code": timing.statement_figures(connect, store._CODE, (unused,)),
            "vm lock": timing.statement_figures(connect, store._VM_LOCK, (other, "wvm-cccccccc")),
            "lock": timing.statement_figures(connect, store._LOCK, (device,)),
            "recent count": timing.statement_figures(
                connect, store._RECENT_COUNT, (device, "work", now - store.RECENT, store.LINKS_MAX)
            ),
            "session vm": timing.statement_figures(connect, store._SESSION_VM, (SESSION_VM, device)),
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
            "enroll": timing.statement_figures(connect, store._ENROLL, enroll_values),
            "supersede": timing.statement_figures(
                connect, store._SUPERSEDE, {"now": now, "device": device, "vm": vm_id, "id": uuid.UUID(uuid7())}
            ),
            "end": timing.statement_figures(connect, store._END, {"now": now, "device": device, "vm": vm_id}),
            "key": timing.statement_figures(connect, store._KEY, (now - store.LINK_AGE_MAX, link)),
            "report": timing.statement_figures(
                connect,
                store._HEALTH,
                {
                    "seq": 2**40,
                    "now": now,
                    "uptime": 1,
                    "jobs": 0,
                    "helper": True,
                    "id": link,
                    "oldest": now - store.LINK_AGE_MAX,
                },
            ),
            "read": timing.statement_figures(
                connect,
                store._STATES,
                {
                    "device": device,
                    "recent": now - store.RECENT,
                    "oldest": now - store.LINK_AGE_MAX,
                    "limit": store.LINKS_MAX,
                    "kind": "work",
                },
            ),
        }


@pytest.mark.timing
def test_every_guest_link_route_and_statement_stays_below_the_maximum(
    bench: Bench, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the routes are measured, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    seed(owner, bench.device.id, bench.hub.clock())
    quiet(migrated_db, *SEEDED)
    run = Run(bench, migrated_db.writer_url)
    statements = run.statements()  # first: the calls move the clock on, and the recent links would age out
    calls = run.calls()
    for line in timing.lines(calls):
        print("ms max/p99/median", line)
    for line in timing.statement_lines(statements):
        print("ms statement", line)
    assert not any(timing.over(calls).values()), {name: found for name, found in timing.over(calls).items() if found}
    slow = {name: found for name, found in timing.over(statements).items() if found}
    assert not slow, slow
