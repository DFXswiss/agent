#!/usr/bin/env python3
# agent-resources: cpus=8 memory=16GiB
"""How long an operation waits for its end at the hub when every device reports through its one outbox.

On 2026-12-31 from 10:06 UTC on production's hub held 340 to 400 operations in `accepted`, the oldest for minutes. A
device registers an operation with a request of its own, but reports its steps through its outbox: one queue in strict
order, one push at a time (`agent_runner.sync.push`). This script sends a hub of its own the operations of `DEVICES`
devices that way, beside the other device requests of production (`../device-load/measure.py`), and measures

- the lag of the queues: from the moment a device writes an item to the push that stores it;
- the time from the registration of an operation to the stored end of it (the operation itself takes `RUN_S`);
- the operations open every `COURSE_S`, each counted once from before its registration to the push that stored its end
  as `ok`, and the time the hub needs for the rest when the load ends. The state in the database is read at the end of
  the phase: an operation whose end the hub refused stays open and is named;
- the items a push stores;
- every device request in its parts, as `../device-lane/measure.py` splits it;
- who holds the global audit lock and how many wait for it, sampled from `pg_locks`;
- the slowest single request and the slowest single statement of the hub, from its own log.

The hub's process runs on two cores and the database on two others, as production's containers do. The database holds the
rows of `../outbox-push/outbox_push_seed.py` (production's planner estimates), its events cut to `--events`.

A phase is `<operations a minute>[+<percent>x<threads>][-profile]`: production accepted 65 a minute on 2026-12-31 from
10:10 to 10:25 UTC. `+100x4` adds four threads of the hub that each want a whole core in Python, for the other work of
production's process (135 % of a core in all), which this scene does not have. That work is synthetic. A phase stands
for production only where three figures read there come out together: the processor time of the process, the age of the
transaction that holds the audit lock (0.7 to 1.34 s when it was idle) and a backlog. `-profile` samples the holder of
the interpreter lock (`py-spy --gil`); `--database-cores` shows what more processors of the database give.

`--backlog N` begins each phase in the state of that morning: N operations accepted, their steps still in the queues of
their devices. The course then says whether the hub gets rid of them beside the load. A phase lasts longer than the
120 s after which the hub names an operation as waiting. One that does not drain ends the run with 1: what it left behind
would stand in the figures of the next one.

It measures the checkout it is started in, so "before" is a checkout of the commit before the repair. Usage, in the root
of the checkout to measure as root, in a fresh Ubuntu VM (`checks.sh scene` runs both):

    bash <this directory>/run.sh --title after --phases 65 65+100x2 65+100x4
"""

# ruff: noqa: PLC0415, PLR0915, T201
# (a measurement script, outside the linted paths of the Makefile; the hub's process imports no test module)

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("device_load", HERE.parent / "device-load" / "measure.py")
assert _spec is not None
assert _spec.loader is not None
load = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(load)
lane, base = load.lane, load.lane.base
_spec = importlib.util.spec_from_file_location("outbox_push_seed", HERE.parent / "outbox-push" / "outbox_push_seed.py")
assert _spec is not None
assert _spec.loader is not None
volume = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(volume)

