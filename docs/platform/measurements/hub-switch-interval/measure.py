#!/usr/bin/env python3
# agent-resources: cpus=1 memory=2GiB
"""The served hub at several switch intervals, beside threads of its own process that compute (F-PR2708).

Each interval gets a database of its own (made by the hub suites' helpers, dropped at the end) and a hub process of its
own, started by `agent_hub.cli.serve` with `cli.SWITCH_INTERVAL_S` set to the interval; nothing else differs. This
process drives it over HTTP with `--devices` devices, one thread each, on a fixed schedule: in each round of
`ROUND_S` every device sends one `GET /v1/device/pull` (all within `BURST_S`) and one `POST /v1/device/outbox` of eight
items as a runner sends them (spread over the round). Every request counts, the first ones after the start as well.

In the hub process `--threads` threads do the same fixed work at every interval: `--stretches` stretches each, sized
once per call of this script to about `--stretch-ms` on an idle core, one per `STRETCH_PERIOD_S`. `--work python` is a
Python loop, which gives the interpreter lock up at the switch interval; `--work c` is one `json.dumps` per stretch, a
C call that keeps the lock to its end whatever the interval is.

Measured in the hub process, from just before the first request to the end of the last one and of the work:

- every request: the hub's own line `hub.request` (`agent_hub.http.timing`);
- the stall of the event loop, asked in two ways every `PROBE_S`, from the question to the loop's answer:
  - from this process, through a pipe the loop reads: the whole time the loop did not answer;
  - from a thread of the hub, as `agent_hub.http.loadwatch.LoadWatch` asks every 0.5 s (`call_soon_threadsafe`): that
    thread needs the interpreter lock to ask, so it does not see a hold that began before its question;
- the device pool: the connections in use at each question of that thread, and the borrowers that had to wait;
- the CPU time and the context switches of the process (`getrusage`).

Usage (in the root of a checkout, with the Python that has `.[platform,platform-test]` installed and
`AGENT_HUB_TEST_POSTGRES` as for the hub suites; port 8788 must be free):

    python docs/platform/measurements/hub-switch-interval/measure.py --out /tmp/python.json
    python docs/platform/measurements/hub-switch-interval/measure.py --work c --out /tmp/c.json

It prints a table and every request over 100 ms; `--out` keeps every single figure.
"""

# ruff: noqa: PLC0415
# (a measurement script, outside the linted paths of the Makefile: the hub and test imports are taken where they are
# needed, so the hub process imports no test module)

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import resource
import secrets
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, os.getcwd())

Json = dict[str, Any]
BASE = "http://localhost:8788"
"""The public URL of the test hub (`tests.platform.hub.conftest.TEST_PUBLIC_URL`), which the devices sign."""
PORT = "8788"
BUDGET_MS = 100.0
ROUND_S = 1.25
BURST_S = 0.03
STRETCH_PERIOD_S = 0.5
PROBE_S = 0.02
PULL = "GET /v1/device/pull"
PUSH = "POST /v1/device/outbox"
REQUEST = re.compile(r"hub\.request method=(\S+) route=(\S+) kind=\S+ status=(\d+) ms=([0-9.]+)")


def python_work(units: int) -> Callable[[], object]:
    def work() -> int:
        total = 0
        for number in range(units):
            total += number * number
        return total

    return work


def c_work(units: int) -> Callable[[], object]:
    rows = [{"number": number, "text": "x" * 20} for number in range(units)]
    return lambda: json.dumps(rows)


WORK: dict[str, Callable[[int], Callable[[], object]]] = {"python": python_work, "c": c_work}


def units_for(kind: str, stretch_ms: float) -> int:
    """The units of a stretch of about `stretch_ms` on this machine's idle core (the fastest of ten tries)."""
    sample = 50_000
    work = WORK[kind](sample)
    fastest = float("inf")
    for _ in range(10):
        started = time.perf_counter()
        work()
        fastest = min(fastest, time.perf_counter() - started)
    return max(1, round(sample * stretch_ms / 1000 / fastest))


# --- the hub process ---


