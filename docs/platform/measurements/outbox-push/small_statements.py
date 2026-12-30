# agent-resources: cpus=1
"""The fourth load: requests of 100 small reads beside one thread that computes a third of the time.

Production's hub counts 0.3 to 0.8 ms of database time per statement, while the database itself answers a small read in
0.07 ms. The question is whether the wait for the interpreter lock after every answer explains the difference; what
is compared, and the reading: `docs/platform/measurements/outbox-push.md`, "Small statements beside a computing thread".

The way of a statement is that of a served request:

- uvicorn and the hub's middleware `SecurityHeaders`, which opens the clock of the request;
- a worker thread of the hub's executor (`TimedExecutor`), reached with `asyncio.to_thread` like every route's work;
- a connection of the served hub's pool (`open_served_pool`) with its timed connection and cursor, one transaction.

The route is this script's own, because no route of the hub runs many equal small reads and nothing else. It has no
sign-in, no audit row and no work between its reads. The client is a process of its own, so it needs neither the
interpreter nor its lock.

The requests come at chance moments from a fixed seed, not one after the other: a request that waits must not keep the
next one from coming, else the slow moments would be met too seldom.

Two figures per turn. "Statement": every single statement as the hub times it (`statement_done`), its `BEGIN` and
`COMMIT` included. "Request": the hub's `db_ms` divided by its `statements`, one figure per request; only this one can
be laid beside production's figures, which come from the lines `hub.request`. It depends on the number of statements,
because one wait weighs more in a short request; production's figures hold requests from 10 statements on, so every
second request has 10 reads in place of 100, and both kinds are reported apart.

    AGENT_HUB_TEST_POSTGRES=postgresql://postgres@127.0.0.1:55432/postgres BENCH_SWITCH_MS=5,0.2,0.2,5 \\
        python docs/platform/measurements/outbox-push/small_statements.py [report file]
"""

# ruff: noqa: T201
# (a measurement script, outside the linted paths of the Makefile like `review-claim/`)

from __future__ import annotations

import asyncio
import http.client
import os
import random
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

READS = (100, 10)
"""The key reads of a request, in turns; `BEGIN` and `COMMIT` are counted beside them."""
ROWS = 39_710
"""The rows of production's `hub.usage_counter`."""
SHORTEST, LONGEST = 0.005, 0.040
"""The CPU time of one piece of the computing thread (s)."""
PAUSE = 2.0
"""The pause after a piece, in lengths of the piece: so it computes about a third of the time."""
EVERY = 0.040
"""The mean time between two requests (s)."""
SHARE = (0.28, 0.38)
"""The share of the time the thread must have computed; production's threads together had 0.32."""
SECONDS = {
    "idle": float(os.environ.get("BENCH_SMALL_IDLE", "6")),
    "computing": float(os.environ.get("BENCH_SMALL", "24")),
}
ROUTE = "/v1/bench/small-statements"
QUERY = (
    "SELECT requests, input_tokens, output_tokens, cache_read_tokens, cost_micro_usd, updated_at"
    " FROM hub.usage_counter WHERE session_id = %s"
)
KEY = "('00000000-0000-7000-8000-' || lpad(to_hex({}), 12, '0'))::uuid"


def client(port: int, seconds: float) -> None:
    """The client's process: one request after another at chance moments, each on time or as soon as the last ended."""
    chance = random.Random("small-statements-client")  # noqa: S311 - a fixed sequence, not a secret
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    begun, number = time.perf_counter(), 0
    at = begun
    while (at := at + chance.expovariate(1 / EVERY)) < begun + seconds:
        time.sleep(max(0.0, at - time.perf_counter()))
        connection.request("GET", f"{ROUTE}?reads={READS[number % len(READS)]}")
        number += 1
        answer = connection.getresponse()
        answer.read()
        if answer.status != 200:
            sys.exit(f"status {answer.status}")
    connection.close()


if __name__ == "__main__" and sys.argv[1:2] == ["client"]:
    client(int(sys.argv[2]), float(sys.argv[3]))
    sys.exit(0)

import psycopg  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from outbox_push_bursts import compute  # noqa: E402

from agent_core.record.connection import parse_connection_string  # noqa: E402
from agent_hub.db.pool import open_served_pool, transaction  # noqa: E402
from agent_hub.http import maximum, timing  # noqa: E402
from agent_hub.http.headers import SecurityHeaders  # noqa: E402