Json = dict[str, Any]
DEVICES = 12
SESSIONS = 25
"""The working sessions of each device, each with a task of its own: 300 tasks the hub judges again and again."""
RUN_S = 0.3
SECONDS = 300
COURSE_S = 10.0
DRAIN_S = 180
SLICE_S = 0.1
OTHER_EVERY_S = 2.0
"""Beside the operations each device writes one bundle of other items this often (`Device.others`): about two items a
second, as in production (12,600 in ten minutes on 2026-12-31, 12:42 UTC)."""
METER_EVERY_S = 5.0
METERED = 50
"""The runner's meter: every `METER_EVERY_S` one `runtime` item for each holder of a running VM, in one push. So about
four of five items are of this kind, as in production then (54,080 of 66,700, 81 %). A runner since #4765 combines
the intervals of a holder to items of 120 s: `--item-seconds 120`."""
CHARGED = 6
"""The devices that are platform devices whose VMs are charged; the others are the organization's (`--charged`)."""
HUB_CORES, DATABASE_CORES = {0, 1}, {2, 3}
MAX_ITEMS, HEADROOM, LEAST = 500, 4, 32
"""The size of a runner's batch (`agent_runner.sync.push`)."""
TYPES = ("github.get_pull_request", "github.get_checks", "github.checkout", "github.comment")
AUDIT_LOCK = 742180101
EVENTS = 2_000_000
"""The events beside production's rows of the other tables: production's 11,765,396 need more disk than a test VM has."""
PHASE = re.compile(r"(?P<rate>\d+(?:\.\d+)?)(?:\+(?P<percent>\d+)x(?P<threads>\d+))?(?:-profile)?")
SLOW = re.compile(r"hub\.slow method=(\S+) route=(\S+) .*? ms=([\d.]+) .*?thread_wait_ms=([\d.]+)")
STATEMENT = re.compile(r'hub\.statement owner=(".*?"|\S+) ms=([\d.]+) statement=(\S+)')
HOLDERS = (
    "SELECT l.granted, left(a.query, 90), extract(epoch FROM clock_timestamp() - a.xact_start) * 1000"
    " FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
    " WHERE l.locktype = 'advisory' AND l.objid = %s AND l.classid = 0"
)


# --- the hub process ---


compute = load.compute


