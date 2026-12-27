# agent-resources: cpus=1
"""The slowest single request and statement of the two bar charts "Token use per hour" (ADR-2880, ADR-1191 section 2).

    AGENT_HUB_TEST_POSTGRES=postgresql://postgres:...@127.0.0.1:5432/postgres \\
        python docs/platform/measurements/usage-days/measure.py <sessions at a time> [report file [<mode>]]

`<mode>` is `start`, `requests`, `writes` or `profile` (below).

90 days of 40 people on 40 subscriptions of the caller, `sessions` at a time: 10 give 259,200 five-minute rows per
source, 49 give 1,270,080. The hub is served by its own server (`HubServer`) with the served pool; the client is a
process of its own that sends requests signed beforehand, so it takes neither the hub's interpreter nor its lock.
Every figure is the hub's own (`agent_hub.http.timing`), the largest of its case, never an average. The routes are read
with `partial`, as the web client asks (SUB-HOURS-PREPARED), and in the states that say so also without it, as every
other client asks: then the hub reads all that is not summed.

In this order: the migration on the stored rows beside a writer; both routes without a day row, the least a first pass
can leave; a first pass that is cut off after `CUT_SECONDS`, as `DAY_START_SECONDS` cuts it at more rows: both routes
then, and while the passes beside the requests sum the rest, and the next start after such a pass; the job's whole first
pass, which runs before the hub serves, and every job of a start; both routes after it, for 24 hours, 7, 30 and 90 days
with one reader and with six at once, and their answers compared with the sums of the five-minute rows; both routes
while a late job left hours on both ends of the summed ones, and with 30 days of use that was reported after the past
was summed; with late rows; beside the job's passes and a writer of late rows; a push with and without the triggers, one and eight writers at once; the withdrawal of
a registration and its job, at rest and beside the job that sums; the deletion of a subscription. With `start` it ends
after the jobs of a start, with `requests` it leaves out what no request of the two routes needs (the migration, the
pushes, the withdrawal and the deletion), with `writes` it measures these alone, and with `profile` what the time of a
request over 90 days consists of.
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
    """The client's process: one thread and connection per reader, its requests one after the other. It hashes the
    answers once all are read: on one core its work would count as the hub's."""
    readers = json.load(sys.stdin)
    answers: list[list[tuple[str, int, bytes]]] = [[] for _ in readers]
    gate = threading.Barrier(len(readers))

    def read(number: int) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        connection.connect()
        gate.wait()
        for path, headers in readers[number]:
            connection.request("GET", path, headers=headers)
            answer = connection.getresponse()
            answers[number].append((path, answer.status, answer.read()))
        connection.close()

    threads = [threading.Thread(target=read, args=(number,)) for number in range(len(readers))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    found = [
        (path, status, sha256(body).hexdigest(), json.loads(body).get("prepared", True))
        for read_ in answers
        for path, status, body in read_
    ]
    json.dump(found, sys.stdout)


if __name__ == "__main__" and sys.argv[1:2] == ["client"]:
    client(int(sys.argv[2]))
    sys.exit(0)

import gc  # noqa: E402
import importlib  # noqa: E402
import inspect  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
from collections import Counter  # noqa: E402
from collections.abc import Iterator  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from dataclasses import replace  # noqa: E402
from datetime import timedelta  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from typing import Any  # noqa: E402
from urllib.parse import urlencode  # noqa: E402
from uuid import UUID  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

import pytest  # noqa: E402

from agent_core.record.connection import parse_connection_string  # noqa: E402
from agent_hub.auth import jobs as auth_jobs  # noqa: E402
from agent_hub.cli import SWITCH_INTERVAL_S  # noqa: E402
from agent_hub.crypto.encoding import format_time  # noqa: E402
from agent_hub.db.pool import open_served_pool, transaction  # noqa: E402
from agent_hub.http import limits, timing  # noqa: E402
from agent_hub.jobs import check_jobs  # noqa: E402
from agent_hub.registry import JOBS, concat_sequences  # noqa: E402
from agent_hub.subscriptions import hours, jobs, tokens, usagedays  # noqa: E402
from agent_hub.subscriptions.outbox import slot_of  # noqa: E402
from tests.platform.hub.auth.authenticator import FakeBrowser, seed_invite  # noqa: E402
from tests.platform.hub.quiet import quiet  # noqa: E402
from tests.platform.hub.stream.support import browser_key, free_port, live_hub, signed_headers  # noqa: E402
from tests.platform.hub.usage import (  # noqa: E402
    test_subscription_usage,
    test_usage_days,
    test_usage_days_timing,
)

SPANS = {"24 h": 1, "7 d": 7, "30 d": 30, "90 d": 90}
MINUTES = ("0", "30", "45")
OLD = ("hub.token_usage", "hub.subscription_usage", "hub.credential")
NEW = tuple(table for table in test_usage_days_timing.TABLES if table not in OLD)
MARK = "hub.usage_day_fill"
MIGRATION = Path(usagedays.__file__).parents[1] / "db" / "migrations" / "20261226115432_usage_day.sql"
ROUTES = {"workspace": test_usage_days_timing.ORG_ROUTE, "caller": test_usage_days_timing.ME_ROUTE}
KEY_REQUESTS = 500
"""The requests of one browser session; the hub allows 600 a minute (`agent_hub.http.limits`)."""
CUT_SECONDS = 2.0
"""When the first pass of `cut_off` ends: 90 days take it longer at either volume."""
LINES: list[str] = []


def say(text: str) -> None:
    print(text, flush=True)
    LINES.append(text)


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


class Bench:
    def __init__(self, fixtures: Fixtures, live: Any) -> None:
        self.live = live
        self.meter = fixtures.get("meter")
        self.database = fixtures.get("migrated_db")
        self.clock = fixtures.get("clock")
        self.key = browser_key(self.meter.scene.writer)
        self.paths = {
            "workspace": f"/v1/orgs/{self.meter.desk.org}/usage/hours",
            "caller": "/v1/me/subscriptions/usage/hours",
        }
        self.kept: dict[str, str] = {}
        self.lacking = 0
        self.whole = 0
        self.over: list[str] = []
        self.fixed = True
        self.signed = 0
        self.partial = True
        """As the web client asks (SUB-HOURS-PREPARED); false: as every other client, whose answer misses nothing."""

    def request(self, route: str, span: str, number: int) -> tuple[str, dict[str, str]]:
        since = format_time(self.clock() - timedelta(days=SPANS[span]))
        query = {"since": since, "until": format_time(self.clock()), "minute": MINUTES[number % len(MINUTES)]}
        if self.partial:
            query["partial"] = "true"
        target = f"{self.paths[route]}?{urlencode(query)}"
        self.signed += 1
        if self.signed % KEY_REQUESTS == 0:  # the hub's clock stands still, so a key's allowance never fills up again
            self.key = self.live.keys.session(UUID(str(self.meter.scene.writer.id)))
        return target, signed_headers(self.key, self.clock, target)

    def read(self, route: str, span: str, readers: int, each: int) -> tuple[float, float, int]:
        """One case: the slowest request and the slowest statement of it at the hub (ms), and its requests."""
        work = [[self.request(route, span, reader + number) for number in range(each)] for reader in range(readers)]
        timing.TIMINGS = figures = timing.Timings()
        command = [sys.executable, "-I", str(Path(__file__).resolve()), "client", str(self.live.port)]
        done = subprocess.run(command, input=json.dumps(work), capture_output=True, text=True, check=True)
        snapshot = figures.snapshot()
        for path, status, digest, whole in json.loads(done.stdout):
            if status != 200:
                sys.exit(f"{path}: status {status}")
            if not whole:  # it says that it lacks hours, and which ones changes while the job sums
                self.lacking += 1
                continue
            self.whole += 1
            if self.kept.setdefault(path, digest) != digest and self.fixed:
                self.over.append(f"OTHER FIGURES: {path}")
        name = ROUTES[route]
        request = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == name)
        statement = max(found.largest for found in snapshot.statements if found.owner == name)
        return request * 1000, statement * 1000, readers * each

    def cases(self, phase: str, one: int, six: int, *, exact: bool = True) -> None:
        """Every span of both routes with `partial`, then without it (`exact`)."""
        for partial in (True, False)[: 2 if exact else 1]:
            self.partial = partial
            self._cases(phase if partial else f"{phase}, without `partial`", one, six)
        self.partial = True

    def _cases(self, phase: str, one: int, six: int) -> None:
        self.lacking = self.whole = 0
        for route in ROUTES:
            for span in SPANS:
                for readers, each in ((1, one), (6, six)):
                    self.row(phase, route, span, readers, *self.read(route, span, readers, each))
        say(f"{phase}: {self.whole} answers whole, {self.lacking} say that they lack hours")

    def row(
        self, phase: str, route: str, span: str, readers: int, request: float, statement: float, count: int
    ) -> None:
        mark = "" if max(request, statement) <= 100 else " OVER"
        say(f"| {phase} | {route} | {span} | {readers} | {count} | {request:.1f} | {statement:.1f} |{mark}")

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

    thread = threading.Thread(target=write)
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


