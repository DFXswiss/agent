# agent-resources: cpus=1
"""The slowest single request and statement of the two bar charts "Token use per hour" (ADR-2880, ADR-1191 section 2).

    AGENT_HUB_TEST_POSTGRES=postgresql://postgres:...@127.0.0.1:5432/postgres \\
        python docs/platform/measurements/usage-days/measure.py <sessions at a time> [report file [<mode>]]

`<mode>` is `start`, `requests`, `behind`, `writes`, `profile`, `together`, `orders` or `load` (below).

90 days of 40 people on 40 subscriptions of the caller, beside 200 of another member the caller may use, which every
fetch checks again; `sessions` at a time: 10 give 259,200 five-minute rows per
source, 49 give 1,270,080. The hub is served by its own server (`HubServer`) with the served pool; the client is a
process of its own that signs its requests itself, so it takes neither the hub's interpreter nor its lock. It follows
the order of an answer without figures as the web and the agent tool do (SUB-HOURS-ORDER), with their pauses; every
reader asks for a span of its own, so no two share an order.
Every figure is the hub's own (`agent_hub.http.timing`), the largest of its case, never an average: the slowest request,
whether it leaves an order, asks for it or fetches its answer, and the slowest statement, that of the orders' thread
included. The time until a reader has the figures is the client's. A measurement that is not complete ends with an
error: a reader or a helper thread that failed, a planned answer that is missing, a number of requests at the hub that
is not the one the client sent, or a sample the hub could not take.

In this order: the migration on the stored rows beside a writer; both routes without a day row, the least a first pass
can leave; a first pass that is cut off after `CUT_SECONDS`, as `DAY_START_SECONDS` cuts it at more rows: both routes
then, and with one reader for at least `REPEATS` answers while the passes beside the requests sum the rest, as many at
rest, and the next start after such a pass; the job's whole first
pass, which runs before the hub serves, and every job of a start; both routes after it, for 24 hours, 7, 30 and 90 days
with one reader, with six and with ten at once, and their answers compared with the sums of the five-minute rows; both routes
while a late job left hours on both ends of the summed ones, with 30 days of use that was reported after the past
was summed, with a job that stood still for 30 hours or seven days, and with the late rows of 30 days of another
organization; with late rows; beside the job's passes and a writer of late rows; a push with and without the triggers, one and eight writers at once; the withdrawal of
a registration and its job, at rest and beside the job that sums; the deletion of a subscription. With `start` it ends
after the jobs of a start, with `requests` it leaves out what no request of the two routes needs (the migration, the
pushes, the withdrawal and the deletion), with `behind` it measures the state after the first pass and those of a job
that left hours or late rows alone, with `writes` it measures these alone, with `profile` what the time of an
answer over 90 days consists of, and with `together` how long a reader of the summary waits for its figures alone and
beside readers of the hours, whose orders the same thread makes. `together` also runs on a hub that makes the hours in
the request, for the comparison. With `orders` (PR-3672) it measures, after the first pass, the first request of an
order and its fetch apart for both routes of the hours and the summary over 1 and 5 hours, 24 hours, 7, 30 and 90 days
(`orders_apart`). With `load` (PR-3672) it measures, after the first pass, what of a request of these routes is not
in the database while pages of several users read them at once, alone and beside threads that only compute (`load`).
"""

# ruff: noqa: PLC0415
# (a measurement script, outside the linted paths of the Makefile like `outbox-push/`)

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from hashlib import sha256


def client(port: int) -> None:
    """The client's process: one thread and connection per reader, its reads one after the other, each until its figures
    are there. It hashes the answers once all are read: on one core its work would count as the hub's."""
    from base64 import urlsafe_b64encode
    from secrets import token_bytes

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    given = json.loads(sys.stdin.readline())
    readers, pauses = given["readers"], given["pauses"]
    private = serialization.load_pem_private_key(given["private"].encode(), None)
    answers: list[list[tuple[str, int, bytes, float, int]]] = [[] for _ in readers]
    gate = threading.Barrier(len(readers))
    # `apart` (`orders_apart`): every reader sends its first request, then all wait until the measuring process has
    # taken the hub's figures of these alone, and then they fetch the figures of their orders
    apart = bool(given.get("apart"))
    half, go = threading.Barrier(len(readers) + 1), threading.Event()
    failed: list[tuple[int, BaseException]] = []

    def text(raw: bytes) -> str:
        return urlsafe_b64encode(raw).rstrip(b"=").decode()

    def signed(target: str) -> dict[str, str]:
        nonce = text(token_bytes(16))
        lines = ("agent-request-v1", given["key"], "GET", given["host"], target, given["time"], nonce)
        named = "\n".join((*lines, sha256(b"").hexdigest())).encode()
        r, s = utils.decode_dss_signature(private.sign(named, ec.ECDSA(hashes.SHA256())))
        return {
            "Agent-Key": given["key"],
            "Agent-Time": given["time"],
            "Agent-Nonce": nonce,
            "Agent-Signature": text(r.to_bytes(32, "big") + s.to_bytes(32, "big")),
        }

    def read(number: int) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        connection.connect()
        gate.wait()
        for path in readers[number]:
            begun, target, asked = time.perf_counter(), path, 0
            for turn in range(200):
                asked += 1
                connection.request("GET", target, headers=signed(target))
                answer = connection.getresponse()
                body = answer.read()
                # an answer without figures is short; a long one is not parsed here, which would cost the hub's core
                order = json.loads(body).get("order") if len(body) < 1000 else None
                if apart and turn == 0:
                    half.wait()
                    go.wait()
                if order is None:
                    break
                time.sleep(pauses[min(turn, len(pauses) - 1)])
                # a route that leaves an order only when asked names `order=new` in its first request (`USAGE`)
                fetched = f"order={order['id']}"
                target = path.replace("order=new", fetched) if "order=new" in path else f"{path}&{fetched}"
            took = (time.perf_counter() - begun) * 1000
            answers[number].append((path, answer.status if order is None else 0, body, took, asked))
        connection.close()

    def reader(number: int) -> None:
        try:
            read(number)
        except BaseException as error:
            failed.append((number, error))
            gate.abort()  # nobody waits for a reader that does not come
            half.abort()

    threads = [threading.Thread(target=reader, args=(number,)) for number in range(len(readers))]
    for thread in threads:
        thread.start()
    if apart:
        try:
            half.wait()
            print("firsts", flush=True)
            sys.stdin.readline()
        except threading.BrokenBarrierError:
            pass
        go.set()
    for thread in threads:
        thread.join()
    if failed:  # the first one is the cause: the others only found the gate broken
        number, error = failed[0]
        raise RuntimeError(f"reader {number} failed, {len(failed)} in all") from error
    found = [
        (path, status, sha256(body).hexdigest(), json.loads(body).get("prepared", True), took, asked)
        for read_ in answers
        for path, status, body, took, asked in read_
    ]
    json.dump(found, sys.stdout)


if __name__ == "__main__" and sys.argv[1:2] == ["client"]:
    client(int(sys.argv[2]))
    sys.exit(0)

import gc  # noqa: E402
import importlib  # noqa: E402
import inspect  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
from collections import Counter  # noqa: E402
from collections.abc import Callable, Iterator  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from datetime import timedelta  # noqa: E402
from pathlib import Path  # noqa: E402
from statistics import median  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from typing import Any  # noqa: E402
from urllib.parse import urlencode  # noqa: E402
from uuid import UUID  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

import pytest  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

from agent_core import signing  # noqa: E402
from agent_core.record.connection import parse_connection_string  # noqa: E402
from agent_hub.auth import jobs as auth_jobs  # noqa: E402
from agent_hub.cli import SWITCH_INTERVAL_S  # noqa: E402
from agent_hub.crypto.encoding import format_time  # noqa: E402
from agent_hub.db.pool import open_served_pool, transaction  # noqa: E402
from agent_hub.http import limits, timing  # noqa: E402
from agent_hub.jobs import check_jobs  # noqa: E402
from agent_hub.registry import JOBS, concat_sequences  # noqa: E402
from agent_hub.subscriptions import history, hours, jobs, tokens, usagedays  # noqa: E402
from agent_hub.subscriptions.outbox import slot_of  # noqa: E402
from tests.platform.hub.auth.authenticator import FakeBrowser, seed_invite  # noqa: E402
from tests.platform.hub.quiet import quiet  # noqa: E402
from tests.platform.hub.stream.support import PUBLIC_HOST, free_port, live_hub  # noqa: E402
from tests.platform.hub.usage import (  # noqa: E402
    test_subscription_usage,
    test_usage_days,
    test_usage_days_timing,
)