def compete(work: list[float], stop: threading.Event) -> None:
    """The other work of the process: `work` is the share of a core each thread wants and the number of threads."""
    share, count = work
    threads = [
        threading.Thread(target=compute, args=(share, stop), name="other-work", daemon=True) for _ in range(int(count))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def serve(environ: Json) -> int:
    from agent_hub import cli
    from agent_hub.config import load_config

    os.sched_setaffinity(0, HUB_CORES)
    load.compute = compete  # `load.Control` starts it for a phase with the phase's `other`
    cli.SERVER_OBSERVERS.append(load.Control().attach)
    return cli.serve(load_config(environ))


# --- the devices ---


class Device:
    """One device as its runner reports: a queue in strict order, one push at a time, at most one each 100 ms."""

    def __init__(self, ops: Any, actor: Any, auth: Any, index: int) -> None:
        self.ops, self.actor, self.auth, self.index = ops, actor, auth, index
        self.sessions = [ops.outbox.session(actor)[1] for _ in range(SESSIONS)]
        self.queue: deque[tuple[float, Json, str | None]] = deque()
        self.registrations: deque[tuple[Json, Json]] = deque()
        self.bundles: deque[list[Json]] = deque()
        self.position, self.turn, self.measured = 0, 0, 0.0
        self.lags: list[float] = []
        self.stored: list[int] = []
        self.ends: list[float] = []
        self.begun: dict[str, float] = {}
        """The open operations of the phase and when each began."""
        self.asked: list[str] = []
        self.answers: Counter[str] = Counter()

    def prepare(self, operations: int, bundles: int) -> None:
        """Sign and seal everything the phases send, so the driving process only sends."""
        for number in range(operations):
            session = self.sessions[number % SESSIONS]
            body = self.ops.request(session, TYPES[number % len(TYPES)], device=self.actor)
            task = self.ops.scene.sessions[session][0]
            result = self.ops.scene.wg_event(
                self.actor, "operation.result", task=task, session=session, ref=body["operation_id"]
            )
            self.registrations.append((body, result))
        for _ in range(bundles):
            self.bundles.append(self.others())

    def others(self) -> list[Json]:
        """What a session writes beside its operations: an output, use, a measurement, and in turn an audited status."""
        from tests.platform.hub.outbox.support import item, sample, usage_body

        outbox, session = self.ops.outbox, self.sessions[self.turn % SESSIONS]
        self.turn += 1
        task = outbox.scene.sessions[session][0]
        found = [
            outbox.event(0, outbox.scene.session_event(self.actor, session)),
            item(0, "usage", {**usage_body(session), "access_origin": "own"}),
            item(0, "metrics", {"samples": [sample("session", session, outbox.now())]}),
            outbox.event(0, outbox.scene.session_event(self.actor, session)),
        ]
        if self.turn % 4 == 0:
            status = outbox.scene.wg_event(self.actor, "session.status", task=task, session=session)
            found.append(outbox.event(0, status))
        return found

    def metered(self, covers: float) -> list[Json]:
        """What one tick of the runner's meter writes (`agent_runner.billing.meter`): a `runtime` item for each holder
        whose last one is `covers` seconds old, the holders one after the other."""
        from agent_hub.crypto.encoding import format_time
        from tests.platform.hub.outbox.support import item

        end = datetime.now(UTC)
        ran = {
            "vm_kind": "session",
            "cpus": 2,
            "memory_mib": 4096,
            "disk_gib": 30,
            "from": format_time(end - timedelta(seconds=covers)),
            "to": format_time(end),
            "runtime_ms": int(covers * 1000),
            "triggered_by": self.ops.scene.writer.id,
        }
        found = []
        begun, self.measured = self.measured, self.measured + METERED * METER_EVERY_S / covers
        for at in (number % METERED for number in range(math.ceil(begun), math.ceil(self.measured))):
            holder = {"session_id": self.sessions[at % SESSIONS], "vm_id": f"vm-{self.index:04x}{at:04x}"}
            found.append(item(0, "runtime", {**ran, **holder}))
        return found

    def write(self, *items: Json, ends: str | None = None) -> None:
        now = time.perf_counter()
        for at, one in enumerate(items, start=1):
            self.queue.append((now, one, ends if at == len(items) else None))

    def push(self, client: Any, size: int) -> int:
        """One push of at most `size` items; the size of the next one (`agent_runner.sync.push._fit`)."""
        batch = [self.queue[at] for at in range(min(size, len(self.queue)))]
        items = [{**one, "origin_seq": self.position + at} for at, (_at, one, _end) in enumerate(batch, start=1)]
        found = client.post("/v1/device/outbox", json={"items": items}, auth=self.auth)
        self.answers[f"push {found.status_code}"] += 1
        if found.status_code != 200:
            if self.answers[f"push {found.status_code}"] == 1:
                print(f"push: {found.status_code} {found.text[:300]}", flush=True)
            time.sleep(1)
            return size
        body, now = found.json(), time.perf_counter()
        for result in body["results"]:
            kind = items[result["origin_seq"] - self.position - 1]["item_kind"]
            name = f"{kind} {result['status']} {result.get('error', '')}".strip()
            self.answers[name] += 1
        judged = {result["origin_seq"]: result["status"] for result in body["results"]}
        stored = body["acked_through"] - self.position
        for at in range(1, stored + 1):
            written, _one, end = self.queue.popleft()
            self.lags.append(now - written)
            if end is not None and judged.get(self.position + at) == "ok":
                self.ends.append(now - self.begun.pop(end))
        self.position += stored
        self.stored.append(stored)
        if stored < len(items):
            return min(MAX_ITEMS, max(LEAST, HEADROOM * stored))
        return MAX_ITEMS if len(items) >= size else size

    def pushes(self, client: Any, done: threading.Event, stop: threading.Event) -> None:
        """Pushes until the queue is empty after `done`, or until `stop`, which leaves the rest."""
        size, due = MAX_ITEMS, 0.0
        while not (stop.is_set() or (done.is_set() and not self.queue)):
            time.sleep(max(0.0, due - time.perf_counter(), 0.0 if self.queue else 0.02))
            if self.queue:
                due = time.perf_counter() + SLICE_S
                size = self.push(client, size)

    def register(self, client: Any) -> tuple[str, Json] | None:
        """The next operation, registered, with its result event; None when the hub did not accept it."""
        body, result = self.registrations.popleft()
        operation = body["operation_id"]
        self.asked.append(operation)
        self.begun[operation] = time.perf_counter()
        found = client.post("/v1/device/operations", json=body, auth=self.auth)
        state = found.json().get("state") if found.status_code == 200 else found.text[:200]
        self.answers[f"registered {found.status_code} {state}"] += 1
        if state != "accepted":
            del self.begun[operation]
            return None
        return operation, result

    def operate(self, client: Any, runs: float = RUN_S) -> None:
        """One operation: registered, begun, done after `runs`, its result and its end reported."""
        from agent_hub.crypto.encoding import format_time
        from tests.platform.hub.outbox.support import item

        registered = self.register(client)
        if registered is None:
            return
        operation, result = registered

        def step(name: str, **extra: Any) -> Json:
            at = format_time(datetime.now(UTC))
            return item(0, "operation_transition", {"operation_id": operation, "state": name, "at": at, **extra})

        self.write(step("executing"))
        time.sleep(runs)
        event = {"origin_seq": 0, "item_kind": "event", "body": {"event": result}}
        self.write(event, step("succeeded", result_event_id=result["header"]["id"]), ends=operation)


def charge(desk: Any, devices: list[str], now: datetime) -> None:
    """`devices` as platform devices whose VMs are charged, a price list and an exchange rate in force."""
    from psycopg.types.json import Jsonb
    from tests.platform.hub.billing.support import package_list

    desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6' WHERE id = ANY(%s::uuid[])", devices
    )
    desk.execute(
        "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
        now - timedelta(days=1),
        Jsonb(package_list()),
        now,
    )
    desk.execute(
        "INSERT INTO hub.fx_rate (n, day, chf_per_usd_e8, source, set_at, actor)"
        " VALUES (1, %s, 88120000, 'BAZG', %s, 'operator')",
        (now - timedelta(days=2)).date(),
        now,
    )