def fill(bench: Bench) -> None:
    """The job's first pass, by its own function: nothing runs beside it, as before the hub serves."""
    timing.TIMINGS = figures = timing.Timings()
    begun = time.perf_counter()
    steps = jobs.start_usage_days(bench.live.app.state.hub)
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


def spread(word: str, found: list[tuple[float, float]]) -> None:
    """The slowest requests and statements of many, and how many of them were over the bound."""
    over = sum(max(pair) > 100 for pair in found)
    most, longest = (sorted((pair[place] for pair in found), reverse=True)[:5] for place in range(2))
    say(
        f"  {word}: {len(found)} requests, {over} over 100 ms; slowest requests {', '.join(f'{ms:.1f}' for ms in most)}"
        f" ms, slowest statements {', '.join(f'{ms:.1f}' for ms in longest)} ms"
    )


def cut_off(bench: Bench) -> None:
    """Requests while the past is only partly summed, and how long that lasts: beside the passes of the hub, and with
    the hub's next start."""
    cut(bench)
    bench.cases("cut off", 30, 10)
    hub, begun = bench.live.app.state.hub, time.perf_counter()

    def job() -> None:
        while jobs.sum_usage_days(hub):
            time.sleep(jobs.DAY_SECONDS)

    thread = threading.Thread(target=job)
    thread.start()
    found: list[tuple[float, float]] = []
    while thread.is_alive():
        found += [bench.read(route, "90 d", 1, 1)[:2] for route in ROUTES]
    thread.join()
    say(f"beside the requests: summed after {time.perf_counter() - begun:.1f} s")
    spread("90 days with one reader beside the job", found)
    # as many again with nothing beside them: what the machine alone does to the slowest of so many
    count = len(found) // len(ROUTES)
    spread("as many at rest", [bench.read(route, "90 d", 1, 1)[:2] for _ in range(count) for route in ROUTES])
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
            bounded = replace(query, partial=True)  # everything is summed, so nothing is missing here either
            other += json.loads(tokens.answer(connection, org, bounded)) != {**json.loads(former), "prepared": True}
            other += hours.answer(connection, caller, bounded) != {**theirs, "prepared": True}
    say(f"90 days: {4 * len(MINUTES) - other} of {4 * len(MINUTES)} answers equal the sums of the five-minute rows")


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
    both ends, and 30 days of use reported after the past was summed. A bounded read takes `usagedays.RAW_HOURS` at
    most in either; the job sums the rest."""
    late_job = "folded_from = fill_to + interval '2 days', folded_to = folded_to - interval '30 hours'"
    with moved(bench, late_job):
        bench.cases("a job that is late on both ends", 30, 10, exact=False)
    with moved(bench, "folded_from = fill_to + interval '30 days', fill_to = fill_to + interval '30 days'"):
        bench.cases("30 days reported late", 30, 10)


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

    threads = [threading.Thread(target=job), threading.Thread(target=write)]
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
    """What the time of a request over 90 days with `partial` consists of (`profile`)."""
    for route in ROUTES:
        for readers, each in ((1, 120), (6, 40)):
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
            request, statement, count = bench.read(route, "90 d", readers, each)
            took = time.perf_counter() - begun
            used = os.times()
            spent = (
                time.process_time() - hub,
                database_seconds() - database,
                used.children_user + used.children_system - client_.children_user - client_.children_system,
            )
            now_idle, now_whole = machine_ticks()
            # the same again beside a look at what the statements wait for, which costs time of its own
            thread = threading.Thread(target=sample)
            thread.start()
            bench.read(route, "90 d", readers, each)
            ended.set()
            thread.join()
            parts = " + ".join(f"{part * 1000 / count:.1f}" for part in spent)
            say(
                f"| {word} | {route} | {readers} | {count} | {request:.1f} / {statement:.1f} | {took * 1000 / count:.1f}"
                f" | {parts} | {100 * (now_idle - idle) / (now_whole - whole):.1f} % | {dict(waits.most_common(4))} |"
            )


def profile(bench: Bench) -> None:
    """What the time of a request consists of: per case the wall time of the machine per request, the processor time per
    request of the hub, the database and the client, how much of the processor nobody used, and what the running
    statements waited for. When the parts add up to the wall time and nothing is idle, a request waits only for the
    processor that the others use."""
    say("| state | route | readers | requests | slowest request / statement ms | wall ms per request |")
    say("|  | hub + database + client ms of processor per request | idle | waits of the statements |")
    account(bench, "all summed")
    with moved(bench, "folded_from = fill_to + interval '30 days', fill_to = fill_to + interval '30 days'"):
        account(bench, "30 days reported late")
    cut(bench)
    ended = threading.Event()

    def job() -> None:
        while not ended.wait(jobs.DAY_SECONDS):
            jobs.sum_usage_days(bench.live.app.state.hub)

    thread = threading.Thread(target=job)
    bench.fixed = False
    thread.start()
    account(bench, "beside the job that sums the past")
    left = [source for source, done, _at in bench.marks() if not done]
    ended.set()
    thread.join()
    say(f"the job summed until the last of them: {'yes' if left else 'NO'}")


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

        threads = [threading.Thread(target=write, args=(number,)) for number in range(writers)]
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

        thread = threading.Thread(target=job)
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
    further = "SELECT id FROM hub.credential WHERE kind = 'claude_subscription' AND NOT is_primary ORDER BY id LIMIT 7"
    records = bench.meter.rows(further)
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
            if only not in ("requests", "profile"):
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
            say("| phase | route | span | readers | requests | slowest request ms | slowest statement ms |")
            for route in ROUTES:  # the warm-up of the hub, not measured
                bench.read(route, "24 h", 6, 5)
            with bench.database.admin() as admin:  # the start of the served hub left marks and rows
                admin.execute(f"TRUNCATE {', '.join((*NEW, MARK))}")
            bench.cases("no day rows", 30, 10, exact=False)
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
            bench.cases("late rows", 30, 10, exact=False)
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