SPANS = {"24 h": 1, "7 d": 7, "30 d": 30, "90 d": 90}
MINUTES = ("0", "30", "45")
OLD = ("hub.token_usage", "hub.subscription_usage", "hub.credential", "hub.subscription_use")
NEW = tuple(table for table in test_usage_days_timing.TABLES if table not in OLD)
MARK = "hub.usage_day_fill"
MIGRATION = Path(usagedays.__file__).parents[1] / "db" / "migrations" / "20261226115432_usage_day.sql"
ROUTES = {"workspace": test_usage_days_timing.ORG_ROUTE, "caller": test_usage_days_timing.ME_ROUTE}
SUMMARY = "summary"
USAGE = "usage"
"""`GET /v1/me/subscriptions/usage` with `period=range` and `order` (SUB-USAGE-ORDER), only in `orders_apart`."""
OWNERS = {
    "workspace": (ROUTES["workspace"], "task org.usage.hours"),
    "caller": (ROUTES["caller"], "task me.subscriptions.usage.hours"),
    SUMMARY: ("GET /v1/me/subscriptions/summary", "task me.subscriptions.summary"),
}
"""The owners of the statements of a route: its requests and its orders (`agent_hub.subscriptions.orders.Scope`)."""
APART = {**OWNERS, USAGE: ("GET /v1/me/subscriptions/usage", "task me.subscriptions.usage")}
"""The routes of `orders_apart` with their owners."""
PAUSES = (0.1, 0.15, 0.25, 0.4, 0.5)
"""The clients' pauses before they ask for the figures again (`agent_platform.subsummary.ORDER_PAUSES`)."""
SHORT = (0.01,)
"""The pauses of the long repetitions, which count requests and not the wait."""
READERS = (1, 6, 10)
REPEATS = 2_000
CUT_SECONDS = 2.0
"""When the first pass of `cut_off` ends: 90 days take it longer at either volume."""
LINES: list[str] = []


def say(text: str) -> None:
    print(text, flush=True)
    LINES.append(text)


class Helper(threading.Thread):
    """A thread beside the readers; what it raised is raised again by `join`, so no measurement goes on as if it had
    run. It never keeps the process alive."""

    def __init__(self, target: Callable[..., None], *args: Any) -> None:
        super().__init__(daemon=True)
        self.work, self.given, self.error = target, args, None

    def run(self) -> None:
        try:
            self.work(*self.given)
        except BaseException as error:
            self.error = error

    def join(self, timeout: float | None = None) -> None:
        super().join(timeout)
        if self.error is not None:
            raise RuntimeError("a thread beside the readers failed") from self.error


class Fixtures:
    """The fixtures of the usage suite outside pytest: each made once, by the names of its arguments."""

    def __init__(self, **given: Any) -> None:
        self.made: dict[str, Any] = given
        self.open: list[Any] = []
        self.modules = [
            importlib.import_module(f"tests.platform.hub.{name}")
            for name in ("usage.conftest", "operations.conftest", "outbox.conftest", "conftest")
        ]

    def get(self, name: str) -> Any:
        if name not in self.made:
            found = next(getattr(module, name) for module in self.modules if hasattr(module, name))
            function = found._get_wrapped_function() if hasattr(found, "_get_wrapped_function") else found.__wrapped__
            value = function(**{needed: self.get(needed) for needed in inspect.signature(function).parameters})
            if inspect.isgenerator(value):
                self.open.append(value)
                value = next(value)
            self.made[name] = value
        return self.made[name]

    def close(self) -> None:
        for generator in reversed(self.open):
            next(generator, None)


@dataclass
class Case:
    """The slowest request and statement of a case at the hub (ms), its requests and how many of them were over 100 ms,
    and the time until each reader had the figures (ms)."""

    request: float
    statement: float
    requests: int
    over: int
    waits: list[float]


class Bench:
    def __init__(self, fixtures: Fixtures, live: Any) -> None:
        self.live = live
        self.meter = fixtures.get("meter")
        self.database = fixtures.get("migrated_db")
        self.clock = fixtures.get("clock")
        key = live.keys.session(UUID(str(self.meter.scene.writer.id)))
        # the private key of the test's session: the client process signs its requests itself
        private = next(cell.cell_contents for cell in key.sign.__closure__)
        pem, pkcs8 = serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8
        self.signer = {
            "key": key.key_id,
            "private": private.private_bytes(pem, pkcs8, serialization.NoEncryption()).decode(),
            "host": PUBLIC_HOST,
        }
        self.paths = {
            SUMMARY: "/v1/me/subscriptions/summary",
            "workspace": f"/v1/orgs/{self.meter.desk.org}/usage/hours",
            "caller": "/v1/me/subscriptions/usage/hours",
            USAGE: "/v1/me/subscriptions/usage",
        }
        self.kept: dict[str, str] = {}
        self.lacking = 0
        self.whole = 0
        self.over: list[str] = []
        self.fixed = True

    def target(self, route: str, span: str, reader: int, number: int) -> str:
        """The read `number` of `reader`: its span begins a second later per reader, so its order is its own while the
        hours, and so the work, are the same."""
        since = format_time(self.clock() - timedelta(days=SPANS[span]) + timedelta(seconds=reader))
        until = format_time(self.clock())
        if route == SUMMARY:
            return f"{self.paths[route]}?{urlencode({'since': since, 'until': until, 'step': '21600'})}"
        minute = MINUTES[(reader + number) % len(MINUTES)]
        return f"{self.paths[route]}?{urlencode({'since': since, 'until': until, 'minute': minute})}"

    def serve(self, work: dict[str, list[list[str]]], pauses: tuple[float, ...] = PAUSES) -> dict[str, Case]:
        """The readers of `work` per route, all at once: the case of each route."""
        # the hub's clock stands still, so a key's allowance of requests per minute never fills up again
        limits.PER_MINUTE["session"] = 10_000_000
        readers = [reads for of_route in work.values() for reads in of_route]
        given = {**self.signer, "time": signing.format_time(int(self.clock().timestamp())), "pauses": pauses}
        timing.TIMINGS = figures = timing.Timings()
        command = [sys.executable, "-I", str(Path(__file__).resolve()), "client", str(self.live.port)]
        text = json.dumps({**given, "readers": readers})
        done = subprocess.run(command, input=text, stdout=subprocess.PIPE, text=True, check=True)
        answers = json.loads(done.stdout)
        planned = Counter(path for reads in readers for path in reads)
        missing = planned - Counter(path for path, *_ in answers)
        if missing or len(answers) != planned.total():
            sys.exit(f"{len(answers)} answers of {planned.total()} planned; missing: {sorted(missing)[:3]}")
        asked: Counter[str] = Counter()
        waits: dict[str, list[float]] = {route: [] for route in work}
        for path, status, digest, whole, took, requests in answers:
            if status != 200:
                sys.exit(f"{path}: status {status}")
            asked[next(name for name, known in self.paths.items() if path.startswith(f"{known}?"))] += requests
            route = next(name for name, known in self.paths.items() if path.startswith(f"{known}?"))
            waits[route].append(took)
            if route == SUMMARY:
                continue
            if not whole:  # it says that it lacks hours, and which ones changes while the job sums
                self.lacking += 1
                continue
            self.whole += 1
            if self.kept.setdefault(path, digest) != digest and self.fixed:
                self.over.append(f"OTHER FIGURES: {path}")
        snapshot, found = self.samples(figures, asked), {}
        for route in work:
            owners = OWNERS[route]
            [requests] = [kept for kept in snapshot.routes if f"{kept.method} {kept.route}" == owners[0]]
            statement = max(kept.largest for kept in snapshot.statements if kept.owner in owners)
            found[route] = Case(requests.largest * 1000, statement * 1000, requests.count, requests.over, waits[route])
        return found

    def samples(self, figures: timing.Timings, asked: Counter[str]) -> timing.Snapshot:
        """The hub's samples, complete: one of every request the client sent per route, and none that failed. The hub
        takes the sample of a request after its last byte, so the last ones may come a moment after the client left."""
        until = time.monotonic() + 5
        while True:
            snapshot = figures.snapshot()
            taken = {f"{kept.method} {kept.route}": kept.count for kept in snapshot.routes}
            counts = {route: taken.get(APART[route][0], 0) for route in asked}
            if counts == asked and not snapshot.failures:
                return snapshot
            if snapshot.failures or time.monotonic() > until:
                sys.exit(f"requests sent {dict(asked)}, sampled {counts}, {snapshot.failures} samples failed")
            time.sleep(0.01)

    def read(self, route: str, span: str, readers: int, each: int, pauses: tuple[float, ...] = PAUSES) -> Case:
        """One case: `readers` at once, `each` answers per reader."""
        reads = [[self.target(route, span, reader, number) for number in range(each)] for reader in range(readers)]
        return self.serve({route: reads}, pauses)[route]

    def cases(self, phase: str, one: int, several: int) -> None:
        """Every span of both routes."""
        self.lacking = self.whole = 0
        for route in ROUTES:
            for span in SPANS:
                for readers in READERS:
                    self.row(
                        phase, route, span, readers, self.read(route, span, readers, one if readers == 1 else several)
                    )
        say(f"{phase}: {self.whole} answers whole, {self.lacking} say that they lack hours")

    def row(self, phase: str, route: str, span: str, readers: int, case: Case) -> None:
        mark = "" if max(case.request, case.statement) <= 100 else f" OVER ({case.over} requests)"
        say(
            f"| {phase} | {route} | {span} | {readers} | {len(case.waits)} | {case.requests} | {case.request:.1f}"
            f" | {case.statement:.1f} | {median(case.waits):.0f} / {max(case.waits):.0f} |{mark}"
        )

    def marks(self) -> list[tuple[Any, ...]]:
        return self.meter.rows(f"SELECT source, folded_from <= fill_to, folded_from::text FROM {MARK} ORDER BY 1")