def build(database: Any, operations: int, bundles: int, charged: int) -> tuple[list[Device], str]:
    """An organization with the devices, their sessions and everything they will send but the meter's items."""
    from agent_core.record.connection import parse_connection_string
    from agent_hub.config import load_config
    from agent_hub.crypto.encoding import format_time
    from agent_hub.db.pool import open_pool
    from tests.platform.hub import conftest
    from tests.platform.hub.device.support import Fleet
    from tests.platform.hub.operations.support import Ops
    from tests.platform.hub.orgs import support as orgs
    from tests.platform.hub.outbox.support import Outbox
    from tests.platform.hub.tasks.support import Desk

    started = datetime.now(UTC)
    clock = conftest.FixedClock(started)
    invite, later = orgs.OrgDraft.invite, format_time(started + timedelta(days=1))

    def valid_invite(self: Any, *args: Any, **options: Any) -> Any:
        options.setdefault("expires", later)
        return invite(self, *args, **options)

    orgs.OrgDraft.invite = valid_invite
    pool = open_pool(parse_connection_string(database.writer_url), min_size=1, max_size=4)
    try:
        config = load_config(conftest.hub_environ(database))
        with contextlib.contextmanager(conftest.start_hub)(config, pool, clock) as hub:
            world = orgs.World(hub)
            desk = Desk.build(world)
            scene, fleet = desk.scene, Fleet(world)
            ops = Ops(Outbox(desk, fleet), fleet)
            actors = [scene.device, scene.other_device]
            for _ in range(DEVICES - 2):
                actor = world.device()
                world.join(scene.draft, actor, wgs={scene.wg: "device"})
                actors.append(actor)
            desk.execute(
                "UPDATE hub.device SET owner_org = %s WHERE id = ANY(%s::uuid[])", desk.org, [a.id for a in actors]
            )
            if charged:
                charge(desk, [actor.id for actor in actors[:charged]], started)
            devices = []
            for index, actor in enumerate(actors):
                desk.online(actor)
                auth = fleet.client(actor).auth
                auth.clock = lambda: datetime.now(UTC)
                devices.append(Device(ops, actor, auth, index))
            for device in devices:
                device.prepare(operations, bundles)
            return devices, scene.org
    finally:
        orgs.OrgDraft.invite = invite
        pool.close()


