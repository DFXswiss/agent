"""Which statement waited for which lock, for how long, and what the transaction that held it was doing.

PostgreSQL itself is the witness. With `log_lock_waits` it writes a line once a statement has waited `deadlock_timeout`
for a lock, naming the lock, the row and the backend that holds it, and a second line with the length of the whole wait
when the statement got the lock. `Waits` lowers `deadlock_timeout` to `LEAST_MS` for the time of the measurement and
gives the server its former settings back afterwards. That changes the log and the moment the check for a deadlock
begins, nothing else: no statement gets a lock sooner or later by it, and a deadlock is still ended in the same way.

The log does not say what the holder did. So a process of its own reads the log as it grows, and from the line of a wait
until its end it asks PostgreSQL every millisecond or two for the holder's state and its current or last statement, when
its transaction began, and whether `pg_locks` shows it as the holder of that same transaction ID. It never
takes the interpreter lock of the hub, and while nothing waits it only looks at the end of the file; during a wait its
looks take a little of the machine's time, beside pushes that are waiting already.

Whether the holder is a push is not guessed from its statements: the hub's process notes the backend of every push
(`Pushes`), and a wait is laid beside them by backend and time.
"""

# (a measurement script, outside the linted paths of the Makefile like `review-claim/`)

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any

import psycopg
from psycopg import sql

LEAST_MS = 5
"""A wait shorter than this leaves no line in the log (ms)."""
SETTINGS = {"log_lock_waits": "on", "deadlock_timeout": f"{LEAST_MS}ms", "log_line_prefix": "%n [%p] "}
"""What the measured server logs, and the time and backend each line begins with."""
HEAD = ("INSERT INTO hub.scope_head", "WITH heads AS (INSERT INTO hub.scope_head")
"""How the statement that takes the scope heads begins: before the items of a push, or as the first of its last pipeline."""
CLOCK = 0.003
"""The log gives a line's time in whole ms and after the event it names (s)."""
IDLE_PAUSE, SAMPLE_PAUSE = 0.002, 0.001
"""How long the reader sleeps between two looks at the log, and between two looks at a holder (s)."""
_LINE = re.compile(r"^(\d+\.\d+) \[(\d+)\] (\w+): +(.*)$")
_WAIT = re.compile(r"^process (\d+) (still waiting for|acquired) (\S+) on (.+?) after ([\d.]+) ms$")
_HOLDER = re.compile(r"^Process(?:es)? holding the lock: ([\d, ]+)\.")
_ROW = re.compile(r'(tuple \(\d+,\d+\)) in relation "([^"]+)"')
_SAMPLE = (
    "SELECT a.pid, a.state, a.query, extract(epoch FROM a.xact_start)::float8,"
    " extract(epoch FROM clock_timestamp())::float8,"
    " EXISTS (SELECT 1 FROM pg_locks w JOIN pg_locks h ON h.locktype = 'transactionid'"
    " AND h.transactionid = w.transactionid AND h.granted AND h.pid = a.pid"
    " WHERE w.pid = %s AND NOT w.granted AND w.locktype = 'transactionid')"
    " FROM pg_stat_activity a WHERE a.pid = ANY(%s)"
)


def brief(text: str) -> str:
    """A statement's first words, enough to tell it from the others of a push."""
    text = " ".join(text.split())
    found = re.match(r"(?:WITH \w+ AS \()?((?:INSERT INTO|UPDATE|DELETE FROM) \S+)", text)
    if found:
        return found[1]
    found = re.match(r"SELECT .*? FROM (\S+)", text)
    return f"SELECT {found[1]}" if found else text[:32]