def migration(bench: Bench) -> None:
    """The migration again on the stored rows, beside a writer of a new row every few ms."""
    database = bench.database
    with database.admin() as admin:
        admin.execute("DROP TRIGGER token_usage_late ON hub.token_usage")
        admin.execute("DROP TRIGGER subscription_usage_late ON hub.subscription_usage")
        admin.execute("DROP FUNCTION hub.token_usage_late(), hub.subscription_usage_late()")
        admin.execute(f"DROP TABLE {', '.join((*NEW, MARK))}")
    stop, waits = threading.Event(), []

    def write() -> None:
        with database.connect(database.writer_role, autocommit=True) as connection:
            number = 0
            while not stop.is_set():
                begun = time.perf_counter()
                connection.execute(tokens.UPSERT, push(bench, 1000 + number, bench.clock(), far=True))
                waits.append((time.perf_counter() - begun) * 1000)
                number += 1
                time.sleep(0.002)

    thread = Helper(write)
    thread.start()
    time.sleep(0.5)
    text = MIGRATION.read_text(encoding="utf-8").replace("{{", "{").replace("}}", "}")
    text = text.replace("{writer}", f'"{database.writer_role}"')
    longest, whole = 0.0, time.perf_counter()
    with database.connect(database.owner_role) as owner:
        for statement in statements(text):
            begun = time.perf_counter()
            owner.execute(statement)
            longest = max(longest, (time.perf_counter() - begun) * 1000)
    took = (time.perf_counter() - whole) * 1000
    time.sleep(0.2)
    stop.set()
    thread.join()
    say(
        f"migration: {took:.1f} ms in all, slowest statement {longest:.1f} ms; a writer beside it waited at most {max(waits):.1f} ms"
    )
    with database.admin() as admin:
        admin.execute("DELETE FROM hub.token_usage WHERE model_id = 'far'")


def statements(text: str) -> list[str]:
    """The statements of the file; a function's body between `$$` stays whole."""
    lines = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    found, inside, current = [], False, ""
    for number, part in enumerate(lines.split("$$")):
        inside = number % 2 == 1
        if inside:
            current += f"$${part}$$"
            continue
        *ended, rest = part.split(";")
        for piece in ended:
            found.append(current + piece)
            current = ""
        current += rest
    return [statement for statement in found if statement.strip()]


def push(bench: Bench, number: int, at: Any, *, far: bool = False) -> tuple[Any, ...]:
    """The parameters of a `usage` item's row (`tokens.UPSERT`): one session per number, one person for all."""
    session = f"00000000-0000-7000-8000-{number:012x}"
    writer = bench.meter.scene.writer.id
    return slot_of(at), session, bench.meter.desk.org, writer, "pool", "far" if far else "model", 1, 10, 10, 10, 10, 0


FILL_PASSES = 20
"""How often `fill` runs the first pass at most: one ends after `jobs.DAY_START_SECONDS`, and a disk whose every flush
is late (`FLUSH_MS` of the test VM) needs several for the whole past."""


def fill(bench: Bench) -> None:
    """The job's first pass, by its own function: nothing runs beside it, as before the hub serves; again until the past
    is summed, at most `FILL_PASSES` times, so the measurement after it reads no hours the job still sums."""
    timing.TIMINGS = figures = timing.Timings()
    begun, steps = time.perf_counter(), 0
    for _pass in range(FILL_PASSES):
        steps += jobs.start_usage_days(bench.live.app.state.hub)
        if all(done for _source, done, _at in bench.marks()):
            break
    took = time.perf_counter() - begun
    slowest = max(figures.snapshot().statements, key=lambda kept: kept.largest)
    say(
        f"first pass: {took:.1f} s, {steps} steps, slowest statement {slowest.largest * 1000:.1f} ms: {slowest.shape.text[:60]}"
    )
    say(f"the past is summed: {'yes' if all(done for _source, done, _at in bench.marks()) else 'NO'}")


def cut(bench: Bench) -> None:
    """The state right after a first pass that ended after `CUT_SECONDS`."""
    with bench.database.admin() as admin:
        admin.execute(f"TRUNCATE {', '.join((*NEW, MARK))}")
    whole, jobs.DAY_START_SECONDS = jobs.DAY_START_SECONDS, CUT_SECONDS
    begun = time.perf_counter()
    steps = jobs.start_usage_days(bench.live.app.state.hub)
    jobs.DAY_START_SECONDS = whole
    left = bench.meter.rows(f"SELECT source, (folded_from - fill_to)::text FROM {MARK} ORDER BY 1")
    say(f"a first pass cut off: {time.perf_counter() - begun:.1f} s, {steps} steps; not summed: {left}")


def spread(word: str, found: list[Case]) -> None:
    """The slowest requests and statements of many cases, one of each per case, and how many requests of all were over
    the bound."""
    answers, requests = sum(len(case.waits) for case in found), sum(case.requests for case in found)
    most = sorted((case.request for case in found), reverse=True)[:5]
    longest = sorted((case.statement for case in found), reverse=True)[:5]
    say(
        f"  {word}: {answers} answers, {requests} requests, {sum(case.over for case in found)} of them over 100 ms;"
        f" slowest requests {', '.join(f'{ms:.1f}' for ms in most)} ms,"
        f" slowest statements {', '.join(f'{ms:.1f}' for ms in longest)} ms"
    )