def fill(database: Any, org: str, wg: str, events: int) -> None:
    """Production's rows beside the scene's, 99.5 % of the events in the scene's workgroup (`outbox_push_seed`)."""
    import psycopg

    volume.COUNTS["event"] = events
    now = datetime.now(UTC)
    with psycopg.connect(**{**database.admin_params, "dbname": database.name}, autocommit=True) as admin:
        volume.seed(admin, now=now)
        if events:
            volume.seed_events(admin, 1, events, now=now, org=org, wg=wg)
            # production's events have their audit rows; else each pass of `audit.event_batch` reads all of these again
            # and fails, as their authors are no device's ID
            admin.execute(
                "INSERT INTO hub.event_audit_cover (scope_id, covered_seq) SELECT scope_id, seq FROM hub.scope_head"
                " WHERE seq > 0 ON CONFLICT (scope_id) DO UPDATE SET covered_seq = EXCLUDED.covered_seq"
            )
        admin.execute("VACUUM ANALYZE")


# --- the driving process ---


class Lock:
    """Samples who holds the audit lock and how many wait for it."""

    def __init__(self, database: Any) -> None:
        self.params = {**database.admin_params, "dbname": database.name}
        self.holders: Counter[str] = Counter()
        self.waiting: list[int] = []
        self.ages: list[float] = []
        self.samples = 0

    def run(self, done: threading.Event) -> None:
        import psycopg

        with psycopg.connect(**self.params, autocommit=True) as connection:
            while not done.wait(0.02):
                rows = connection.execute(HOLDERS, (AUDIT_LOCK,)).fetchall()
                self.samples += 1
                self.waiting.append(sum(not row[0] for row in rows))
                for granted, query, age in rows:
                    if granted:
                        self.holders[" ".join(query.split())] += 1
                        self.ages.append(float(age))

    def report(self) -> None:
        held = sum(self.holders.values())
        waits = self.waiting or [0]
        print(
            f"\nAudit lock: held in {held / max(1, self.samples):.0%} of {self.samples} samples, waiting on average"
            f" {sum(waits) / len(waits):.1f}, at most {max(waits)};"
            f" age of the holding transaction: {spread(self.ages, 'ms', 1)}"
        )
        for query, count in self.holders.most_common(12):
            print(f"- {count / max(1, held):5.1%} {query}")


def spread(values: list[float], unit: str = "s", digits: int = 2) -> str:
    if not values:
        return "none"
    return ", ".join(
        f"{name} {value:.{digits}f} {unit}"
        for name, value in (
            ("median", load.percentile(values, 0.5)),
            ("p95", load.percentile(values, 0.95)),
            ("most", max(values)),
        )
    )


def reads(devices: list[Device], done: threading.Event, answers: Counter[str]) -> list[threading.Thread]:
    """The other requests of production: polls of work starts, the state and the watched pull requests."""
    import httpx

    rates = {name: load.RATES[name] * load.SCALE for name in ("work-start", "state", "pr-watch")}
    rates["pull"] = load.RATES["pull"] * load.SCALE

    def run(device: Device, name: str) -> None:
        gaps, polls = random.Random(f"{name} {device.index}"), 0
        every = 60 * len(devices) / rates[name]
        scope = device.ops.scene.wg
        cursor = f"{scope}:0"
        with httpx.Client(base_url=base.BASE, timeout=120) as client:
            while not done.wait(gaps.expovariate(1 / every)):
                if name == "work-start":
                    ticket, step = divmod(polls, load.TICKET_POLLS + 1)
                    polls += 1
                    action = "close" if step == load.TICKET_POLLS else "poll"
                    body = {
                        "session_id": device.sessions[ticket % SESSIONS],
                        "ticket": f"{ticket + 1:016x}",
                        "cpus": 1,
                        "kind": "work",
                        "action": action,
                    }
                    found = client.post("/v1/device/work-start", json=body, auth=device.auth)
                elif name == "pull":
                    params = {"cursor": [cursor], "kinds": load.KINDS, "limit": "200", "heads": "true"}
                    found = client.get("/v1/device/pull", params=params, auth=device.auth)
                    if found.status_code == 200:
                        cursor = f"{scope}:{found.json()['heads'].get(scope, 0)}"
                else:
                    found = client.get(f"/v1/device/{name}", auth=device.auth)
                answers[f"{name} {found.status_code}"] += 1

    return [threading.Thread(target=run, args=(device, name), daemon=True) for device in devices for name in rates]