def usage() -> Json:
    found = resource.getrusage(resource.RUSAGE_SELF)
    return {
        "cpu_s": found.ru_utime + found.ru_stime,
        "involuntary_switches": found.ru_nivcsw,
        "voluntary_switches": found.ru_nvcsw,
    }


class Probe:
    """The measurement inside the hub process: between SIGUSR1 and SIGUSR2 (then to the end of the work) it runs the
    computing threads and asks the loop, and writes its figures to `out`. `questions` is the pipe of the driver."""

    def __init__(self, work: Callable[[], object], order: Json) -> None:
        self.work = work
        self.threads: int = order["threads"]
        self.stretches: int = order["stretches"]
        self.out = Path(order["result"])
        self.questions: int = order["questions"]
        self.begin, self.end = threading.Event(), threading.Event()
        self.server: Any = None
        self.loop: Any = None
        self.stalls: list[float] = []
        self.lags: list[float] = []
        self.used: list[int] = []
        self.answered = threading.Event()

    def attach(self, server: Any) -> None:
        """Called by `cli.serve` with its server: keeps the loop the server runs on."""
        self.server = server
        serve = server.serve

        async def served(sockets: Any = None) -> None:
            import asyncio

            self.loop = asyncio.get_running_loop()
            self.loop.add_reader(self.questions, self.hear)
            await serve(sockets)

        server.serve = served
        signal.signal(signal.SIGUSR1, lambda *_: self.begin.set())
        signal.signal(signal.SIGUSR2, lambda *_: self.end.set())
        threading.Thread(target=self.run, daemon=True).start()

    def compute(self, index: int, started: float) -> None:
        for number in range(self.stretches):
            due = started + (number + index / self.threads) * STRETCH_PERIOD_S
            time.sleep(max(0.0, due - time.perf_counter()))
            self.work()

    def hear(self) -> None:
        """The loop answers the driver (`Questions`): every question that waits in the pipe."""
        now = time.monotonic_ns()
        found = os.read(self.questions, 65536)
        self.stalls += [(now - asked) / 1e6 for (asked,) in struct.iter_unpack("q", found)]
        if not found:
            self.loop.remove_reader(self.questions)

    def answer(self, asked: float) -> None:
        """The loop answers the thread of the hub."""
        self.lags.append((time.perf_counter() - asked) * 1000)
        self.answered.set()

    def run(self) -> None:
        self.begin.wait()
        pool = self.server.hub_pool()
        before, waits = usage(), dict(pool.get_stats())
        started = time.perf_counter()
        threads = [threading.Thread(target=self.compute, args=(index, started)) for index in range(self.threads)]
        for thread in threads:
            thread.start()
        while not self.end.is_set() or any(thread.is_alive() for thread in threads):
            self.answered.clear()
            self.loop.call_soon_threadsafe(self.answer, time.perf_counter())
            self.answered.wait()
            stats = pool.get_stats()
            self.used.append(stats["pool_size"] - stats["pool_available"])
            time.sleep(PROBE_S)
        after, waited = usage(), dict(pool.get_stats())
        found = {
            "switch_interval_ms": sys.getswitchinterval() * 1000,
            "seconds": time.perf_counter() - started,
            "stretches": self.threads * self.stretches,
            "loop_stall_ms": self.stalls,
            "loop_lag_ms": self.lags,
            "connections_in_use": self.used,
            "pool_max": waited["pool_max"],
            "borrowers_waited": waited.get("requests_queued", 0) - waits.get("requests_queued", 0),
            "borrowers_wait_ms": waited.get("requests_wait_ms", 0) - waits.get("requests_wait_ms", 0),
            **{name: after[name] - before[name] for name in after},
        }
        part = self.out.with_suffix(".part")
        part.write_text(json.dumps(found), encoding="utf-8")
        part.rename(self.out)


def serve(order: Json) -> int:
    from agent_hub import cli
    from agent_hub.config import load_config

    work = WORK[order["work"]](order["units"])
    cli.SWITCH_INTERVAL_S = order["interval_ms"] / 1000
    cli.SERVER_OBSERVERS.append(Probe(work, order).attach)
    return cli.serve(load_config(order["environ"]))