@dataclass
class Seen:
    """What the hub's own timing gave since the last `clear`."""

    statements: list[tuple[float, float, timing.Owner]] = field(default_factory=list)
    """End (`time.perf_counter`) and length of every statement of the route (s), and its request."""
    requests: list[tuple[float, timing.Owner]] = field(default_factory=list)
    """The length of every request (s), and what the hub counted for it."""

    def watch(self) -> None:
        done, record = timing.statement_done, timing.TIMINGS.request

        def measured_done(query: Any, seconds: float, **options: Any) -> None:
            ended = time.perf_counter()
            done(query, seconds, **options)
            owner = timing.CURRENT.get()
            if owner is not None and owner.route == ROUTE:
                self.statements.append((ended, seconds, owner))

        def measured_request(method: str, route: str, kind: str, seconds: float) -> None:
            record(method, route, kind, seconds)
            owner = timing.CURRENT.get()
            if owner is not None and route == ROUTE:
                self.requests.append((seconds, owner))

        timing.statement_done = measured_done
        timing.TIMINGS.request = measured_request  # type: ignore[method-assign]

    def clear(self) -> None:
        self.statements, self.requests = [], []


class Computing:
    """One thread that computes pieces of 5 to 40 ms and pauses twice as long, inside the `with` block."""

    def __init__(self) -> None:
        self.pieces: list[tuple[float, float, float]] = []
        """Begin, end (`time.perf_counter`) and CPU time of every piece (s)."""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        chance = random.Random("small-statements-pieces")  # noqa: S311 - a fixed sequence, not a secret
        while True:
            length = chance.uniform(SHORTEST, LONGEST)
            begun = time.perf_counter()
            used = compute(length)
            self.pieces.append((begun, time.perf_counter(), used))
            if self._stop.wait(PAUSE * length * chance.uniform(0.5, 1.5)):
                return

    def __enter__(self) -> Computing:
        self._begun = time.perf_counter()
        self._thread.start()
        return self

    def __exit__(self, *_error: object) -> None:
        self._stop.set()
        self._thread.join(5)
        self.seconds = time.perf_counter() - self._begun

    def share(self) -> float:
        return sum(used for _begun, _ended, used in self.pieces) / self.seconds

    def met(self, begun: float, ended: float) -> bool:
        return any(first < ended and last > begun for first, last, _used in self.pieces)


def figures(values: list[float]) -> str:
    """Median, 90th and 99th percentile and the slowest, in ms (the nearest rank: a value that was measured)."""
    if not values:
        return "none"
    ranked = sorted(values)
    chosen = [ranked[min(len(ranked) - 1, int(len(ranked) * part))] for part in (0.5, 0.9, 0.99)]
    return " / ".join(f"{1000 * value:.3f}" for value in (*chosen, ranked[-1]))


def served(pool: Any) -> tuple[uvicorn.Server, threading.Thread, int]:
    """The route behind the hub's middleware, on a thread with the served hub's executor; the port it listens on."""
    app = FastAPI()
    chance = random.Random("small-statements-keys")  # noqa: S311 - a fixed sequence, not a secret
    keys = [f"00000000-0000-7000-8000-{number:012x}" for number in range(1, ROWS + 1)]

    def run(reads: int) -> int:
        found = 0
        with transaction(pool) as connection:
            for key in chance.choices(keys, k=reads):
                found += connection.execute(QUERY, (key,)).fetchone() is not None
        return found

    @app.get(ROUTE)
    async def small_statements(reads: int) -> dict[str, int]:
        timing.route_found(ROUTE, "plain")
        found = await asyncio.to_thread(run, reads)
        assert found == reads
        return {"found": found}

    app.add_middleware(SecurityHeaders)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", access_log=False))

    async def serve() -> None:
        asyncio.get_running_loop().set_default_executor(timing.TimedExecutor(timing.default_workers()))
        await server.serve()

    thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            sys.exit("the server did not start")
        time.sleep(0.01)
    return server, thread, server.servers[0].sockets[0].getsockname()[1]