def states(database: Any, operations: list[str]) -> dict[str, int]:
    """How many of `operations` the hub holds in each state."""
    import psycopg

    with psycopg.connect(**{**database.admin_params, "dbname": database.name}, autocommit=True) as connection:
        rows = connection.execute(
            "SELECT state, count(*) FROM hub.operation WHERE id = ANY(%s::uuid[]) GROUP BY state", (operations,)
        ).fetchall()
    return {state: int(count) for state, count in rows}


def failures(lines: list[str]) -> Counter[str]:
    """The errors of the hub's log: of each traceback the exception it ends with and the hub's line that raised it."""
    found: Counter[str] = Counter()
    place: str | None = None
    for line in lines:
        if line.startswith("Traceback"):
            place = ""
        elif place is not None and line.startswith("  "):
            place = line.strip() if "agent_hub" in line else place
        elif place is not None and line.strip():
            found[f"{line[:200]} ({place})"] += 1
            place = None
    return found


def slowest(lines: list[str]) -> None:
    """The slowest single requests and statements the hub named in its log during a phase."""
    requests = [(float(m[3]), float(m[4]), f"{m[1]} {m[2]}") for m in map(SLOW.search, lines) if m]
    statements = [(float(m[2]), f"{m[1]} {m[3]}") for m in map(STATEMENT.search, lines) if m]
    print(f"\nRequests over 100 ms in the hub's log: {len(requests)}; statements over the budget: {len(statements)}")
    for ms, thread, name in sorted(requests, reverse=True)[:5]:
        print(f"- request {name}: {ms:.0f} ms, {thread:.0f} ms of it the wait for a thread")
    for ms, name in sorted(statements, reverse=True)[:5]:
        print(f"- statement {name}: {ms:.0f} ms")