# --- the driving process ---


@contextlib.contextmanager
def fresh_database() -> Iterator[Any]:
    """A migrated database of its own on the server of `AGENT_HUB_TEST_POSTGRES`, dropped at the end."""
    import psycopg
    from psycopg import sql

    from agent_hub.db.migrate import run_migrate
    from tests.platform.hub.conftest import HubDatabase, admin_params, create_role, drop_database

    params = admin_params()
    suffix = secrets.token_hex(4)
    database = HubDatabase(
        admin_params=params,
        name=f"switch_{suffix}",
        owner_role=f"switch_owner_{suffix}",
        writer_role=f"switch_writer_{suffix}",
        owner_password=secrets.token_hex(32),
        writer_password=secrets.token_hex(32),
        host=str(params["host"]),
        port=int(params.get("port") or 5432),
    )
    try:
        with psycopg.connect(**params, autocommit=True) as admin:
            create_role(admin, database.owner_role, database.owner_password)
            create_role(admin, database.writer_role, database.writer_password)
            admin.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(database.name), sql.Identifier(database.owner_role)
                )
            )
        line, code = run_migrate(database.migrate_env())
        if code != 0:
            raise SystemExit(line)
        yield database
    finally:
        with psycopg.connect(**params, autocommit=True) as admin:
            drop_database(admin, database.name, (database.writer_role, database.owner_role))


@dataclass
class Device:
    """One driving device: its signer, the query of its pulls and its pushes, all built before the run."""

    auth: Any
    cursor: str
    pushes: list[Json]
    answers: Counter[str] = field(default_factory=Counter)


def build_devices(database: Any, count: int, rounds: int) -> list[Device]:
    """An organization whose workgroup has `count` devices with a running session each, stored through the hub's own
    routes, and the pushes of every round (`tests/platform/hub/outbox/test_early_items.py`: two session events, four
    `runtime` items, one `metrics` and one `usage`)."""
    from agent_core.record.connection import parse_connection_string
    from agent_hub.config import load_config
    from agent_hub.crypto.encoding import format_time
    from agent_hub.db.pool import open_pool
    from tests.platform.hub import conftest
    from tests.platform.hub.device.support import Fleet
    from tests.platform.hub.orgs import support as orgs
    from tests.platform.hub.outbox.support import Outbox
    from tests.platform.hub.outbox.test_early_items import Device as Pusher
    from tests.platform.hub.tasks.support import Desk

    started = datetime.now(UTC)
    clock = conftest.FixedClock(started)
    invite = orgs.OrgDraft.invite
    later = started + timedelta(days=1)

    def valid_invite(self: Any, *args: Any, **options: Any) -> Any:
        """The helper's own default expiry is a date of the tests' fixed clock."""
        options.setdefault("expires", format_time(later))
        return invite(self, *args, **options)

    orgs.OrgDraft.invite = valid_invite
    pool = open_pool(parse_connection_string(database.writer_url), min_size=1, max_size=4)
    try:
        config = load_config(conftest.hub_environ(database))
        with contextlib.contextmanager(conftest.start_hub)(config, pool, clock) as hub:
            world = orgs.World(hub)
            desk = Desk.build(world)
            scene = desk.scene
            outbox = Outbox(desk, Fleet(world))
            actors = [scene.device, scene.other_device]
            for _ in range(count - 2):
                actor = world.device()
                world.join(scene.draft, actor, wgs={scene.wg: "device"})
                actors.append(actor)
            desk.execute(
                "UPDATE hub.device SET owner_org = %s WHERE id = ANY(%s::uuid[])", desk.org, [a.id for a in actors]
            )
            for actor in actors:
                desk.online(actor)
            pushers = [Pusher(outbox, actor, f"vm-{index:08x}") for index, actor in enumerate(actors)]
            pushes: list[list[Json]] = [[] for _ in pushers]
            for _ in range(rounds):
                for found, pusher in zip(pushes, pushers, strict=True):
                    found.append({"items": pusher.mix()})
                clock.advance(0.25)  # each round's items carry their own time, all before the run
            signers = [outbox.fleet.client(actor).auth for actor in actors]
            for signer in signers:
                signer.clock = lambda: datetime.now(UTC)
            return [Device(signer, f"{scene.wg}:0", found) for signer, found in zip(signers, pushes, strict=True)]
    finally:
        orgs.OrgDraft.invite = invite
        pool.close()