def cut_off(bench: Bench) -> None:
    """Requests while the past is only partly summed, and how long that lasts: beside the passes of the hub, and with
    the hub's next start."""
    cut(bench)
    bench.cases("cut off", 30, 10)
    hub = bench.live.app.state.hub

    def job() -> None:
        while jobs.sum_usage_days(hub):
            time.sleep(jobs.DAY_SECONDS)

    found: list[Case] = []
    bench.lacking = 0
    while 20 * len(found) < REPEATS:
        begun, thread = time.perf_counter(), Helper(job)
        thread.start()
        while thread.is_alive():
            found += [bench.read(route, "90 d", 1, 20, SHORT) for route in ROUTES]
        thread.join()
        say(f"beside the requests: summed after {time.perf_counter() - begun:.1f} s")
        if 20 * len(found) < REPEATS:
            cut(bench)
    spread(f"90 days with one reader beside the job ({bench.lacking} answers lack hours)", found)
    # as many again with nothing beside them: what the machine alone does to the slowest of so many
    count = len(found) // len(ROUTES)
    spread("as many at rest", [bench.read(route, "90 d", 1, 20, SHORT) for _ in range(count) for route in ROUTES])
    cut(bench)
    begun = time.perf_counter()
    steps = jobs.start_usage_days(hub)
    say(f"the next start: {time.perf_counter() - begun:.1f} s, {steps} steps")
    say(f"the past is summed: {'yes' if all(done for _source, done, _at in bench.marks()) else 'NO'}")
    with bench.database.admin() as admin:
        admin.execute(f"TRUNCATE {', '.join((*NEW, MARK))}")


def starts(bench: Bench) -> None:
    """Every job of a start once more: what a later start of the hub waits for."""
    for job in check_jobs(concat_sequences(JOBS)):
        if job.at_start:
            run = jobs.start_usage_days if job.name == "subscriptions.sum_usage_days" else job.run
            begun = time.perf_counter()
            run(bench.live.app.state.hub)
            say(f"at a later start, {job.name}: {(time.perf_counter() - begun) * 1000:.1f} ms")


def equal(bench: Bench) -> None:
    """The answers over 90 days are the sums of the five-minute rows, value for value, by the statements the hub had
    before its day rows (`test_usage_days`)."""
    caller, org = UUID(str(bench.meter.scene.writer.id)), UUID(str(bench.meter.desk.org))
    until, other = bench.clock(), 0
    with transaction(bench.meter.hub.pool) as connection:
        listed = hours.listed(connection, caller, None)
        for minute in map(int, MINUTES):
            query = hours.Query(hours.hour_of(until - timedelta(days=90), minute), until, minute, until)
            former = test_usage_days._written(test_usage_days._org_reference(connection, org, query))
            theirs = test_usage_days._me_reference(connection, caller, query, listed)
            other += tokens.answer(connection, org, query) != former
            other += hours.answer(connection, caller, query) != theirs
    say(f"90 days: {2 * len(MINUTES) - other} of {2 * len(MINUTES)} answers equal the sums of the five-minute rows")


@contextmanager
def moved(bench: Bench, change: str) -> Iterator[None]:
    """Both routes under other marks, which stand for a state of the job: the marks alone are moved, so the figures of
    such answers are none, and only their time counts."""
    before = bench.meter.rows(f"SELECT source, folded_from, folded_to, fill_to FROM {MARK}")
    with bench.database.admin() as admin:
        admin.execute(f"UPDATE {MARK} SET {change}")
    bench.fixed = False
    yield
    bench.fixed = True
    with bench.database.admin() as admin:
        for source, *marks in before:
            admin.execute(
                f"UPDATE {MARK} SET folded_from = %s, folded_to = %s, fill_to = %s WHERE source = %s", (*marks, source)
            )


def most(bench: Bench) -> None:
    """The states in which the most is not summed while the day rows hold nearly the whole span: a job that is late on
    both ends, 30 days of use reported after the past was summed, a job that stood still for 30 hours or for seven days,
    and the late rows of 30 days of use of another organization. The hours after the summed ones and the late rows an
    answer reads whole, in statements of `usagedays.RAW_HOURS` and `usagedays.LATE_PAGE`; the past the job sums."""
    late_job = "folded_from = fill_to + interval '2 days', folded_to = folded_to - interval '30 hours'"
    with moved(bench, late_job):
        bench.cases("a job that is late on both ends", 30, 10)
    with moved(bench, "folded_from = fill_to + interval '30 days', fill_to = fill_to + interval '30 days'"):
        bench.cases("30 days reported late", 30, 10)
    for word in ("30 hours", "7 days"):
        with moved(bench, f"folded_to = folded_to - interval '{word}'"):
            bench.cases(f"a job that stood still for {word}", 10, 3)
            alongside(bench, f"a job that stood still for {word}")
    foreign(bench)


def alongside(bench: Bench, word: str) -> None:
    """The summary's reader beside one of each route, whose orders the same thread makes, in the state `word`."""
    summary = [[bench.target(SUMMARY, "90 d", 0, number) for number in range(10)]]
    hours_ = {route: [[bench.target(route, "90 d", 0, number) for number in range(10)]] for route in ROUTES}
    for route, case in bench.serve({SUMMARY: summary, **hours_}).items():
        bench.row(f"summary beside two readers, {word}", route, "90 d", 1, case)


def foreign(bench: Bench) -> None:
    """The late rows of 30 days of use of another organization, by people and on a subscription the caller does not see:
    the answers over them are the bytes from before (`Bench.over`)."""
    unseen = test_subscription_usage._record(bench.meter, bench.meter.scene.reader, primary=False)
    with bench.database.admin() as admin:
        for table, key, value in (
            ("token_usage", "access", "u.access"),
            ("subscription_usage", "credential_id", f"'{unseen}'::uuid"),
        ):
            count = admin.execute(
                f"INSERT INTO hub.{table}_late (slot, org_id, user_id, {key}, tokens) SELECT u.slot, gen_random_uuid(),"
                f" gen_random_uuid(), {value}, 1 FROM hub.{table} u WHERE u.slot < %s AND u.slot >= %s",
                (bench.clock() - timedelta(hours=2), bench.clock() - timedelta(days=30)),
            ).rowcount
            say(f"late rows of another organization, {table}: {count}")
    quiet(bench.database, *NEW)
    bench.cases("late rows of another organization", 10, 3)
    alongside(bench, "late rows of another organization")
    say(f"answers equal beside them: {'no' if bench.over else 'yes'} ({len(bench.kept)} questions)")
    with bench.database.admin() as admin:
        admin.execute("TRUNCATE hub.token_usage_late, hub.subscription_usage_late")


def beside(bench: Bench) -> None:
    """Both routes while the job runs its passes, five times as often as in the hub, and a writer adds to summed hours
    all the time."""
    ended, passes, wrote = threading.Event(), [0, 0], [0]
    database, late = bench.database, bench.clock() - timedelta(hours=5)

    def job() -> None:
        while not ended.wait(jobs.DAY_SECONDS / 5):
            passes[1] += jobs.sum_usage_days(bench.live.app.state.hub)
            passes[0] += 1

    def write() -> None:
        with database.connect(database.writer_role, autocommit=True) as connection:
            while not ended.wait(0.02):
                connection.execute(tokens.UPSERT, push(bench, 500_000 + wrote[0] % 5, late))
                wrote[0] += 1

    threads = [Helper(job), Helper(write)]
    for thread in threads:
        thread.start()
    bench.cases("beside the job", 30, 10)
    ended.set()
    for thread in threads:
        thread.join()
    say(f"beside the readers: {passes[0]} passes of the job, {passes[1]} steps, {wrote[0]} late writes")


def database_seconds() -> float:
    """The processor time every process of the PostgreSQL servers of this machine used so far, ended ones included."""
    ticks = 0
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            name, fields = stat.read_text(encoding="utf-8").rsplit(")", 1)
        except OSError:  # it ended meanwhile; its parent counts it now
            continue
        if name.endswith("(postgres"):
            ticks += sum(int(value) for value in fields.split()[11:15])
    return ticks / os.sysconf("SC_CLK_TCK")


def machine_ticks() -> tuple[int, int]:
    """The ticks in which the processor of this machine had nothing to do, and all of them."""
    values = [int(value) for value in Path("/proc/stat").read_text(encoding="utf-8").split("\n", 1)[0].split()[1:9]]
    return values[3], sum(values)