def drive(
    devices: list[Device], rate: float, seconds: float, database: Any, covers: float, backlog: int
) -> tuple[Lock, bool]:
    """`rate` operations a minute for `seconds` beside the other load, then only what is left (`DRAIN_S` at most), and
    whether the hub stored all of it. `covers`: the seconds of a `runtime` item. `backlog`: the operations that wait at
    the start."""
    import httpx

    answers: Counter[str] = Counter()
    stop, written = threading.Event(), threading.Event()
    lock = Lock(database)
    for device in devices:
        device.lags, device.stored, device.ends, device.asked = [], [], [], []
        device.answers.clear()
    limits = httpx.Limits(max_connections=200)
    with (
        httpx.Client(base_url=base.BASE, timeout=120, limits=limits) as client,
        ThreadPoolExecutor(120) as working,
    ):
        for number in range(backlog):
            devices[number % len(devices)].operate(client, 0.0)

        def unfinished() -> int:
            return sum(len(device.begun) for device in devices)

        waited = unfinished()
        threads = reads(devices, stop, answers)
        threads.append(threading.Thread(target=lock.run, args=(stop,), daemon=True))
        pushing = [threading.Thread(target=d.pushes, args=(client, written, stop), daemon=True) for d in devices]
        for thread in (*threads, *pushing):
            thread.start()
        gaps, started = random.Random(f"operations {rate}"), time.perf_counter()
        due, others, asked = started, started, []
        course: list[int] = []
        # the meters of the devices tick apart, as their runners started apart
        ticks = [started + METER_EVERY_S * at / len(devices) for at in range(len(devices))]
        while True:
            now = time.perf_counter()
            if now >= started + seconds:
                break
            if now >= started + COURSE_S * len(course):
                course.append(unfinished())
            if now >= others:
                for device in devices:
                    if device.bundles:
                        device.write(*device.bundles.popleft())
                others += OTHER_EVERY_S
            for at, tick in enumerate(ticks):
                if now >= tick:
                    devices[at].write(*devices[at].metered(covers))
                    ticks[at] += METER_EVERY_S
            if now >= due:
                device = devices[len(asked) % len(devices)]
                if device.registrations:
                    asked.append(working.submit(device.operate, client))
                due += gaps.expovariate(rate / 60)
            time.sleep(max(0.0, min(due, others, *ticks) - time.perf_counter()))
        left = sum(len(device.queue) for device in devices)
        open_operations = unfinished()
        for one in asked:
            one.result()
        written.set()
        for thread in pushing:
            thread.join(max(0.0, started + seconds + DRAIN_S - time.perf_counter()))
        drained = time.perf_counter() - started - seconds
        unsent, open_at_last = sum(len(device.queue) for device in devices), unfinished()
        stop.set()
        for thread in (*threads, *pushing):
            thread.join(130)
        for device in devices:  # the next phase starts with empty queues
            device.queue.clear()
            device.begun.clear()
        if unsent:
            print(f"\n{unsent} items were still queued {DRAIN_S} s after the load ended", flush=True)
    for device in devices:
        answers.update(device.answers)
    stored = [count for device in devices for count in device.stored]
    if backlog:
        print(f"\nBegun with {waited} operations accepted whose steps waited in the queues of their devices")
    print(f"\nOpen operations every {COURSE_S:.0f} s: {course}, at the end {open_at_last}")
    operations = [operation for device in devices for operation in device.asked]
    print(f"The states of all {len(operations)} in the database: {dict(sorted(states(database, operations).items()))}")
    print(f"\nOperations asked: {len(asked)}; when the load ended {open_operations} were open and {left} items queued,")
    print(f"which took {drained:.1f} s more. Items a push stored: mean {sum(stored) / max(1, len(stored)):.1f}")
    kinds: Counter[str] = Counter()
    for name, count in answers.items():
        if name.endswith(" ok"):
            kinds[name.split()[0]] += count
    print(f"Share of the `runtime` items among the stored ones: {kinds['runtime'] / max(1, kinds.total()):.0%}")
    print(f"Lag of an item in the queue of its device: {spread([lag for d in devices for lag in d.lags])}")
    ends = [end for device in devices for end in device.ends]
    print(f"From the registration to the stored end (it runs {RUN_S} s): {spread(ends)}")
    print(f"Slowest device's largest lag, per device: {sorted(round(max(d.lags, default=0), 1) for d in devices)}")
    print(f"Answers: {dict(sorted(answers.items()))}", flush=True)
    return lock, unsent == 0 and open_at_last == 0


def pin_database(database: Any, cores: set[int]) -> None:
    """The database on cores of its own: its first process, before the hub connects, so every later one inherits."""
    import psycopg

    with psycopg.connect(**database.admin_params, autocommit=True) as connection:
        folder = connection.execute("SHOW data_directory").fetchone()[0]  # type: ignore[index]
    pid = int((Path(folder) / "postmaster.pid").read_text(encoding="utf-8").splitlines()[0])
    os.sched_setaffinity(pid, cores)