@contextlib.contextmanager
def questions(pipe: int) -> Iterator[None]:
    """Asks the loop of the hub every `PROBE_S` through the pipe, whether it answered the question before or not; the
    question is the time it was asked at (`CLOCK_MONOTONIC`, one clock for both processes)."""
    done = threading.Event()

    def ask() -> None:
        while not done.wait(PROBE_S):
            os.write(pipe, struct.pack("q", time.monotonic_ns()))

    thread = threading.Thread(target=ask)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def drive(devices: list[Device]) -> None:
    """Every device's requests on the fixed schedule; a request that is late is sent at once."""
    import httpx

    errors: list[BaseException] = []
    started = time.perf_counter() + 0.5

    def at(moment: float) -> None:
        time.sleep(max(0.0, started + moment - time.perf_counter()))

    def run(index: int, device: Device) -> None:
        try:
            with httpx.Client(base_url=BASE, timeout=60) as client:
                for number, push in enumerate(device.pushes):
                    begin = number * ROUND_S
                    at(begin + BURST_S * index / len(devices))
                    pulled = client.get("/v1/device/pull", params={"cursor": device.cursor}, auth=device.auth)
                    device.answers[f"pull {pulled.status_code}"] += 1
                    at(begin + ROUND_S * (index + 1) / (len(devices) + 1))
                    pushed = client.post("/v1/device/outbox", json=push, auth=device.auth)
                    device.answers[f"push {pushed.status_code}"] += 1
                    for result in pushed.json().get("results", []):
                        device.answers[f"item {result['status']}"] += 1
        except BaseException as error:  # raised below, in the main thread
            errors.append(error)

    threads = [threading.Thread(target=run, args=(index, device)) for index, device in enumerate(devices)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]


def wait_for(ready: Callable[[], bool], process: subprocess.Popen[bytes], what: str, log: Path) -> None:
    deadline = time.monotonic() + 120
    while not ready():
        if process.poll() is not None or time.monotonic() > deadline:
            raise SystemExit(f"{what}; the end of the hub's log:\n{log.read_text(encoding='utf-8')[-3000:]}")
        time.sleep(0.1)