def turn(name: str, load: str, port: int, seen: Seen, report: list[str], wrong: list[str]) -> list[str]:
    """One load at the interval now set: the lines of the report, the lines of the summary."""
    seen.clear()
    command = [sys.executable, "-I", str(Path(__file__).resolve()), "client", str(port), str(SECONDS[load])]
    computing = Computing() if load == "computing" else None
    if computing is None:
        subprocess.run(command, check=True)  # noqa: S603 - this file, with this interpreter
    else:
        with computing:
            subprocess.run(command, check=True)  # noqa: S603 - this file, with this interpreter
    report.append(f"==== {name}, {load}; ms median / p90 / p99 / slowest")
    if computing is not None:
        pieces, share = [1000 * used for _begun, _ended, used in computing.pieces], computing.share()
        bins = [sum(low <= piece < low + 5 for piece in pieces) for low in range(5, 40, 5)]
        report += [
            f"computing thread: {100 * share:.1f} % of the time, {len(pieces)} pieces of {min(pieces):.1f} to"
            f" {max(pieces):.1f} ms of CPU; in steps of 5 ms from 5 on: {' '.join(map(str, bins))}",
            "pieces, ms: " + " ".join(f"{piece:.0f}" for piece in pieces),
        ]
        if not SHARE[0] <= share <= SHARE[1]:
            wrong.append(f"{name}: the thread computed {100 * share:.1f} % of the time, not about a third")
    table = []
    for reads in READS:
        # the hub counts one or two statements more than the reads
        some = [(seconds, owner) for seconds, owner in seen.requests if 0 <= owner.statements - reads <= 5]
        mine = {id(owner) for _seconds, owner in some}
        steps = [(ended, seconds) for ended, seconds, owner in seen.statements if id(owner) in mine]
        single = [seconds for _ended, seconds in steps]
        each = [owner.statement_seconds / owner.statements for _seconds, owner in some]
        whole = [seconds for seconds, _owner in some]
        over = sum(seconds > maximum.DEFAULT_SECONDS for seconds in whole)
        report += [
            f"== {reads} reads: {len(whole)} requests, {len(single)} statements",
            f"statement: {figures(single)}",
            f"request, db_ms per statement: {figures(each)}",
            f"request in all: {figures(whole)}; {over} over the maximum",
        ]
        if computing is not None:
            beside = [seconds for ended, seconds in steps if computing.met(ended - seconds, ended)]
            apart = [seconds for ended, seconds in steps if not computing.met(ended - seconds, ended)]
            report += [
                f"statement beside a piece ({len(beside)}): {figures(beside)}",
                f"statement beside none ({len(apart)}): {figures(apart)}",
            ]
        spent = (f"{1000 * seconds:.1f}/{1000 * owner.statement_seconds:.1f}" for seconds, owner in some)
        report.append("requests, ms in all/db_ms: " + " ".join(spent))
        table.append(
            f"{name}, {load}, {reads} | {figures(single)} | {figures(each)} | {1000 * max(whole, default=0):.1f}"
            f" ({over}/{len(whole)})"
        )
    return table


def main() -> None:
    admin_url = os.environ["AGENT_HUB_TEST_POSTGRES"]
    name, password = f"bench_small_{os.getpid()}", secrets.token_hex(32)
    info = psycopg.conninfo.conninfo_to_dict(admin_url)
    host, port = info.get("host", "127.0.0.1"), info.get("port", "5432")
    intervals = [float(ms) / 1000 for ms in os.environ.get("BENCH_SWITCH_MS", "5,0.2,0.2,5").split(",")]
    seen, report, wrong, table = Seen(), [], [], []
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
        admin.execute(f"CREATE DATABASE {name} OWNER {name}")
    try:
        with psycopg.connect(admin_url, dbname=name, autocommit=True) as admin:
            admin.execute(f"CREATE SCHEMA hub AUTHORIZATION {name}")
            # the columns of `hub.usage_counter`, so a row has production's form; its checks only matter to a write
            admin.execute(
                "CREATE TABLE hub.usage_counter (session_id uuid PRIMARY KEY, requests bigint, input_tokens bigint,"
                " output_tokens bigint, cache_read_tokens bigint, cache_write_tokens bigint, thinking_tokens bigint,"
                " cost_micro_usd bigint, cost_basis text, context_used_tokens bigint, context_window_tokens bigint,"
                " last_provider text, updated_at timestamptz)"
            )
            admin.execute(
                f"INSERT INTO hub.usage_counter SELECT {KEY.format('n')}, n, n, n, n, n, n, n, 'provider', n, n, 'p',"
                f" now() FROM generate_series(1, {ROWS}) n"
            )
            admin.execute(f"GRANT SELECT ON hub.usage_counter TO {name}")
            admin.execute("VACUUM (ANALYZE) hub.usage_counter")
        pool = open_served_pool(
            parse_connection_string(f"postgresql://{name}:{password}@{host}:{port}/{name}?sslmode=disable")
        )
        try:
            seen.watch()
            server, thread, listening = served(pool)
            before = sys.getswitchinterval()
            try:
                warm = [sys.executable, "-I", str(Path(__file__).resolve()), "client", str(listening), "3"]
                subprocess.run(warm, check=True)  # noqa: S603 - this file, with this interpreter
                for number, interval in enumerate(intervals, start=1):
                    sys.setswitchinterval(interval)
                    for load in SECONDS:
                        title = f"turn {number}, {1000 * interval:g} ms"
                        table += turn(title, load, listening, seen, report, wrong)
            finally:
                sys.setswitchinterval(before)
                server.should_exit = True
                thread.join(10)
        finally:
            pool.close()
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
            admin.execute(f"DROP ROLE IF EXISTS {name}")
    if timing.TIMINGS.failures:
        wrong.append(f"the hub's timing failed {timing.TIMINGS.failures} times")
    summary = [
        f"== small statements, {os.cpu_count()} CPUs; turn, load, reads | ms of a statement: median / p90 / p99 /"
        " slowest | db_ms per statement of a request: the same | slowest request (over the maximum/requests)",
        *table,
        *(f"WRONG: {text}" for text in wrong),
    ]
    if sys.argv[1:]:
        Path(sys.argv[1]).write_text("\n".join([*report, *summary]) + "\n", encoding="utf-8")
    print("\n".join(summary))
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