def account(bench: Bench, word: str) -> None:
    """What the time of an answer over 90 days consists of (`profile`)."""
    for route in ROUTES:
        for readers, each in ((1, 120), (6, 40), (10, 24)):
            ended, waits = threading.Event(), Counter[str]()

            def sample(ended: threading.Event = ended, waits: Counter[str] = waits) -> None:
                with bench.database.admin() as admin:
                    while not ended.wait(0.02):
                        for (event,) in admin.execute(
                            "SELECT coalesce(wait_event_type || ':' || wait_event, 'none') FROM pg_stat_activity"
                            " WHERE state = 'active' AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
                        ).fetchall():
                            waits[event] += 1

            bench.read(route, "90 d", readers, 2)  # the warm-up, not counted
            idle, whole = machine_ticks()
            hub, database, client_ = time.process_time(), database_seconds(), os.times()
            begun = time.perf_counter()
            case, count = bench.read(route, "90 d", readers, each, SHORT), readers * each
            took = time.perf_counter() - begun
            used = os.times()
            spent = (
                time.process_time() - hub,
                database_seconds() - database,
                used.children_user + used.children_system - client_.children_user - client_.children_system,
            )
            now_idle, now_whole = machine_ticks()
            # the same again beside a look at what the statements wait for, which costs time of its own
            thread = Helper(sample)
            thread.start()
            bench.read(route, "90 d", readers, each, SHORT)
            ended.set()
            thread.join()
            parts = " + ".join(f"{part * 1000 / count:.1f}" for part in spent)
            say(
                f"| {word} | {route} | {readers} | {count} | {case.request:.1f} / {case.statement:.1f} | {took * 1000 / count:.1f}"
                f" | {parts} | {100 * (now_idle - idle) / (now_whole - whole):.1f} % | {dict(waits.most_common(4))} |"
            )


def profile(bench: Bench) -> None:
    """What the time of an answer consists of, its orders and all requests for it included: per case the wall time of the
    machine per answer, the processor time per answer of the hub, the database and the client, how much of the processor
    nobody used, and what the running statements waited for. When the parts add up to the wall time and nothing is idle,
    an answer waits only for the processor that the others use."""
    say("| state | route | readers | answers | slowest request / statement ms | wall ms per answer |")
    say("|  | hub + database + client ms of processor per answer | idle | waits of the statements |")
    account(bench, "all summed")
    with moved(bench, "folded_from = fill_to + interval '30 days', fill_to = fill_to + interval '30 days'"):
        account(bench, "30 days reported late")
    cut(bench)
    ended = threading.Event()

    def job() -> None:
        while not ended.wait(jobs.DAY_SECONDS):
            jobs.sum_usage_days(bench.live.app.state.hub)

    thread = Helper(job)
    bench.fixed = False
    thread.start()
    account(bench, "beside the job that sums the past")
    left = [source for source, done, _at in bench.marks() if not done]
    ended.set()
    thread.join()
    say(f"the job summed until the last of them: {'yes' if left else 'NO'}")


def together(bench: Bench) -> None:
    """The summary's reader while others read the hours over 90 days: 40 subscriptions without samples, so the summary's
    own work is small and its wait shows that of the others."""
    summary = [[bench.target(SUMMARY, "90 d", 0, number) for number in range(30)]]
    for readers in (0, 1, 5):
        hours_ = {
            route: [[bench.target(route, "90 d", reader, number) for number in range(30)] for reader in range(readers)]
            for route in ROUTES
            if readers
        }
        for _ in range(3):
            for route, case in bench.serve({SUMMARY: summary, **hours_}).items():
                word = f"{2 * readers} readers of the hours" if readers else "alone"
                bench.row(f"one reader of the summary, {word}", route, "90 d", 1 if route == SUMMARY else readers, case)


FLUSHING = "thread subscription_orders.flush"
"""The owner of the statements of the orders' flushing thread (`agent_hub.subscriptions.orders._confirm_off`)."""
RANGES = {
    "1 h": timedelta(hours=1),
    "5 h": timedelta(hours=5),
    "24 h": timedelta(days=1),
    "7 d": timedelta(days=7),
    "30 d": timedelta(days=30),
    "90 d": timedelta(days=90),
}
"""The ranges of the page's charts (`orders_apart`)."""


class Made:
    """When each order of this process was left, and when the thread began and ended its work
    (`agent_hub.subscriptions.orders`), each by the order's own ID."""

    def __init__(self) -> None:
        from agent_hub.subscriptions import orders

        self.left: dict[str, float] = {}
        """When each order was left: the start of the `place` that made it, not of one that shared it."""
        self.taken: list[tuple[str, float, float]] = []
        place, make = orders.place, orders._make

        def placed(*args: Any, **kwargs: Any) -> Any:
            asked = time.perf_counter()
            order = place(*args, **kwargs)
            self.left.setdefault(order.id, asked)
            return order

        def made(order: Any, work: Any) -> None:
            begun = time.perf_counter()
            make(order, work)
            self.taken.append((order.id, begun, time.perf_counter()))

        orders.place, orders._make = placed, made

    def clear(self) -> None:
        self.left.clear()
        self.taken.clear()

    def figures(self) -> tuple[float, float]:
        """The longest wait of one order since `clear`, from its being left to the start of its own work, and the
        longest work (ms). Earlier orders and the clients' pauses before an order was left do not count in its wait; an
        order left before `clear` counts in neither."""
        own = [(begun - self.left[name], ended - begun) for name, begun, ended in self.taken if name in self.left]
        if not own:
            return 0.0, 0.0
        return max(waited for waited, _work in own) * 1000, max(work for _waited, work in own) * 1000


