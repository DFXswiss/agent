#!/usr/bin/env python3
# agent-resources: cpus=1 memory=2GiB
"""Where the time of every `POST /v1/device/outbox` over 100 ms went, on the hub as it serves, beside bursts.

The load is that of `served_routes.py`, unchanged: 12 devices, one pull and one push each per round, the bursts of
`outbox_push_bursts.py`. The first turn runs without any recording; the turns after it record:

- every take and drop of the interpreter lock and every wait for it, with its thread (`lock_trace.c`);
- every request, every step of its coroutine on the event loop, every piece of work handed to a thread (when it was
  handed over, began and ended), every loan of a connection, every statement, every pause of the garbage collector;
- every wait for a lock inside PostgreSQL of 1 ms and more (the server's log, `log_lock_waits`).

So the time of a push splits without a remainder. At each moment its work is with a worker thread, on the way to one, or
on the event loop, and that thread holds the interpreter lock, waits for it, or needs it not:

    db    a statement runs and the thread needs no interpreter: PostgreSQL, the socket, the thread's own waking up
    py    the worker thread holds the lock: the push's own Python code
    lock  the worker thread waits for the interpreter lock; who held it meanwhile is named (`-`: nobody, the next
          thread was still waking up)
    hand  the work was handed to a thread that has not begun it
    pool  the wait for a connection, without the lock's part
    else  the worker thread needs no lock outside statements
    own, wait, other, idle   the push is with the event loop: it works for this push, waits for the lock, works for
          others, sleeps

A push's line: `ms|db ms(statements;ms of locks in PostgreSQL) py lock(waits x < the longest) hand loop own/wait/other/
idle by(who held the lock during lock, hand and wait) p pool e else gc pauses off b pushes+pulls beside it`.
`off` is the time the lock's holder, whoever it was, had no processor. `gc` and `off` lie inside the parts, not beside
them.

The recording switches on no log line of the hub and changes none.

In the root of a checkout with `.[platform,platform-test]` installed, `AGENT_HUB_TEST_POSTGRES` set to a superuser,
`BENCH_PG_LOG` naming that server's log, port 8788 free, gcc and the headers of Python 3.12:

    python docs/platform/measurements/outbox-push/push_parts.py --raw /tmp/parts --out /tmp/parts.json
"""

# ruff: noqa: T201, PLC0415
# (a measurement script, outside the linted paths of the Makefile; the hub's process imports no test module)

from __future__ import annotations

import argparse
import contextlib
import ctypes
import gc
import json
import os
import pickle
import re
import struct
import subprocess
import sys
import threading
import time
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import outbox_push_bursts as bursts  # noqa: E402
import served_routes as served  # noqa: E402

Json = dict[str, Any]
PUSH, PULL = "POST /v1/device/outbox", "GET /v1/device/pull"
SHOWN = {PUSH: "push", PULL: "pull"}
TOOK, DROPPED, WAITS, LEAVES, LEFT = 1, 2, 3, 4, 5
EVENT = struct.Struct("qqii")
MOST_EVENTS = 12_000_000
MS = 1e6
SHOWN_MOST = 20
"""The slowest pushes of a turn that are printed; `--out` keeps every push with every statement."""
now = time.perf_counter


# --- the hub process ---


class Steps:
    """Runs a coroutine as it is and notes when each of its steps ran on the event loop, and for which request."""

    def __init__(self, inner: Any, note: Callable[[int, float, float], None], owner: Callable[[], int]) -> None:
        self.inner, self.note, self.owner = inner, note, owner

    def __await__(self) -> Iterator[Any]:
        error: BaseException | None = None
        known = 0
        while True:
            begun = now()
            try:
                waits_for = self.inner.send(None) if error is None else self.inner.throw(error)
            except StopIteration as done:
                return done.value
            finally:
                known = self.owner() or known
                self.note(known, begun, now())
            error = None
            try:
                yield waits_for
            except GeneratorExit:
                self.inner.close()
                raise
            except BaseException as raised:  # noqa: BLE001 - handed to the coroutine, as its task would
                error = raised


