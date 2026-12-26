# agent-resources: cpus=1
"""The slowest single request and statement of the two bar charts "Token use per hour" (ADR-2880, ADR-1191 section 2).

    AGENT_HUB_TEST_POSTGRES=postgresql://postgres:...@127.0.0.1:5432/postgres \\
        python docs/platform/measurements/usage-days/measure.py <sessions at a time> [report file [start]]

90 days of 40 people on 40 subscriptions of the caller, `sessions` at a time: 10 give 259,200 five-minute rows per
source, 49 give 1,270,080. The hub is served by its own server (`HubServer`) with the served pool; the client is a
process of its own that sends requests signed beforehand, so it takes neither the hub's interpreter nor its lock.
Every figure is the hub's own (`agent_hub.http.timing`), the largest of its case, never an average.

In this order: the migration on the stored rows beside a writer; both routes without a day row (no request meets this
state: it is the comparison); a first pass that is cut off after `CUT_SECONDS`, as `DAY_START_SECONDS` cuts it at more
rows: both routes then, and while the passes beside the requests sum the rest, and the next start after such a pass; the
job's whole first pass, which runs before the hub serves, and every job of a start; both routes after it, with late
rows, and beside the job's passes and a writer of late rows, for 24 hours, 7, 30 and 90 days with one reader and with
six at once; the same answers byte for byte without and with the day rows; a push with and without the triggers, one and
eight writers at once; the deletion of a subscription. With `start` it ends after the jobs of a start.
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
    found = [(path, status, sha256(body).hexdigest()) for read_ in answers for path, status, body in read_]
    json.dump(found, sys.stdout)


if __name__ == "__main__" and sys.argv[1:2] == ["client"]:
    client(int(sys.argv[2]))
    sys.exit(0)

import gc  # noqa: E402
import importlib  # noqa: E402
import inspect  # noqa: E402
import subprocess  # noqa: E402
from datetime import timedelta  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402
from urllib.parse import urlencode  # noqa: E402
from uuid import UUID  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

import pytest  # noqa: E402

from agent_core.record.connection import parse_connection_string  # noqa: E402
from agent_hub.cli import SWITCH_INTERVAL_S  # noqa: E402
from agent_hub.crypto.encoding import format_time  # noqa: E402
from agent_hub.db.pool import open_served_pool, transaction  # noqa: E402
from agent_hub.http import timing  # noqa: E402
from agent_hub.jobs import check_jobs  # noqa: E402
from agent_hub.registry import JOBS, concat_sequences  # noqa: E402
from agent_hub.subscriptions import jobs, tokens, usagedays  # noqa: E402
from agent_hub.subscriptions.outbox import slot_of  # noqa: E402
from tests.platform.hub.quiet import quiet  # noqa: E402
from tests.platform.hub.stream.support import browser_key, free_port, live_hub, signed_headers  # noqa: E402
from tests.platform.hub.usage import test_subscription_usage, test_usage_days_timing  # noqa: E402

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
        self.over: list[str] = []
        self.signed = 0

    def request(self, route: str, span: str, number: int) -> tuple[str, dict[str, str]]:
        since = format_time(self.clock() - timedelta(days=SPANS[span]))
        query = {"since": since, "until": format_time(self.clock()), "minute": MINUTES[number % len(MINUTES)]}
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
        for path, status, digest in json.loads(done.stdout):
            if status != 200:
                sys.exit(f"{path}: status {status}")
            if self.kept.setdefault(path, digest) != digest:
                self.over.append(f"OTHER FIGURES: {path}")
        name = ROUTES[route]
        request = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == name)
        statement = max(found.largest for found in snapshot.statements if found.owner == name)
        return request * 1000, statement * 1000, readers * each

    def cases(self, phase: str, one: int, six: int) -> None:
        for route in ROUTES:
            for span in SPANS:
                for readers, each in ((1, one), (6, six)):
                    self.row(phase, route, span, readers, *self.read(route, span, readers, each))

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


def cut_off(bench: Bench) -> None:
    """Requests while the past is only partly summed, and how long that lasts: beside the passes of the hub, and with
    the hub's next start."""
    cut(bench)
    bench.cases("cut off", 3, 1)
    hub, begun = bench.live.app.state.hub, time.perf_counter()

    def job() -> None:
        while jobs.sum_usage_days(hub):
            time.sleep(jobs.DAY_SECONDS)

    thread = threading.Thread(target=job)
    thread.start()
    over, slowest = 0.0, 0.0
    while thread.is_alive():
        for route in ROUTES:
            request, statement, _count = bench.read(route, "90 d", 1, 1)
            slowest = max(slowest, request, statement)
            if max(request, statement) > 100:
                over = time.perf_counter() - begun
    thread.join()
    say(
        f"beside the requests: summed after {time.perf_counter() - begun:.1f} s; 90 days with one reader at most"
        f" {slowest:.1f} ms, the last one over 100 ms after {over:.1f} s"
    )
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
        with live_hub(fixtures.get("hub"), free_port(0)) as live:
            bench = Bench(fixtures, live)
            quiet(bench.database, *OLD)
            migration(bench)
            gc.collect()
            gc.freeze()
            quiet(bench.database, *OLD)
            say("| phase | route | span | readers | requests | slowest request ms | slowest statement ms |")
            for route in ROUTES:  # the warm-up of the hub, not measured
                bench.read(route, "24 h", 6, 5)
            bench.cases("no day rows", 3, 1)
            cut_off(bench)
            fill(bench)
            starts(bench)
            if sys.argv[3:] == ["start"]:
                say(f"answers equal in every state so far: {'no' if bench.over else 'yes'} ({len(bench.kept)} questions)")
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
                f"answers equal without and with the day rows: {'no' if bench.over else 'yes'} ({len(bench.kept)} questions)"
            )
            for line in sorted(set(bench.over)):
                say(line)
            bench.kept.clear()  # the late rows change the figures
            late = test_usage_days_timing._late(meter)
            say(f"slowest write of a summed slot {late:.1f} ms")
            bench.cases("late rows", 30, 10)
            bench.kept.clear()
            beside(bench)
            bench.over.clear()  # the writer changed the figures between two answers
            writes(bench)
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