def healthy() -> bool:
    import httpx

    try:
        return httpx.get(f"{BASE}/v1/health", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


def measure(interval_ms: float, options: argparse.Namespace, units: int) -> Json:
    """One run at one interval."""
    from tests.platform.hub.conftest import hub_environ

    with fresh_database() as database, tempfile.TemporaryDirectory() as directory:
        devices = build_devices(database, options.devices, options.rounds)
        log, result, order = (Path(directory) / name for name in ("hub.log", "result.json", "order.json"))
        heard, asked = os.pipe()
        order.write_text(
            json.dumps(
                {
                    "environ": hub_environ(database, AGENT_HUB_PORT=PORT),
                    "interval_ms": interval_ms,
                    "work": options.work,
                    "units": units,
                    "threads": options.threads,
                    "stretches": options.stretches,
                    "result": str(result),
                    "questions": heard,
                }
            ),
            encoding="utf-8",
        )
        with log.open("wb") as sink:
            command = [sys.executable, __file__, "--serve", str(order)]
            hub = subprocess.Popen(command, stdout=sink, stderr=sink, pass_fds=[heard])
        os.close(heard)
        try:
            wait_for(healthy, hub, "the hub did not start", log)
            hub.send_signal(signal.SIGUSR1)
            with questions(asked):
                drive(devices)
                hub.send_signal(signal.SIGUSR2)
                wait_for(result.exists, hub, "the hub wrote no figures", log)
        finally:
            os.close(asked)
            hub.terminate()
            hub.wait(timeout=60)
        found: Json = json.loads(result.read_text(encoding="utf-8"))
        text = log.read_text(encoding="utf-8")
    requests: dict[str, list[float]] = {PULL: [], PUSH: []}
    for method, route, _status, ms in REQUEST.findall(text):
        if f"{method} {route}" in requests:
            requests[f"{method} {route}"].append(float(ms))
    answers: Counter[str] = Counter()
    for device in devices:
        answers.update(device.answers)
    expected = options.devices * options.rounds
    if any(len(values) != expected for values in requests.values()) or answers["push 200"] != expected:
        raise SystemExit(f"not every request was answered and measured: {dict(answers)}")
    return {**found, "requests_ms": requests, "answers": dict(answers), "hub_stall_lines": text.count("hub.stall ")}


def slowest(values: list[float]) -> str:
    """The largest value and how many are over the budget."""
    return f"{max(values):.1f} ms ({sum(value > BUDGET_MS for value in values)} of {len(values)})"


def figures(run: Json) -> dict[str, str]:
    """The rows of one run in the table."""
    used = run["connections_in_use"]
    return {
        "pull, slowest request (over 100 ms)": slowest(run["requests_ms"][PULL]),
        "outbox, slowest request (over 100 ms)": slowest(run["requests_ms"][PUSH]),
        "event loop, longest stall asked from outside (over 100 ms)": slowest(run["loop_stall_ms"]),
        "event loop, longest stall asked by a thread of the hub (over 100 ms)": slowest(run["loop_lag_ms"]),
        "device connections in use, most (mean)": f"{max(used)} of {run['pool_max']} ({sum(used) / len(used):.2f})",
        "borrowers that waited (all waits)": f"{run['borrowers_waited']} ({run['borrowers_wait_ms']} ms)",
        "CPU of the hub process": f"{run['cpu_s']:.2f} s in {run['seconds']:.1f} s",
        "involuntary context switches": f"{run['involuntary_switches']:,}",
        "voluntary context switches": f"{run['voluntary_switches']:,}",
    }


def report(runs: list[Json]) -> None:
    """The table of the runs, and every request over the budget with its figure."""
    columns = [figures(run) for run in runs]
    print("| Figure | " + " | ".join(f"{run['switch_interval_ms']:g} ms" for run in runs) + " |")
    print("| --- |" + " --- |" * len(runs))
    for name in columns[0]:
        print(f"| {name} | " + " | ".join(column[name] for column in columns) + " |")
    for run in runs:
        for route in (PULL, PUSH):
            slow = sorted((value for value in run["requests_ms"][route] if value > BUDGET_MS), reverse=True)
            print(f"\n{run['switch_interval_ms']:g} ms, {route} over 100 ms: {' '.join(map(str, slow)) or 'none'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="the served hub at several switch intervals")
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--intervals-ms", type=float, nargs="+", default=[5.0, 0.2])
    parser.add_argument("--work", choices=sorted(WORK), default="python")
    parser.add_argument("--stretch-ms", type=float, default=67.0)
    parser.add_argument("--stretches", type=int, default=60, help="per thread")
    parser.add_argument("--threads", type=int, default=3)
    parser.add_argument("--devices", type=int, default=12)
    parser.add_argument("--rounds", type=int, default=24)
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.serve is not None:
        return serve(json.loads(options.serve.read_text(encoding="utf-8")))
    if options.devices < 2:
        parser.error("--devices must be at least 2")
    units = units_for(options.work, options.stretch_ms)
    print(
        f"work={options.work} threads={options.threads} stretches={options.stretches}"
        f" stretch_ms={options.stretch_ms:g} units={units} devices={options.devices} rounds={options.rounds}"
        f" cpus={os.cpu_count()}\n",
        flush=True,
    )
    runs = [measure(interval, options, units) for interval in options.intervals_ms]
    if options.out is not None:
        options.out.write_text(json.dumps({"units": units, "runs": runs}), encoding="utf-8")
    report(runs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