class Recorder(served.Control):
    """`Control`, and with a library of `lock_trace.c` the record of each phase, written once the phase is over."""

    KINDS = ("requests_", "steps", "works", "named", "loans", "statements", "pauses")

    def __init__(self, order: Json) -> None:
        super().__init__()
        self.raw = Path(order["raw"])
        self.library = ctypes.PyDLL(order["library"])
        self.library.lock_trace_write.restype = ctypes.c_long
        self.library.lock_trace_write.argtypes = [ctypes.c_char_p]
        self.on = False
        self.numbers = 0
        self.paused = 0.0
        self.threads: dict[int, str] = {}
        self.kept_lists: dict[str, list[Any]] = {kind: [] for kind in self.KINDS}
        self.patch()

    def note(self, kind: str, *row: Any) -> None:
        if self.on:
            self.kept_lists[kind].append(row)

    def patch(self) -> None:
        """Wraps what the hub measures already. Before `agent_hub.cli` is imported: others take `attributed` by name."""
        from concurrent.futures import ThreadPoolExecutor
        from contextvars import Context

        from agent_hub.http import timing

        if "agent_hub.db.pool" in sys.modules or "agent_hub.jobs.runner" in sys.modules:
            raise SystemExit("the hub was imported before the recorder")
        me = threading.get_native_id

        def number(owner: Any) -> int:
            """The number of a request or other owner; 0 for none."""
            if owner is None:
                return 0
            found = owner.__dict__.get("bench_number")
            if found is None:
                self.numbers += 1
                found = owner.__dict__["bench_number"] = self.numbers
            return int(found)

        self.number_now: Callable[[], int] = lambda: number(timing.CURRENT.get())
        attributed, record, done = timing.attributed, timing.RequestClock._record, timing.statement_done
        submit = ThreadPoolExecutor.submit

        @contextlib.contextmanager
        def named(name: str, kind: str = "job") -> Iterator[Any]:
            begun = now()
            try:
                with attributed(name, kind) as owner:
                    yield owner
            finally:
                self.note("named", me(), begun, now(), f"{kind} {name}")

        def recorded(clock: Any, ended: float) -> None:
            if not clock.recorded:
                owner = clock.owner
                name = f"{owner.method} {owner.route}" if owner.method else owner.name
                self.note("requests_", number(owner), name, clock.begun, ended, clock.status)
            record(clock, ended)

        def statement(query: Any, seconds: float, *, command: bool = False, fixed: Any = None) -> None:
            ended = now()
            self.note("statements", number(timing.CURRENT.get()), me(), ended - seconds, ended, (query, command, fixed))
            done(query, seconds, command=command, fixed=fixed)

        def submitted(executor: Any, work: Any, /, *args: Any, **options: Any) -> Any:
            """The owner is that of the context the work runs in: the caller's, or the one a job hands over."""
            context = getattr(work, "__self__", None)
            owner = context.get(timing.CURRENT) if isinstance(context, Context) else timing.CURRENT.get()
            handed = now()

            def run() -> Any:
                begun = now()
                try:
                    return work(*args, **options)
                finally:
                    name = "" if owner is None else owner.name
                    self.note("works", number(owner), me(), handed, begun, now(), name)

            return submit(executor, run)

        timing.attributed = named  # type: ignore[assignment]
        timing.RequestClock._record = recorded  # type: ignore[method-assign]
        timing.statement_done = statement  # type: ignore[assignment]
        ThreadPoolExecutor.submit = submitted  # type: ignore[method-assign]

        from agent_hub.db.pool import HubPool

        getconn = HubPool.getconn

        def lent(pool: Any, timeout: float | None = None) -> Any:
            begun = now()
            found = getconn(pool, timeout)
            self.note("loans", number(timing.CURRENT.get()), me(), begun, now(), found.info.backend_pid)
            return found

        HubPool.getconn = lent  # type: ignore[method-assign]

        def collecting(phase: str, info: Json) -> None:
            if phase == "start":
                self.paused = now()
            else:
                self.note("pauses", me(), self.paused, now(), info["generation"])

        gc.callbacks.append(collecting)

    def attach(self, server: Any) -> None:
        inner = server.config.app

        async def app(scope: Any, receive: Any, send: Any) -> None:
            await Steps(inner(scope, receive, send), lambda *row: self.note("steps", *row), self.number_now)

        server.config.app = app
        super().attach(server)

    def seen(self) -> None:
        self.threads |= {thread.native_id or 0: thread.name for thread in threading.enumerate()}

    def opened(self) -> None:
        self.kept_lists = {kind: [] for kind in self.KINDS}
        self.seen()
        if self.library.lock_trace_start() != 0:
            raise SystemExit("no memory for the events of the lock")
        self.on = True

    def closed(self) -> None:
        self.on = False
        self.library.lock_trace_stop()
        self.seen()

    def kept(self, result: Path, load: bursts.Bursts) -> None:
        from agent_hub.http import timing

        def text(query: Any, command: bool, fixed: Any) -> str:
            shape = fixed if fixed is not None else timing.command_shape(query) if command else timing.shape_of(query)
            return str(shape.text)

        lists = self.kept_lists
        lists["statements"] = [(*row[:4], text(*row[4])) for row in lists["statements"]]
        trace = self.raw / f"{result.stem}.trace"
        events = self.library.lock_trace_write(os.fsencode(trace))
        found = {
            **lists,
            "threads": self.threads,
            "bursts": list(load.threads),
            "done": [(burst.begun, burst.ended) for burst in load.done],
            "events": events,
        }
        with (self.raw / f"{result.stem}.pickle").open("wb") as sink:
            pickle.dump(found, sink)