@dataclass
class Wait:
    """One wait: the statement, the lock, how long, who held it, and what the holder showed meanwhile."""

    pid: int
    ended: float
    ms: float
    lock: str
    row: str
    statement: str
    holder: int = 0
    transaction: float | None = None
    """When the holder's transaction began (s since the epoch); None when no look at it came in time."""
    confirmed: bool = False
    """`pg_locks` showed the holder with the transaction ID the statement waited for."""
    seen: list[tuple[float, str, str]] = field(default_factory=list)
    """When (s since the epoch), the holder's state, its current or last statement."""

    @property
    def begun(self) -> float:
        return self.ended - self.ms / 1000

    @property
    def head(self) -> bool:
        return self.statement.startswith(HEAD)


@dataclass(frozen=True)
class Pushes:
    """What the hub's process knows itself: which backend ran which device's push from when on, how long each statement
    of the scope heads took, and which turn, load and case ran."""

    begun: list[tuple[float, int, str]]
    heads: list[tuple[float, float]]
    """When each insert of the scope heads had its answer (s since the epoch) and its ms."""
    where: list[tuple[float, str]]

    def place(self, at: float) -> str:
        return next((name for since, name in reversed(self.where) if since <= at), "before the first turn")

    def of(self, pid: int, since: float | None, until: float) -> str | None:
        """The device whose push the backend began last until `until`, in the transaction that is open since `since`;
        None for no push. A push begins inside its transaction; `CLOCK` is what the times may differ."""
        for begun, backend, device in reversed(self.begun):
            if backend == pid and begun <= until + CLOCK:
                return device if since is None or begun >= since - CLOCK else None
        return None


class Log:
    """The lines of the server's log about waits, taken apart as they come."""

    def __init__(self) -> None:
        self.open: dict[int, Wait] = {}
        """The waits that last, by the backend that waits."""
        self.done: list[Wait] = []
        self._rest = ""
        self._at: Wait | None = None

    def feed(self, text: str) -> None:
        *lines, self._rest = (self._rest + text).split("\n")
        for line in lines:
            self._line(line)

    def _line(self, line: str) -> None:
        parts = _LINE.match(line)
        if parts is None:  # a further line of the message before
            return
        at, pid, kind, text = float(parts[1]), int(parts[2]), parts[3], parts[4]
        if kind not in ("DETAIL", "CONTEXT", "STATEMENT", "HINT"):
            self._at = None
            found = _WAIT.match(text)
            if found is None:
                return
            wait = self.open.get(pid)
            if wait is None:
                wait = self.open[pid] = Wait(pid, at, 0.0, "", "", "")
            wait.ended, wait.ms, wait.lock = at, float(found[5]), f"{found[3]} on {found[4]}"
            if found[2] == "acquired":
                self.done.append(self.open.pop(pid))
            self._at = wait
        elif self._at is not None and self._at.pid == pid:
            holder, row = _HOLDER.match(text), _ROW.search(text)
            if kind == "DETAIL" and holder:
                self._at.holder = int(holder[1].split(",")[0])
            elif kind == "CONTEXT" and row:
                self._at.row = f'{row[1]} in relation "{row[2]}"'
            elif kind == "STATEMENT":
                self._at.statement = text[:400]


def read(path: str) -> None:
    """The reader's process: follows the log from its present end until its input is closed, then prints the waits."""
    connection = psycopg.connect(**json.loads(sys.stdin.readline()), autocommit=True)
    connection.execute("SET application_name = 'outbox_push_waits'")
    connection.execute("SET client_encoding = 'UTF8'")
    stopped = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), stopped.set()), daemon=True).start()
    log = Log()
    with open(path, encoding="utf-8", errors="replace") as source:
        source.seek(0, 2)
        print("ready", flush=True)
        while not stopped.is_set():
            log.feed(source.read())
            for wait in list(log.open.values()):
                if not wait.holder:
                    continue
                for _pid, state, query, since, at, same in connection.execute(_SAMPLE, (wait.pid, [wait.holder])):
                    wait.seen.append((at, state or "", brief(query or "")))
                    if same:  # still the holder at this look, so the transaction seen is the one waited for
                        wait.confirmed, wait.transaction = True, since
            time.sleep(SAMPLE_PAUSE if log.open else IDLE_PAUSE)
        time.sleep(0.1)
        log.feed(source.read())
    print(json.dumps([vars(wait) for wait in log.done]), flush=True)