def orders_apart(bench: Bench) -> None:
    """PR-3672: per route and range the slowest single first request (it leaves the order and names no figure) and the
    slowest single fetch with `order`, apart, each with the slowest statement of its requests, and the slowest statement
    of the orders' work, with one reader and with ten at once. Then the longest time of one order from its being left
    to the start of its work by the thread (`Made.figures`), how long the thread made the longest one, and how long a
    reader waited until it had the figures, from its first request on."""
    made = Made()
    limits.PER_MINUTE["session"] = 10_000_000
    say("| route | range | readers | first request ms / its statement ms | fetch ms / its statement ms |")
    say("|  | slowest statement of the work ms | longest wait of one order / longest work ms | ms until the figures |")

    def target(route: str, span: str, reader: int) -> str:
        since = format_time(bench.clock() - RANGES[span] + timedelta(seconds=reader))
        until = format_time(bench.clock())
        if route == USAGE:  # the chosen span of the page "Usage", which names `order=new` (SUB-USAGE-ORDER)
            asked = {"period": "range", "since": since, "until": until, "order": "new"}
            return f"{bench.paths[route]}?{urlencode(asked)}"
        if route == SUMMARY:
            # the steps of the course as the page asks for them, at most `history.MAX_POINTS`
            bucket = history.SAMPLE_SECONDS
            step = str(-(-(int(RANGES[span].total_seconds()) // 360) // bucket) * bucket)
            return f"{bench.paths[route]}?{urlencode({'since': since, 'until': until, 'step': step})}"
        return f"{bench.paths[route]}?{urlencode({'since': since, 'until': until, 'minute': '0'})}"

    def slowest(snapshot: timing.Snapshot, owner: str) -> tuple[float, float]:
        found = [kept for kept in snapshot.routes if f"{kept.method} {kept.route}" == owner]
        statements = [kept.largest for kept in snapshot.statements if kept.owner == owner]
        return max((kept.largest for kept in found), default=0.0) * 1000, max(statements, default=0.0) * 1000

    def work_of(snapshot: timing.Snapshot, owner: str) -> float:
        return max((kept.largest for kept in snapshot.statements if kept.owner == owner), default=0.0) * 1000

    command = [sys.executable, "-I", str(Path(__file__).resolve()), "client", str(bench.live.port)]
    flushing: dict[str, tuple[int, float]] = {}
    # `APART`: the routes to measure, separated by commas (default all), e.g. only `usage` at a code without the others
    chosen = [name for name in (os.environ.get("APART") or ",".join(APART)).split(",") if name]
    for route, (owner, work_owner) in ((name, APART[name]) for name in chosen):
        for span in RANGES:
            for count in (1, 10):
                readers = [[target(route, span, reader)] for reader in range(count)]
                given = {**bench.signer, "time": signing.format_time(int(bench.clock().timestamp()))}
                given |= {"pauses": PAUSES, "readers": readers, "apart": True}
                made.clear()
                timing.TIMINGS = firsts = timing.Timings()
                client_ = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                assert client_.stdin is not None and client_.stdout is not None
                client_.stdin.write(json.dumps(given) + "\n")
                client_.stdin.flush()
                if client_.stdout.readline().strip() != "firsts":
                    sys.exit(f"{route} {span}: the client ended before its first requests")
                first_snapshot = bench.samples(firsts, Counter({route: count}))
                timing.TIMINGS = fetches = timing.Timings()
                client_.stdin.write("go\n")
                client_.stdin.flush()
                out, _ = client_.communicate()
                if client_.returncode != 0:
                    sys.exit(f"{route} {span}: the client failed")
                answers = json.loads(out)
                if len(answers) != count or any(item[1] != 200 for item in answers):
                    sys.exit(f"{route} {span}: answers {[(item[0], item[1]) for item in answers][:3]}")
                fetch_snapshot = bench.samples(fetches, Counter({route: sum(item[5] - 1 for item in answers)}))
                first, fetch = slowest(first_snapshot, owner), slowest(fetch_snapshot, owner)
                work = max(work_of(first_snapshot, work_owner), work_of(fetch_snapshot, work_owner))
                waited, longest = made.figures()
                figures = max(item[4] for item in answers)
                over = " OVER" if max(*first, *fetch, work) > 100 else ""
                say(
                    f"| {route} | {span} | {count} | {first[0]:.1f} / {first[1]:.1f} | {fetch[0]:.1f} / {fetch[1]:.1f}"
                    f" | {work:.1f} | {waited:.0f} / {longest:.0f} | {figures:.0f} |{over}"
                )
                for kept in (*first_snapshot.statements, *fetch_snapshot.statements):
                    if kept.owner == FLUSHING:
                        text, (number, largest) = kept.shape.text, flushing.get(kept.shape.text, (0, 0.0))
                        flushing[text] = (number + kept.count, max(largest, kept.largest * 1000))
    # the statements of the orders' flushing thread (PR-3672), outside every request: each within the bound, but for
    # its commit, which waits for the disk
    for text, (number, largest) in sorted(flushing.items()):
        over = " OVER" if largest > 100 else ""
        say(f"flushing thread: {number} x `{' '.join(text.split())[:90]}` at most {largest:.1f} ms{over}")


LOOPS: list[Any] = []
"""The event loop of the served hub, taken when its watch starts (`main`), for the probe of its lag (`load`)."""
PAGES = (1, 5, 10)
"""Pages of "My subscriptions" open at once (`load`): each reads the summary and both charts of the hours."""
BUSY = (0, 2)
"""Threads of the hub's process that only compute (`load`): the stand-in of the other work of a busy hub."""
CONTROL = "/v1/me"
"""A route of the same pages outside the orders (`load`): what it shows of the load is not the orders' doing."""


class Lines(logging.Handler):
    """The lines `hub.request` and `hub.slow` of the hub's measure (`agent_hub.http.timing`), as they are logged."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.found: list[tuple[str, tuple[Any, ...]]] = []

    def emit(self, record: logging.LogRecord) -> None:
        if isinstance(record.msg, str) and record.msg.startswith(("hub.request ", "hub.slow ")):
            self.found.append((record.msg.split()[0], tuple(record.args or ())))


class Lag(threading.Thread):
    """Asks the hub's event loop for an answer every 2 ms and keeps how long each took: the time a request's step waits
    for the loop."""

    def __init__(self, loop: Any) -> None:
        super().__init__(daemon=True)
        self.loop, self.stop, self.waits = loop, threading.Event(), [0.0]

    def run(self) -> None:
        while not self.stop.is_set():
            answered, asked = threading.Event(), time.perf_counter()

            def answer(asked: float = asked, answered: threading.Event = answered) -> None:
                self.waits.append((time.perf_counter() - asked) * 1000)
                answered.set()

            self.loop.call_soon_threadsafe(answer)
            answered.wait(5)
            time.sleep(0.002)


def computing(stop: threading.Event) -> None:
    """Pure computation until `stop`: it takes the interpreter as the work of other requests does."""
    total = 0
    while not stop.is_set():
        for number in range(2_000):
            total += number * number


def load(bench: Bench) -> None:
    """PR-3672, the requests of the hours and the summary over 100 ms although their statements are not: `pages` pages
    of "My subscriptions" at once, each with a reader of the summary and of both charts that reads every range twice as
    the web does, and one reader of `CONTROL` one request after the other; alone and beside `BUSY` threads that only
    compute. Per route from the hub's lines: the requests and those over 100 ms, the slowest with its time in the
    database, and of the requests over 30 ms the longest waits for a connection and for a worker thread and the longest
    rest (the request's own work in the interpreter and its waits for the loop and the interpreter); then the longest
    lag of the loop, the longest work of the orders' thread and the longest time of one order from its being left to the
    start of its work (`Made.figures`)."""
    made = Made()
    limits.PER_MINUTE["session"] = 10_000_000
    log = logging.getLogger(timing.LOGGER)
    lines, level, propagate = Lines(), log.level, log.propagate
    log.addHandler(lines)
    log.setLevel(logging.INFO)
    log.propagate = False
    timing.configure(slow_seconds=0.03)
    paths = {**bench.paths, "control": CONTROL}
    owners = {name: request for name, (request, _work) in OWNERS.items()} | {"control": f"GET {CONTROL}"}

    def target(route: str, span: str, reader: int) -> str:
        since = format_time(bench.clock() - RANGES[span] + timedelta(seconds=reader))
        until = format_time(bench.clock())
        if route == SUMMARY:
            bucket = history.SAMPLE_SECONDS
            step = str(-(-(int(RANGES[span].total_seconds()) // 360) // bucket) * bucket)
            return f"{bench.paths[route]}?{urlencode({'since': since, 'until': until, 'step': step})}"
        return f"{bench.paths[route]}?{urlencode({'since': since, 'until': until, 'minute': '0'})}"

    say("| pages | computing threads | route | requests | over 100 ms | slowest ms / its db ms |")
    say("|  | of those over 30 ms: longest wait for a connection / for a thread / longest rest ms |")
    command = [sys.executable, "-I", str(Path(__file__).resolve()), "client", str(bench.live.port)]
    try:
        for pages in PAGES:
            for busy in BUSY:
                readers = [
                    [target(route, span, page * 3 + number) for span in (*RANGES, *RANGES)]
                    for page in range(pages)
                    for number, route in enumerate(OWNERS)
                ]
                readers.append([CONTROL] * 40 * pages)
                given = {**bench.signer, "time": signing.format_time(int(bench.clock().timestamp()))}
                given |= {"pauses": PAUSES, "readers": readers}
                stop = threading.Event()
                helpers = [Helper(computing, stop) for _ in range(busy)]
                lag = Lag(LOOPS[-1])
                made.clear()
                lines.found.clear()
                for helper in (*helpers, lag):
                    helper.start()
                try:
                    done = subprocess.run(command, input=json.dumps(given), stdout=subprocess.PIPE, text=True)
                finally:
                    stop.set()
                    lag.stop.set()
                    for helper in helpers:
                        helper.join()
                    lag.join()
                if done.returncode != 0:
                    sys.exit(f"{pages} pages, {busy} computing: the client failed")
                answers = json.loads(done.stdout)
                if any(item[1] != 200 for item in answers):
                    sys.exit(f"{pages} pages: answers {[(item[0], item[1]) for item in answers if item[1] != 200][:3]}")
                asked: Counter[str] = Counter()
                for item in answers:
                    asked[next(name for name, known in paths.items() if item[0].split("?")[0] == known)] += item[5]
                until = time.monotonic() + 5
                while True:
                    counted = Counter(
                        name
                        for kind, args in list(lines.found)
                        if kind == "hub.request"
                        for name, owner in owners.items()
                        if f"{args[0]} {args[1]}" == owner
                    )
                    if counted == asked:
                        break
                    if time.monotonic() > until:
                        sys.exit(f"requests sent {dict(asked)}, logged {dict(counted)}")
                    time.sleep(0.01)
                for name, owner in owners.items():
                    of_route = [(kind, args) for kind, args in lines.found if f"{args[0]} {args[1]}" == owner]
                    requests = [args for kind, args in of_route if kind == "hub.request"]
                    slow = [args for kind, args in of_route if kind == "hub.slow"]
                    slowest = max(requests, key=lambda args: args[4])
                    over = sum(1 for args in requests if args[4] > 100)
                    pool = max((args[7] for args in slow), default=0.0)
                    thread = max((args[8] for args in slow), default=0.0)
                    rest = max((args[4] - args[5] - args[7] - args[8] for args in slow), default=0.0)
                    mark = " OVER" if over else ""
                    say(
                        f"| {pages} | {busy} | {name} | {len(requests)} | {over} | {slowest[4]:.1f} / {slowest[7]:.1f}"
                        f" | {pool:.1f} / {thread:.1f} / {rest:.1f} |{mark}"
                    )
                waited, longest = made.figures()
                say(
                    f"| {pages} | {busy} | loop lag longest / over 10 ms / probes | {max(lag.waits):.1f}"
                    f" / {sum(1 for wait in lag.waits if wait > 10)} / {len(lag.waits)} | orders' thread: longest"
                    f" wait of one order {waited:.0f} ms, longest work {longest:.0f} ms |"
                )
    finally:
        timing.configure(slow_seconds=timing.DEFAULT_SLOW_SECONDS)
        log.removeHandler(lines)
        log.setLevel(level)
        log.propagate = propagate


def writes(bench: Bench) -> None:
    """The slowest write (one transaction) of 400 per case, without and with the triggers."""
    database = bench.database

    def turn(name: str, writers: int, at: Any, base: int) -> None:
        took: list[float] = []

        def write(number: int) -> None:
            with database.connect(database.writer_role, autocommit=True) as connection:
                for turn_ in range(400 // writers):
                    values = push(bench, base + number * 1000 + turn_ % 5, at)
                    begun = time.perf_counter()
                    connection.execute(tokens.UPSERT, values)
                    took.append((time.perf_counter() - begun) * 1000)

        threads = [Helper(write, number) for number in range(writers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        say(
            f"push, {name}, {writers} at once: slowest {max(took):.1f} ms, median {sorted(took)[len(took) // 2]:.2f} ms"
        )

    now, late = bench.clock(), bench.clock() - timedelta(hours=5)
    for state in ("DISABLE", "ENABLE ALWAYS"):
        with database.admin() as admin:
            admin.execute(f"ALTER TABLE hub.token_usage {state} TRIGGER token_usage_late")
        word = "without the trigger" if state == "DISABLE" else "with it"
        for name, at in (("an hour not summed", now), ("a summed hour", late)):
            for writers in (1, 8):
                turn(f"{name}, {word}", writers, at, 100_000 if state == "DISABLE" else 900_000)
    meter = bench.meter
    timing.TIMINGS = figures = timing.Timings()
    primary = meter.rows(
        "SELECT id::text FROM hub.credential WHERE is_primary AND kind = 'claude_subscription' LIMIT 1"
    )[0][0]
    _task, session = meter.session("subscription")
    for number in range(60):
        at = meter.time(-600 if number % 2 else -18_000)
        found = test_subscription_usage._push(meter, session, primary, triggered_by=None, at=at)
        if found != ("ok", None):
            sys.exit(f"push: {found}")
    snapshot = figures.snapshot()
    for found in snapshot.routes:
        if "outbox" in found.route:
            say(
                f"{found.method} {found.route}: {found.count} pushes over the API, slowest {found.largest * 1000:.1f} ms"
            )
    slowest = max(snapshot.statements, key=lambda kept: kept.largest)
    say(f"  slowest statement {slowest.largest * 1000:.1f} ms: {slowest.shape}"[:300])
    for source in usagedays.SOURCES:
        begun = time.perf_counter()
        with transaction(meter.hub.pool) as connection:
            usagedays.step(connection, source, meter.hub.clock())
        say(f"step of the late rows, {source.name}: {(time.perf_counter() - begun) * 1000:.1f} ms")


def withdrawal(bench: Bench) -> None:
    """`DELETE /v1/me/registration` and its job: users without use, as nearly every unfinished registration is, and
    with a subscription of their own whose use is stored; at rest and while the job sums the whole past beside them. The
    statement that locks the mark also as #2880 had it."""
    hub = bench.meter.hub
    for kind in limits.PER_MINUTE:  # one client registers all of them, and the hub's clock stands still
        limits.PER_MINUTE[kind] = 10_000_000
    browser, rows_now = FakeBrowser(hub), auth_jobs.USER_ROWS
    always = "SELECT 1 FROM hub.usage_day_fill WHERE source = 'subscription_usage' FOR UPDATE"
    rows_before = tuple(always if "hub.usage_day_fill" in row and "FOR UPDATE" in row else row for row in rows_now)

    def made(count: int, use: int) -> list[Any]:
        found = []
        for _ in range(count):
            user = browser.register(seed_invite(hub))
            if use:
                record = test_subscription_usage._record(bench.meter, SimpleNamespace(id=user.user_id), primary=False)
                bench.meter.execute(
                    "INSERT INTO hub.subscription_usage (slot, session_id, org_id, user_id, credential_id, owner_id,"
                    " requests, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
                    " SELECT %s::timestamptz - s * interval '5 minutes', gen_random_uuid(), %s, %s, %s, %s, 1, 1, 1, 1, 1"
                    " FROM generate_series(1, %s) s",
                    slot_of(bench.clock()),
                    bench.meter.desk.org,
                    user.user_id,
                    record,
                    user.user_id,
                    use,
                )
            found.append(browser.client(browser.login(user)))
        while use and jobs.sum_usage_days(hub.app.state.hub, sleep=lambda _seconds: None):
            pass
        return found

    def largest(figures: timing.Timings) -> tuple[float, float, str]:
        snapshot = figures.snapshot()
        routes = [found.largest for found in snapshot.routes if "registration" in found.route]
        slowest = max(
            (kept for kept in snapshot.statements if "registration" in str(kept.owner) or not routes),
            key=lambda kept: kept.largest,
        )
        return max(routes, default=0.0) * 1000, slowest.largest * 1000, slowest.shape.text[:70]

    def requests(word: str, clients: list[Any], pause: float = 0.0) -> None:
        timing.TIMINGS = figures = timing.Timings()
        for client_ in clients:
            answer = client_.delete("/v1/me/registration")
            if answer.status_code != 200:
                sys.exit(f"withdrawal: {answer.status_code} {answer.text}")
            time.sleep(pause)
        request, statement, shape = largest(figures)
        say(
            f"DELETE /v1/me/registration, {word}: {len(clients)} requests, slowest {request:.1f} ms, slowest statement"
            f" {statement:.1f} ms: {shape}{' OVER' if request > 100 else ''}"
        )

    def release(word: str, count: int, use: int) -> None:
        made(count, use)
        with bench.database.admin() as admin:
            admin.execute(
                "UPDATE hub.invite SET registered_at = registered_at - interval '2 days' WHERE registered_user IS NOT NULL"
                " AND used_at IS NULL"
            )
        timing.TIMINGS = figures = timing.Timings()
        begun = time.perf_counter()
        released = auth_jobs.release_orphan_registrations(hub.app.state.hub)
        took = (time.perf_counter() - begun) * 1000
        _request, statement, shape = largest(figures)
        say(
            f"auth.orphan_registrations, {word}: {released} released in {took:.1f} ms, slowest statement"
            f" {statement:.1f} ms: {shape}"
        )

    requests("the warm-up, not counted", made(5, 0))
    requests("no use", made(40, 0))
    requests("50 five-minute rows of use", made(10, 50))
    requests("6,480 five-minute rows of use", made(3, 6_480))
    release("no use", 20, 0)
    release("6,480 five-minute rows of use", 1, 6_480)
    for word, statements_ in (("as #2880 had it", rows_before), ("as it is now", rows_now)):
        auth_jobs.USER_ROWS = statements_
        clients = made(40, 0)
        with bench.database.admin() as admin:
            admin.execute(f"TRUNCATE {', '.join((*NEW, MARK))}")
        ended = threading.Event()

        def job(ended: threading.Event = ended) -> None:
            while not ended.is_set() and jobs.sum_usage_days(hub.app.state.hub):
                pass

        thread = Helper(job)
        thread.start()
        time.sleep(0.5)
        requests(f"no use, beside the job that sums the past, {word}", clients, pause=0.1)
        ran = thread.is_alive()
        ended.set()
        thread.join()
        say(f"  the job summed until the last of them: {'yes' if ran else 'NO'}")
    auth_jobs.USER_ROWS = rows_now
    while jobs.sum_usage_days(hub.app.state.hub, sleep=lambda _seconds: None):
        pass


def deletion(bench: Bench) -> None:
    """The deletion of a subscription: the request with and without its day rows, and its statement, rolled back, in all
    and per foreign key."""
    further = (
        "SELECT id FROM hub.credential WHERE kind = 'claude_subscription' AND NOT is_primary AND owner_id = %s"
        " ORDER BY id LIMIT 7"
    )
    records = bench.meter.rows(further, bench.meter.scene.writer.id)
    for number, record in enumerate(records[:6]):
        word = "with its day rows"
        if number % 2:
            word = "without a day row, as before this change"
            with bench.database.admin() as admin:
                for days in usagedays.SUBSCRIPTION_USAGE.days:
                    admin.execute(f"DELETE FROM {days.table} WHERE credential_id = %s", record)
        timing.TIMINGS = figures = timing.Timings()
        answer = bench.meter.scene.writer.browser.delete(f"/v1/subscriptions/{record[0]}")
        if answer.status_code != 200:
            sys.exit(f"deletion: {answer.status_code} {answer.text}")
        snapshot = figures.snapshot()
        request, statement = (
            max(found.largest for found in kind) * 1000 for kind in (snapshot.routes, snapshot.statements)
        )
        say(f"DELETE /v1/subscriptions/{{id}} {word}: {request:.1f} ms, slowest statement {statement:.1f} ms")
    with bench.database.admin(autocommit=False) as admin:
        for record in records[6:]:
            counts = [
                admin.execute(f"SELECT count(*) FROM {table} WHERE credential_id = %s", record).fetchone()[0]  # type: ignore[index]
                for table in (
                    "hub.subscription_usage",
                    "hub.subscription_usage_org_day",
                    "hub.subscription_usage_person_day",
                )
            ]
            plan = admin.execute(
                f"EXPLAIN (ANALYZE, COSTS OFF) DELETE FROM hub.credential WHERE id = '{record[0]}'"
            ).fetchall()
            say(f"deletion of a subscription, rows (five minutes, per organization, per person) {counts}:")
            for (line,) in plan:
                if "Execution" in line or ("Trigger" in line and float(line.split("time=")[1].split()[0]) >= 1):
                    say(f"  {line.strip()}")
            admin.rollback()


def main() -> None:
    sessions = int(sys.argv[1])
    test_usage_days_timing.SESSIONS = sessions
    patch = pytest.MonkeyPatch()
    fixtures = Fixtures(monkeypatch=patch, switches=None)
    from tests.platform.hub.conftest import admin_params

    admin_params()
    from agent_hub import cli

    class Watch(cli.LoadWatch):
        def __init__(self, loop: Any, **given: Any) -> None:
            LOOPS.append(loop)
            super().__init__(loop, **given)

    patch.setattr(cli, "LoadWatch", Watch)
    pool = open_served_pool(parse_connection_string(fixtures.get("migrated_db").writer_url))
    fixtures.made["hub_pool"] = pool
    before = sys.getswitchinterval()
    try:
        meter = fixtures.get("meter")
        begun = time.perf_counter()
        test_usage_days_timing._seed(meter, fixtures.get("migrated_db"))
        rows = meter.rows(
            "SELECT (SELECT count(*) FROM hub.token_usage), (SELECT count(*) FROM hub.subscription_usage)"
        )
        say(f"== {sessions} sessions at a time: {rows[0]} rows, seeded in {time.perf_counter() - begun:.0f} s")
        sys.setswitchinterval(SWITCH_INTERVAL_S)
        # the helper waits only seconds for a start: the first pass is measured on its own (`fill`), not in this one
        whole, jobs.DAY_START_SECONDS = jobs.DAY_START_SECONDS, 0.0
        with live_hub(fixtures.get("hub"), free_port(0)) as live:
            jobs.DAY_START_SECONDS = whole
            bench, only = Bench(fixtures, live), sys.argv[3] if sys.argv[3:] else ""
            quiet(bench.database, *OLD)
            if only not in ("requests", "behind", "profile", "together", "load"):
                migration(bench)
            gc.collect()
            gc.freeze()
            quiet(bench.database, *OLD)
            if only == "writes":
                fill(bench)
                quiet(bench.database, *OLD, *NEW)
                writes(bench)
                withdrawal(bench)
                deletion(bench)
                return
            if only == "profile":
                fill(bench)
                quiet(bench.database, *OLD, *NEW)
                profile(bench)
                return
            say("| phase | route | span | readers | answers | requests | slowest request ms | slowest statement ms |")
            say("|  | ms until the figures are there, median / longest |")
            if only == "together":
                fill(bench)
                quiet(bench.database, *OLD, *NEW)
                together(bench)
                return
            for route in ROUTES:  # the warm-up of the hub, not measured
                bench.read(route, "24 h", 6, 5)
            if only in ("orders", "load"):
                fill(bench)
                quiet(bench.database, *OLD, *NEW)
                (orders_apart if only == "orders" else load)(bench)
                return
            if only == "behind":
                fill(bench)
                quiet(bench.database, *OLD, *NEW)
                bench.cases("after", 30, 10)
                alongside(bench, "after")
                equal(bench)
                most(bench)
                return
            with bench.database.admin() as admin:  # the start of the served hub left marks and rows
                admin.execute(f"TRUNCATE {', '.join((*NEW, MARK))}")
            bench.cases("no day rows", 30, 10)
            cut_off(bench)
            fill(bench)
            starts(bench)
            if only == "start":
                say(
                    f"answers equal in every state so far: {'no' if bench.over else 'yes'} ({len(bench.kept)} questions)"
                )
                return
            quiet(bench.database, *OLD, *NEW)
            bench.cases("after", 30, 10)
            for table in (*OLD[:2], *NEW):
                count = meter.rows(f"SELECT count(*) FROM {table}")[0][0]
                with bench.database.admin() as admin:
                    size = admin.execute(
                        "SELECT pg_size_pretty(pg_total_relation_size(%s::regclass))", (table,)
                    ).fetchone()
                say(f"  {table}: {count} rows, {size and size[0]}")
            say(
                f"whole answers equal in every state so far: {'no' if bench.over else 'yes'} ({len(bench.kept)} questions)"
            )
            for line in sorted(set(bench.over)):
                say(line)
            equal(bench)
            most(bench)
            bench.kept.clear()  # the late rows change the figures
            late = test_usage_days_timing._late(meter)
            say(f"slowest write of a summed slot {late:.1f} ms")
            bench.cases("late rows", 30, 10)
            bench.kept.clear()
            beside(bench)
            bench.over.clear()  # the writer changed the figures between two answers
            if only == "requests":
                return
            writes(bench)
            withdrawal(bench)
            deletion(bench)
    finally:
        sys.setswitchinterval(before)
        fixtures.close()
        pool.close()
        patch.undo()
        if sys.argv[2:]:
            Path(sys.argv[2]).write_text("\n".join(LINES) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