# --- what the record says ---


Span = tuple[int, int]


def ns(seconds: float) -> int:
    return round(seconds * 1e9)


class Spans:
    """Spans of one kind that do not overlap, in their order, each with what belongs to it."""

    def __init__(self, found: Iterable[tuple[Any, ...]]) -> None:
        self.rows = sorted(found)
        self.begins = [row[0] for row in self.rows]

    def within(self, begin: int, end: int) -> Iterator[tuple[int, int, tuple[Any, ...]]]:
        """The parts of the spans inside `begin` to `end`."""
        at = max(0, bisect_right(self.begins, begin) - 1)
        for row in self.rows[at : bisect_left(self.begins, end)]:
            first, last = max(row[0], begin), min(row[1], end)
            if first < last:
                yield first, last, row


class Phase:
    """The record of one phase: which thread held the lock when, which waited, and what each thread worked on."""

    def __init__(self, raw: Path, name: str, waits: list[tuple[int, int, int, str]]) -> None:
        with (raw / f"{name}.pickle").open("rb") as source:
            self.kept: Json = pickle.load(source)  # noqa: S301 - this script's own file
        if not 0 < self.kept["events"] <= MOST_EVENTS:
            raise SystemExit(f"the events of the lock are not complete: {self.kept['events']}")
        self.waits_inside = waits
        self.bursts = set(self.kept["bursts"])
        self.loop = next(thread for thread, title in self.kept["threads"].items() if title == "MainThread")
        self.odd = 0
        self._locks((raw / f"{name}.trace").read_bytes())
        self._works()
        self.requests = [
            (number, title, ns(begun), ns(ended)) for number, title, begun, ended, _status in self.kept["requests_"]
        ]

    def _locks(self, text: bytes) -> None:
        holds: list[tuple[int, int, int, int]] = []
        waits: dict[int, list[Span]] = defaultdict(list)
        since: dict[int, int] = {}
        leaves: dict[int, int] = {}
        holder: tuple[int, int, int] | None = None
        for at, cpu, thread, kind in sorted(EVENT.iter_unpack(text), key=lambda event: event[0]):
            if kind == TOOK:
                self.odd += holder is not None
                holder = (at, cpu, thread)
                if thread in since:
                    waits[thread].append((since.pop(thread), at))
            elif kind == DROPPED:
                if holder is None or holder[2] != thread:
                    self.odd += 1
                else:
                    holds.append((holder[0], at, thread, cpu - holder[1]))
                holder = None
            elif kind == WAITS:
                since[thread] = at
            elif kind == LEAVES:
                leaves[thread] = at
            elif kind == LEFT and thread in leaves:
                waits[thread].append((leaves.pop(thread), at))
        self.holds = Spans(holds)
        mine: dict[int, list[tuple[Any, ...]]] = defaultdict(list)
        for hold in holds:
            mine[hold[2]].append(hold)
        self.held = {thread: Spans(found) for thread, found in mine.items()}
        self.waited = {thread: Spans(found) for thread, found in waits.items()}

    def _works(self) -> None:
        by_thread: dict[int, list[tuple[int, int, str]]] = defaultdict(list)
        self.of: dict[str, dict[int, list[Any]]] = {
            kind: defaultdict(list) for kind in ("works", "steps", "statements", "loans")
        }
        for number, thread, handed, begun, ended, title in self.kept["works"]:
            by_thread[thread].append((ns(begun), ns(ended), title))
            self.of["works"][number].append((ns(handed), ns(begun), ns(ended), thread))
        for thread, begun, ended, title in self.kept["named"]:
            by_thread[thread].append((ns(begun), ns(ended), title))
        for number, begun, ended in self.kept["steps"]:
            self.of["steps"][number].append((ns(begun), ns(ended)))
        for number, _thread, begun, ended, text in self.kept["statements"]:
            self.of["statements"][number].append((ns(begun), ns(ended), text))
        for number, _thread, begun, ended, backend in self.kept["loans"]:
            self.of["loans"][number].append((ns(begun), ns(ended), backend))
        self.by_thread = {thread: Spans(found) for thread, found in by_thread.items()}

    def label(self, thread: int, at: int) -> str:
        """The work of `thread` at `at`: the innermost piece it had begun and not ended."""
        if thread in self.bursts:
            return "burst"
        if thread == self.loop:
            return "loop"
        found = self.by_thread.get(thread)
        if found is not None:
            last = bisect_right(found.begins, at)
            for begun, ended, title in reversed(found.rows[max(0, last - 12) : last]):
                if begun <= at < ended and title:
                    route = title.removesuffix(" (late)").removesuffix(" (open)")
                    return SHOWN.get(route, route)
        return str(self.kept["threads"].get(thread, "a thread that ended"))

    def holders(self, begin: int, end: int, me: int, found: Counter[str]) -> None:
        """Adds to `found` who held the lock from `begin` to `end`, `-` for nobody; `me` does not count."""
        rest = end - begin
        for first, last, hold in self.holds.within(begin, end):
            rest -= last - first
            if hold[2] != me:
                found[self.label(hold[2], (hold[0] + hold[1]) // 2)] += last - first
        found["-"] += rest

    def split(self, number: int, begin: int, end: int) -> Json:
        """The parts of one request (ns), which add up to `end - begin`."""
        parts: Counter[str] = Counter()
        lock, hand, wait = Counter[str](), Counter[str](), Counter[str]()
        lock_waits = 0
        longest = 0
        statements = Spans(self.of["statements"][number])
        loans = Spans((begun, ended, backend) for begun, ended, backend in self.of["loans"][number])
        steps = Spans(self.of["steps"][number])
        at = begin
        for handed, begun, ended, thread in sorted(self.of["works"][number]):
            handed, begun, ended = (min(max(moment, at), end) for moment in (handed, begun, ended))
            self._on_loop(at, handed, steps, parts, wait)
            if handed < begun:
                parts["hand"] += begun - handed
                self.holders(handed, begun, thread, hand)
            busy = 0
            for first, last, _hold in self.held.get(thread, Spans(())).within(begun, ended):
                parts["py"] += last - first
                busy += last - first
            waits = [(first, last) for first, last, _wait in self.waited.get(thread, Spans(())).within(begun, ended)]
            for first, last in waits:
                self.holders(first, last, thread, lock)
                longest = max(longest, last - first)
            lock_waits += len(waits)
            parts["lock"] += sum(last - first for first, last in waits)
            for kind, spans in (("db", statements), ("pool", loans)):
                for first, last, _row in spans.within(begun, ended):
                    parts[kind] += self._free(thread, first, last)
            free = ended - begun - busy - sum(last - first for first, last in waits)
            parts["else"] += free - sum(
                self._free(thread, first, last)
                for spans in (statements, loans)
                for first, last, _row in spans.within(begun, ended)
            )
            at = max(at, ended)
        self._on_loop(at, end, steps, parts, wait)
        backends = {backend for _begun, _ended, backend in self.of["loans"][number]}
        inside = [
            (first, last, what)
            for first, last, backend, what in self.waits_inside
            if backend in backends and first < end and last > begin
        ]
        off = sum(
            (hold[1] - hold[0] - hold[3]) * (last - first) // max(1, hold[1] - hold[0])
            for first, last, hold in self.holds.within(begin, end)
        )
        pauses = [
            (self.label(thread, ns(begun)), min(ns(ended), end) - max(ns(begun), begin))
            for thread, begun, ended, _generation in self.kept["pauses"]
            if ns(begun) < end and ns(ended) > begin
        ]
        return {
            "number": number,
            "begin": begin,
            "ns": end - begin,
            "parts": dict(parts),
            "lock": dict(lock),
            "hand": dict(hand),
            "wait": dict(wait),
            "lock_waits": lock_waits,
            "longest_wait": longest,
            "statements": [
                (text, ended - begun, self._waiting(number, begun, ended), begun - begin)
                for begun, ended, text in statements.rows
                if begun < end
            ],
            "inside": [(last - first, what) for first, last, what in inside],
            "off_core": off,
            "pauses": pauses,
            "beside": Counter(
                SHOWN.get(title, "else")
                for other, title, begun, ended in self.requests
                if other != number and begun < end and ended > begin
            ),
            "met": any(ns(begun) < end and ns(ended) > begin for begun, ended in self.kept["done"]),
        }

    def _on_loop(self, begin: int, end: int, steps: Spans, parts: Counter[str], wait: Counter[str]) -> None:
        if begin >= end:
            return
        held = 0
        for first, last, _hold in self.held[self.loop].within(begin, end):
            own = sum(done - since for since, done, _step in steps.within(first, last))
            parts["own"] += own
            parts["other"] += last - first - own
            held += last - first
        waited = 0
        for first, last, _wait in self.waited.get(self.loop, Spans(())).within(begin, end):
            self.holders(first, last, self.loop, wait)
            waited += last - first
        parts["wait"] += waited
        parts["idle"] += end - begin - held - waited

    def _free(self, thread: int, begin: int, end: int) -> int:
        """How long `thread` neither held the lock nor waited for it from `begin` to `end`."""
        return (
            end
            - begin
            - sum(
                last - first
                for spans in (self.held, self.waited)
                for first, last, _row in spans.get(thread, Spans(())).within(begin, end)
            )
        )

    def _waiting(self, number: int, begin: int, end: int) -> int:
        """How long the threads of the request waited for the lock from `begin` to `end`."""
        return sum(
            last - first
            for thread in {row[3] for row in self.of["works"][number]}
            for first, last, _wait in self.waited.get(thread, Spans(())).within(begin, end)
        )

    def split_all(self, route: str) -> list[Json]:
        return [
            self.split(number, begin, end) for number, title, begin, end in self.requests if title == route
        ]

    def long_holds(self, least_ms: float) -> Counter[tuple[str, int]]:
        """The holds of `least_ms` and more by their work, with their length in whole ms."""
        return Counter(
            (self.label(hold[2], (hold[0] + hold[1]) // 2), (hold[1] - hold[0]) // 1_000_000)
            for hold in self.holds.rows
            if hold[1] - hold[0] >= least_ms * MS
        )


# --- the server's log ---


ACQUIRED = re.compile(r"^(\d+\.\d+) (\d+) LOG:\s+process \d+ acquired (\S+) on (.*) after ([\d.]+) ms")
SETTINGS = {"log_lock_waits": "on", "deadlock_timeout": "1ms", "log_line_prefix": "%n %p "}


class ServerLog:
    """PostgreSQL names every wait for a lock of 1 ms and more inside the `with` block. That changes its log and when
    its check for a deadlock begins, and gives no statement a lock sooner or later."""

    def __init__(self) -> None:
        self.path = Path(os.environ["BENCH_PG_LOG"])
        self.offset = time.time() - now()

    def _set(self, clause: Callable[[str, str], str]) -> None:
        import psycopg

        with psycopg.connect(os.environ["AGENT_HUB_TEST_POSTGRES"], autocommit=True) as admin:
            for name, value in SETTINGS.items():
                admin.execute(clause(name, value).encode())
            admin.execute("SELECT pg_reload_conf()")
        time.sleep(0.5)

    def __enter__(self) -> ServerLog:
        self._set(lambda name, value: f"ALTER SYSTEM SET {name} = '{value}'")
        return self

    def __exit__(self, *_error: object) -> None:
        self._set(lambda name, _value: f"ALTER SYSTEM RESET {name}")

    def waits(self) -> list[tuple[int, int, int, str]]:
        """Every wait: its begin and end (`perf_counter`, ns), the backend, the kind of lock and what it was for."""
        found = []
        for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
            if match := ACQUIRED.match(line):
                ended = ns(float(match[1]) - self.offset)
                what = re.sub(r"\d+", "N", f"{match[3]} on {match[4]}")
                found.append((ended - round(float(match[5]) * MS), ended, int(match[2]), what))
        return found


# --- the driving process ---


def grouped(found: Json) -> str:
    """`burst 50 pull 8`: whole ms by the work that held the lock, the rest of the hub's work together."""
    shown = Counter[str]()
    for title, spent in found.items():
        shown[title if title in ("burst", "push", "pull", "loop", "-") else "rest"] += spent
    return " ".join(f"{title[:2]}{spent / MS:.0f}" for title, spent in shown.most_common() if spent >= MS / 2)


def held_by(one: Json) -> Json:
    """Who held the lock while the push's thread waited for it, its work waited for a thread or the loop waited."""
    return dict(Counter(one["lock"]) + Counter(one["hand"]) + Counter(one["wait"]))


def told(one: Json) -> str:
    """One push in one line, in ms (module docstring)."""
    parts = Counter(one["parts"])
    loop = "/".join(f"{parts[name] / MS:.0f}" for name in ("own", "wait", "other", "idle"))
    inside = sum(spent for spent, _what in one["inside"])
    beside = one["beside"]
    return (
        f"{one['ns'] / MS:.1f}|db{parts['db'] / MS:.0f}({len(one['statements'])};{inside / MS:.0f})"
        f" py{parts['py'] / MS:.0f} lock{parts['lock'] / MS:.0f}({one['lock_waits']}x<{one['longest_wait'] / MS:.0f})"
        f" hand{parts['hand'] / MS:.0f} loop{loop} by({grouped(held_by(one))})"
        f" p{parts['pool'] / MS:.0f} e{parts['else'] / MS:.0f} gc{sum(spent for _who, spent in one['pauses']) / MS:.0f}"
        f" off{one['off_core'] / MS:.0f} b{beside.get('push', 0)}+{beside.get('pull', 0)}"
    )


def together(title: str, found: list[Json]) -> str:
    """The parts of all these pushes added up, for each push on average."""
    if not found:
        return f"{title}: none"
    count = len(found)
    parts, lock = Counter[str](), Counter[str]()
    for one in found:
        parts.update(one["parts"])
        lock.update(held_by(one))
    names = ("db", "py", "lock", "hand", "pool", "else", "own", "wait", "other", "idle")
    each = " ".join(f"{name} {parts[name] / MS / count:.1f}" for name in names)
    holders = " ".join(f"{name} {spent / MS / count:.1f}" for name, spent in lock.most_common(6))
    waits = sum(one["lock_waits"] for one in found) / count
    whole = sum(one["ns"] for one in found) / MS / count
    return f"{title}: {count}, each {whole:.1f} = {each}; held by: {holders}; {waits:.0f} waits"


def statement_lines(found: list[Json], most: int) -> list[str]:
    """The statements of these pushes by their text: how often, all together, the largest, and its wait for the lock."""
    rows: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for one in found:
        for text, spent, waiting, _at in one["statements"]:
            rows[text].append((spent, waiting))
    ordered = sorted(rows.items(), key=lambda row: -sum(spent for spent, _waiting in row[1]))
    lines = []
    for text, spent in ordered[:most]:
        all_of, waiting = (sum(row[index] for row in spent) / MS for index in (0, 1))
        largest = max(spent)
        lines.append(
            f" {len(spent)}x {all_of:.0f} ms, {waiting:.0f} of it lock; most {largest[0] / MS:.1f}"
            f" ({largest[1] / MS:.1f}): {text[:46]}"
        )
    return lines


def report(name: str, raw: Path, waits: list[tuple[int, int, int, str]], over: float, out: Json) -> list[str]:
    """The lines of one recorded turn, with every push over `over` ms, and everything of it into `out`."""
    lines, pushes = [], {}
    for phase in ("quiet", "bursts"):
        record = Phase(raw, phase, waits)
        pushes[phase] = record.split_all(PUSH)
        wrong = sum(abs(one["ns"] - sum(one["parts"].values())) > MS / 10 for one in pushes[phase])
        lines.append(
            f"{name} {phase}: {record.kept['events']} lock events, {record.odd} out of order;"
            f" {wrong} pushes whose parts do not add up"
        )
        if phase == "bursts":
            longest = record.long_holds(5)
            by_work: dict[str, list[int]] = defaultdict(list)
            for (title, length), count in longest.items():
                by_work[title] += [length] * count
            told_holds = [f"{title} {len(all_of)}x <= {max(all_of) + 1} ms" for title, all_of in by_work.items()]
            lines.append(f" holds of 5 ms and more: {', '.join(sorted(told_holds)[:8]) or 'none'}")
        out[phase]["split"] = pushes[phase]
    slow = sorted((one for one in pushes["bursts"] if one["ns"] > over * MS), key=lambda one: -one["ns"])
    lines.append(together(" quiet", pushes["quiet"]))
    lines.append(together(" bursts, over", slow))
    lines.append(
        together(" bursts, met, within", [one for one in pushes["bursts"] if one["met"] and one["ns"] <= over * MS])
    )
    inside = Counter(what for one in slow for _spent, what in one["inside"])
    lines.append(f" locks in PostgreSQL in the slow ones: {dict(inside.most_common(4)) or 'none'}")
    lines += [f" {told(one)}" for one in slow[:SHOWN_MOST]]
    if len(slow) > SHOWN_MOST:
        lines.append(f" and {len(slow) - SHOWN_MOST} more, all in the file of --out")
    lines += statement_lines(slow, 6)
    return lines


def build(folder: Path) -> Path:
    library = folder / "lock_trace.so"
    include = f"-I{sys.base_prefix}/include/python{sys.version_info.major}.{sys.version_info.minor}"
    command = ["gcc", "-O2", "-shared", "-fPIC", include, "-o", str(library), str(HERE / "lock_trace.c")]
    subprocess.run([*command, "-ldl", "-lpthread"], check=True)  # noqa: S603
    return library


def main() -> int:
    parser = argparse.ArgumentParser(description="where the time of every slow push went")
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--interval-ms", type=float, default=0.2, help="the interval the hub serves with")
    parser.add_argument("--turns", type=int, default=2, help="the recorded turns, after one without recording")
    parser.add_argument("--rounds", type=int, default=served.ROUNDS)
    parser.add_argument("--quiet-rounds", type=int, default=served.QUIET_ROUNDS)
    parser.add_argument("--round-s", type=float, default=served.ROUND_S)
    parser.add_argument("--raw", type=Path, default=Path("/tmp/push-parts"))  # noqa: S108
    parser.add_argument("--over-ms", type=float, default=100.0, help="shows the pushes over this; lower to try it")
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.serve is not None:
        order = json.loads(options.serve.read_text(encoding="utf-8"))
        return served.serve(order, Recorder(order))
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("lock_trace.c reads the interpreter lock of CPython 3.12")
    options.raw.mkdir(parents=True, exist_ok=True)
    library = build(options.raw)
    every, valid, kept = None, True, []
    for number in range(options.turns + 1):
        folder = options.raw / f"turn-{number}"
        folder.mkdir(exist_ok=True)
        extra = {"raw": str(folder), "library": str(library)}
        environ = {**os.environ, "LD_PRELOAD": str(library)}
        script: Json = {"script": __file__, "extra": extra, "environ_of_hub": environ} if number else {}
        with ServerLog() as log:
            found = served.turn(options.interval_ms, every, options, **script)
            waits = log.waits()
        every = found["every"]
        valid = valid and not found["bursts"]["wrong"]
        title = f"turn {number}, {'recorded' if number else 'not recorded'}"
        print("\n".join(served.told(title, found)), flush=True)
        if number:
            begun = time.monotonic()
            print("\n".join(report(f"turn {number}", folder, waits, options.over_ms, found)), flush=True)
            print(f" read in {time.monotonic() - begun:.0f} s", flush=True)
        kept.append(found)
        if options.out is not None:
            options.out.write_text(json.dumps(kept), encoding="utf-8")
    print(f"a group about every {every:.2f} s; every turn valid: {valid}", flush=True)
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