class Waits:
    """The settings and the reader inside the `with` block; `found` holds every wait afterwards."""

    def __init__(self, admin: dict[str, Any], path: str | None) -> None:
        """`path`: the server's log on this machine; None or absent: nothing is proven, and the report says so."""
        self.found: list[Wait] = []
        self.path = path if path and Path(path).is_file() else None
        self.missing = "" if self.path else "the server's log is not readable here (BENCH_PG_LOG)"
        """Why nothing is proven; empty when the waits were read."""
        self._admin = {name: str(value) for name, value in admin.items()}
        self._former: dict[str, str] = {}

    def _set(self, connection: psycopg.Connection[Any], values: dict[str, str]) -> None:
        for name, value in values.items():
            connection.execute(
                sql.SQL("ALTER SYSTEM SET {} = {}").format(sql.Identifier(name), sql.Literal(value)), prepare=False
            )
        connection.execute("SELECT pg_reload_conf()")
        time.sleep(0.5)  # every backend takes the settings over before its next statement

    def __enter__(self) -> Waits:
        if self.path is None:
            return self
        with psycopg.connect(**self._admin, autocommit=True) as connection:
            connection.execute("SET client_encoding = 'UTF8'")
            for name in SETTINGS:
                [(self._former[name],)] = connection.execute("SELECT current_setting(%s)", (name,)).fetchall()
            self._set(connection, SETTINGS)
        self._reader = subprocess.Popen(  # noqa: S603 - this file, with this interpreter
            [sys.executable, "-I", str(Path(__file__).resolve()), "read", self.path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self._reader.stdin is not None and self._reader.stdout is not None
        self._reader.stdin.write(json.dumps(self._admin) + "\n")
        self._reader.stdin.flush()
        assert self._reader.stdout.readline() == "ready\n"
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        if self.path is None:
            return
        try:
            written, _ = self._reader.communicate("", timeout=60)
            self.found = [
                Wait(**{**each, "seen": [tuple(look) for look in each["seen"]]}) for each in json.loads(written)
            ]
        except (OSError, ValueError, subprocess.TimeoutExpired) as failed:  # the pushes' figures count all the same
            self._reader.kill()
            self.path, self.missing = None, f"the reader of the server's log failed ({type(failed).__name__})"
        finally:
            with psycopg.connect(**self._admin, autocommit=True) as connection:
                self._set(connection, self._former)


def _holder(wait: Wait, pushes: Pushes) -> str:
    """Who held the lock, seen from the push that waited."""
    own = pushes.of(wait.pid, None, wait.ended)
    other = pushes.of(wait.holder, wait.transaction, wait.begun)
    if other is None:
        return "no push"
    return "a push of the same device" if other == own else "a push of the other device"


def _meanwhile(wait: Wait) -> list[str]:
    """What each look at the holder during the wait showed."""
    return [
        f"in {statement}" if state == "active" else f"idle after {statement}"
        for at, state, statement in wait.seen
        if at <= wait.ended
    ]


def _each(wait: Wait, pushes: Pushes) -> str:
    """One wait in full."""
    row = f", {wait.row}" if wait.row else ""
    if wait.transaction is None:
        opened = "its transaction not seen in time"
    else:
        open_ms = max(0.0, wait.begun - wait.transaction) * 1000
        opened = f"its transaction open for about {open_ms:.0f} ms when the wait began"
    if wait.confirmed:
        opened += ", its transaction ID in pg_locks"
    order = list(dict.fromkeys(_meanwhile(wait)))
    return (
        f"{wait.ms:.1f} ms, {pushes.place(wait.begun)}: backend {wait.pid} in {brief(wait.statement)} waits for"
        f" {wait.lock}{row}; held by backend {wait.holder}, {_holder(wait, pushes)}, {opened};"
        f" the holder meanwhile: {' > '.join(order) or 'not seen'}"
    )


def _counted(values: Iterable[str]) -> str:
    return ", ".join(f"{name} {count}" for name, count in Counter(values).most_common())


def every(waits: Sequence[Wait], pushes: Pushes) -> list[str]:
    """Every wait by its turn, load and case: ms and `o` for a push of the other device, `s` for one of the same device,
    `n` for no push; a wait of another statement than the insert of the scope heads names it."""
    found: dict[str, list[str]] = {}
    for wait in waits:
        mark = {"a push of the other device": "o", "a push of the same device": "s"}.get(_holder(wait, pushes), "n")
        name = "" if wait.head else f"({brief(wait.statement)})"
        found.setdefault(pushes.place(wait.begun), []).append(f"{wait.ms:.1f}{mark}{name}")
    lines = [f"{place}: {' '.join(some)}" for place, some in found.items()]
    title = f"== every wait for a lock of {LEAST_MS} ms and more, ms and holder (o other device, s same, n no push)"
    return [title, *lines]


def proof(waits: Sequence[Wait], pushes: Pushes, *, missing: str = "", full: int = 3) -> list[str]:
    """What the waits prove about the insert of the scope heads, short enough for the end of a run's output."""
    title = f"== proof: waits for a lock inside PostgreSQL of {LEAST_MS} ms and more"
    if missing:
        return [title, f"NOT PROVEN: {missing}"]
    heads = sorted((wait for wait in waits if wait.head), key=lambda wait: wait.ms, reverse=True)
    slow = [(at, ms) for at, ms in pushes.heads if ms >= LEAST_MS]
    # a wait belongs to the insert whose time in the hub encloses it
    covered = {
        (at, ms): max(
            (wait.ms for wait in heads if at - ms / 1000 - CLOCK <= wait.begun and wait.ended <= at + CLOCK),
            default=None,
        )
        for at, ms in slow
    }
    without = [ms for (_at, ms), wait_ms in covered.items() if wait_ms is None]
    lines = [
        title,
        f"insert of the scope heads: {len(heads)} waits, the longest {heads[0].ms if heads else 0:.1f} ms; {len(slow)}"
        f" inserts took {LEAST_MS} ms or more in the hub, {len(slow) - len(without)} of them hold such a wait; the"
        f" longest without one {max(without, default=0):.1f} ms",
    ]
    if heads:
        locks = (
            re.sub(r"\d+", "N", wait.lock) + (" for a row of scope_head" if "scope_head" in wait.row else "")
            for wait in heads
        )
        lines += [
            f"lock: {_counted(locks)}",
            f"holder: {_counted(_holder(wait, pushes) for wait in heads)}; seen in pg_locks with the transaction ID"
            f" waited for: {sum(wait.confirmed for wait in heads)}",
        ]
        looks = Counter(look for wait in heads for look in _meanwhile(wait))
        total = sum(looks.values())
        idle = sum(count for look, count in looks.items() if look.startswith("idle"))
        if total:
            shares = ", ".join(f"{look} {100 * count / total:.0f} %" for look, count in looks.most_common(6))
            lines.append(
                f"the holder at {total} looks during these waits: {100 * idle / total:.0f} % between two statements"
                f" (it waits for the hub); {shares}"
            )
    others = sorted((wait for wait in waits if not wait.head), key=lambda wait: wait.ms, reverse=True)
    lines.append(f"other statements: {len(others)} waits")
    if others:
        lines[-1] += f" ({_counted(brief(wait.statement) for wait in others)}), the longest {others[0].ms:.1f} ms"
    return [*lines, *(_each(wait, pushes) for wait in [*heads[:full], *others[:1]])]


if __name__ == "__main__":
    read(sys.argv[2])