def main() -> int:
    parser = argparse.ArgumentParser(description="the lag of the devices' outboxes under production's operations")
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--title", default="hub")
    parser.add_argument("--events", type=int, default=EVENTS, help="the events in the database")
    parser.add_argument("--database-cores", type=int, default=len(DATABASE_CORES), help="the cores of the database")
    parser.add_argument("--charged", type=int, default=CHARGED, help="the devices whose VMs are charged")
    parser.add_argument("--item-seconds", type=float, default=METER_EVERY_S, help="the seconds a `runtime` item covers")
    parser.add_argument("--seconds", type=float, default=SECONDS)
    parser.add_argument("--backlog", type=int, default=0, help="the operations that wait when a phase begins")
    parser.add_argument("--phases", nargs="+", default=["65", "65+100x2", "65+100x4"])
    options = parser.parse_args()
    if options.serve is not None:
        return serve(json.loads(options.serve.read_text(encoding="utf-8")))
    from tests.platform.hub.conftest import hub_environ

    asked_for = [PHASE.fullmatch(phase) for phase in options.phases]
    if None in asked_for:
        parser.error(f"a phase is not of the form {PHASE.pattern}")
    rates = [float(found["rate"]) for found in asked_for if found is not None]
    others = [[int(m["percent"] or 0) / 100, int(m["threads"] or 0)] for m in asked_for if m is not None]
    each = int(sum(rate * options.seconds / 60 * 1.3 for rate in rates) / DEVICES) + 5
    each += math.ceil(options.backlog / DEVICES) * len(rates)
    with base.fresh_database() as database, tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        bundles = int(options.seconds / OTHER_EVERY_S + 2) * len(rates)
        devices, org = build(database, each, bundles, min(options.charged, DEVICES))
        fill(database, org, devices[0].ops.scene.wg, options.events)
        load.present(database)
        cores = set(range(min(DATABASE_CORES), min(DATABASE_CORES) + options.database_cores))
        pin_database(database, cores)
        environ, log = folder / "environ.json", folder / "hub.log"
        named = {"AGENT_HUB_PORT": base.PORT, "AGENT_HUB_CORE_REPOS_ORG": org, "AGENT_HUB_SLOW_REQUEST_MS": "100"}
        environ.write_text(json.dumps(hub_environ(database, **named)), encoding="utf-8")
        with log.open("wb") as sink:
            command = [sys.executable, __file__, "--serve", str(environ)]
            hub = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=sink, stderr=sink)
        assert hub.stdin is not None
        read, drained = 0, True
        try:
            base.wait_for(base.healthy, hub, "the hub did not start", log)
            os.sched_setaffinity(0, set(range(os.cpu_count() or 8)) - HUB_CORES - cores)
            for number, (phase, rate) in enumerate(zip(options.phases, rates, strict=True), 1):
                result, folded = folder / f"{number}.json", folder / f"{number}.folded"
                order = {"result": str(result), "switch_ms": 0.0, "other": others[number - 1]}
                hub.stdin.write((json.dumps(order) + "\n").encode())
                hub.stdin.flush()
                base.wait_for(result.with_suffix(".ready").exists, hub, "the hub began no phase", log)
                spy = None
                if phase.endswith("-profile"):
                    asked = ["record", "--pid", str(hub.pid), "--gil", "--threads", "--nolineno", "--format", "raw"]
                    asked += ["--rate", "200", "--duration", str(int(options.seconds)), "--output", str(folded)]
                    spy = subprocess.Popen([shutil.which("py-spy") or "py-spy", *asked], stdout=subprocess.DEVNULL)
                print(f"\n## {options.title}, {phase} operations a minute", flush=True)
                covers = options.item_seconds
                lock, drained = drive(devices, rate, options.seconds, database, covers, options.backlog)
                hub.stdin.write(b"end\n")
                hub.stdin.flush()
                base.wait_for(result.exists, hub, "the hub wrote no figures", log)
                load.report(options.title, phase, json.loads(result.read_text(encoding="utf-8")))
                lock.report()
                lines = log.read_text(encoding="utf-8").splitlines()
                slowest(lines[read:])
                read = len(lines)
                if spy is not None and spy.wait(timeout=120) == 0:
                    load.profile(folded, 25)
                sys.stdout.flush()
                if not drained:
                    print(f"\n{phase} did not drain: the run ends, the next phase would start with its rest")
                    break
            lines = log.read_text(encoding="utf-8").splitlines()
            print("\n" + "\n".join([line[:600] for line in lines if "hub.load" in line][-2:]))
            print("\nErrors of the hub's log by their last line:")
            for text, count in failures(lines).most_common(12):
                print(f"- {count} x {text}")
        finally:
            hub.terminate()
            hub.wait(timeout=60)
    return 0 if drained else 1


if __name__ == "__main__":
    raise SystemExit(main())
