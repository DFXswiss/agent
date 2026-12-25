"""The load of the case "bursts as measured in production at night", and the proof that it is that load.

What production showed (`docs/platform/measurements/outbox-push.md`, "The interpreter in production at night"): in 15 %
of the windows of about 50 ms the hub's threads together used more than 80 % of a core; a single thread took more than
60 % of a window for at most 44 ms; one pool thread returned with 30 to 44 ms about every 1.4 s.

How the load is built (`Bursts`), all of it plain Python code that holds the interpreter lock:

- One thread computes 30 to 44 ms alone, about every 1.4 s (`RETURN_EVERY`).
- Three threads begin together and compute 30 to 44 ms each, about every 0.55 s (`GROUP_EVERY`). They take turns at the
  lock, so a group keeps the interpreter busy for about 90 to 132 ms and no thread of it fills a window alone.
- Each length is CPU time of its thread, as /proc counts it, and is drawn anew for every burst; so is each pause, up to
  half longer or shorter. Both come from a fixed seed, so every run gets the same bursts.

Single bursts of 30 to 44 ms alone could not give the 15 %: a window of 50 ms is over 80 % only while a burst covers
40 ms of it, which such a burst does in one window of seven, so more than 20 of them a second would be needed.

Beside the pushes the sum counts: production's figures hold the hub's own work, its pushes included, so load and pushes
together must fill about 15 % of the windows, not the load alone. So the pushes do not follow each other without a pause
(`rounds`), and the groups come as much more seldom as the pushes fill windows themselves (`group_every`). To meet the
load all the same, the group of a round waits until its first push has reached the hub (`push_began`) and begins up to
`LATEST` later. A group that came by the clock met few pushes at an interval of 5 ms: it held up the client, which runs
in the same process, so the push began only once the group was over.

The proof (`Windows`, `summary`): a process of its own reads the CPU time of every thread of this process from
/proc/<pid>/task/*/schedstat every 50 ms, as production was read, so it neither needs the interpreter lock nor disturbs
the load. `python outbox_push_bursts.py` runs the load alone for 32 s and prints the figures.
"""

# ruff: noqa: T201
# (a measurement script, outside the linted paths of the Makefile like `review-claim/`)

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

SHORTEST, LONGEST = 0.030, 0.044
"""The CPU time of one thread's burst (s)."""
RETURN_EVERY = 1.4
GROUP_EVERY = 0.55
GROUP = 3
WINDOW = 0.050
FULL, SINGLE = 0.80, 0.60
"""A window is busy above `FULL` of a core for all threads together; one thread fills it above `SINGLE`."""
SHARE = (0.12, 0.18)
"""The share of busy windows the load alone must have; production had 0.15."""
TARGET = 0.15
AIM = 0.125
"""The share the groups are laid out for beside pushes. Bursts and pushes together fill about 2.5 points more than the
sum of both alone, because they lengthen each other: laid out for 0.15 the turns of 8 items filled 16.9 to 18.1 %."""
SECONDS = 32.0
"""How long production was read, and how long the load alone is checked."""
PUSH_EVERY = 1.5
"""The least time between the groups two rounds of pushes meet (s)."""
LATEST = 0.020
"""The group of a round begins at a chance moment up to this long after the round's first push reached the hub (s)."""


def group_every(own: float) -> float:
    """How often the groups come when the pushes alone fill the share `own` of the windows, so that both together fill
    about `TARGET` (`AIM`); at least a fifth of the groups stays."""
    return GROUP_EVERY * TARGET / max(AIM - own, TARGET / 5)


@dataclass(frozen=True)
class Burst:
    """One burst of one thread: when it began and ended, and the CPU time it took (s)."""

    kind: str
    begun: float
    ended: float
    cpu: float


def compute(seconds: float) -> float:
    """Hold the interpreter with Python code until this thread used `seconds` of CPU time; the time it used."""
    begun, number = time.thread_time(), 0
    while (used := time.thread_time() - begun) < seconds:
        for _ in range(200):
            number += 1
    return used


class Bursts:
    """The threads of the load, running inside the `with` block."""

    def __init__(self, every: float = GROUP_EVERY, *, computing: bool = True, pushed: bool = False) -> None:
        """`every`: how often a group comes (s). `pushed`: pushes run beside the load, at its `rounds`. Without
        `computing` nothing computes, only the `rounds` are given."""
        self.every, self.computing, self.pushed = every, computing, pushed
        self._turn = threading.Condition()
        self._armed, self._called = False, 0
        self.done: list[Burst] = []
        self.threads: list[int] = []
        """The kernel's IDs of the threads, which /proc names."""
        self._stop = threading.Event()
        self._began = 0.0
        members = [("return", 0)] + [("group", number) for number in range(GROUP)]
        self._ready = threading.Barrier(len(members) + 1)
        self._threads = [
            threading.Thread(target=self._run, args=member, name=f"bench-burst-{member[0]}-{member[1]}", daemon=True)
            for member in members
        ]

    def _starts(self, kind: str) -> Iterator[tuple[float, list[float], int, float]]:
        """When each burst of `kind` begins, the length of each of its threads, the round it belongs to (0: none) and
        how long it begins after that round's first push: the same for all of them."""
        chance = random.Random(f"outbox-push-{kind}")  # noqa: S311 - a fixed sequence, not a secret
        every, spread, count = (RETURN_EVERY, 0.1, 1) if kind == "return" else (self.every, 0.5, GROUP)
        at, last, rounds = 0.0, 0.0, 0
        while True:
            at += every * chance.uniform(1 - spread, 1 + spread)
            lengths, later = [chance.uniform(SHORTEST, LONGEST) for _ in range(count)], chance.uniform(0, LATEST)
            meets = self.pushed and kind == "group" and at - last >= PUSH_EVERY
            if meets:
                last, rounds = at, rounds + 1
            yield at, lengths, rounds if meets else 0, later

    def _run(self, kind: str, number: int) -> None:
        self.threads.append(threading.get_native_id())
        self._ready.wait()
        for at, lengths, turn, later in self._starts(kind):
            if self._stop.wait(max(0.0, self._began + at - time.perf_counter())):
                return
            if turn:
                with self._turn:
                    self._turn.wait_for(lambda turn=turn: self._called >= turn or self._stop.is_set())
                if self._stop.wait(later):
                    return
            if not self.computing:
                continue
            begun = time.perf_counter()
            used = compute(lengths[number])
            self.done.append(Burst(kind, begun, time.perf_counter(), used))

    def __enter__(self) -> Bursts:
        for thread in self._threads:
            thread.start()
        self._began = time.perf_counter()
        self._ready.wait()
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._stop.set()
        with self._turn:
            self._turn.notify_all()
        for thread in self._threads:
            thread.join(5)

    def rounds(self) -> Iterator[float]:
        """When each round of pushes is sent (`time.perf_counter`), without an end; the caller sends it before it asks
        for the next."""
        for at, _lengths, turn, _later in self._starts("group"):
            if turn:
                self._armed = True
                yield self._began + at

    def push_began(self) -> None:
        """A push reached the hub: the first one of a round lets the group of that round begin."""
        if not self._armed:
            return
        with self._turn:
            if self._armed:
                self._armed = False
                self._called += 1
                self._turn.notify_all()

    def met(self, begun: float, ended: float) -> bool:
        """Whether a burst ran at any time from `begun` to `ended` (`time.perf_counter`)."""
        return any(burst.begun < ended and burst.ended > begun for burst in list(self.done))


@dataclass(frozen=True)
class Window:
    """One window: its length and the CPU time each thread used in it (s)."""

    seconds: float
    threads: dict[int, float]

    def share(self, only: list[int] | None = None) -> float:
        return sum(used for thread, used in self.threads.items() if only is None or thread in only) / self.seconds

    def full(self) -> bool:
        return self.share() > FULL

    def largest(self) -> float:
        return max(self.threads.values(), default=0.0)


class Windows:
    """The CPU time of this process's threads in windows of `WINDOW`, read by another process inside the `with` block."""

    def __init__(self) -> None:
        self.found: list[Window] = []

    def __enter__(self) -> Windows:
        self._reader = subprocess.Popen(  # noqa: S603 - this file, with this interpreter
            [sys.executable, "-I", str(Path(__file__).resolve()), "read", str(os.getpid())],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self._reader.stdout is not None
        assert self._reader.stdout.readline() == "ready\n"
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        read, _ = self._reader.communicate("", timeout=30)
        self.found = [
            Window(seconds, {int(thread): used for thread, used in threads.items()})
            for seconds, threads in json.loads(read)
        ]


def _used(pid: str) -> dict[str, int]:
    """The CPU time (ns) of every thread of `pid`: the first figure of its `schedstat`."""
    found = {}
    for task in os.listdir(f"/proc/{pid}/task"):
        try:
            with open(f"/proc/{pid}/task/{task}/schedstat", encoding="ascii") as source:
                found[task] = int(source.read().split()[0])
        except (FileNotFoundError, ProcessLookupError):  # the thread ended
            continue
    return found


def read(pid: str) -> None:
    """The reader's process: one window after another until its input is closed, then all of them as JSON."""
    stopped = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), stopped.set()), daemon=True).start()
    at, before, windows = time.perf_counter(), _used(pid), []
    print("ready", flush=True)
    while not stopped.wait(WINDOW):
        now, after = time.perf_counter(), _used(pid)
        used = {task: (ns - before.get(task, 0)) / 1e9 for task, ns in after.items() if ns > before.get(task, 0)}
        windows.append((now - at, used))
        at, before = now, after
    print(json.dumps(windows), flush=True)


@dataclass(frozen=True)
class Summary:
    """The figures of a load, to be laid beside production's."""

    lines: list[str]
    wrong: list[str]
    """What does not match production's figures, empty when the load is what it claims to be."""
    busy: float = 0.0
    """The share of the windows over 80 % of a core."""


def summary(load: Bursts, windows: list[Window], *, alone: bool) -> Summary:
    """All threads of the process count, as in production; beside the pushes they are part of the sum."""
    seconds = sum(window.seconds for window in windows)
    busy = sum(window.full() for window in windows) / len(windows)
    own = sum(window.share(load.threads) > FULL for window in windows) / len(windows)
    filled = [window.largest() * 1000 for window in windows if window.largest() > SINGLE * window.seconds]
    lengths = [burst.cpu * 1000 for burst in load.done]
    returns = [burst.begun for burst in load.done if burst.kind == "return"]
    pauses = [later - earlier for earlier, later in zip(returns, returns[1:], strict=False)]
    groups = sum(burst.kind == "group" for burst in load.done) // GROUP
    every = sum(pauses) / len(pauses) if pauses else 0.0
    core = sum(window.share() * window.seconds for window in windows) / seconds
    lines = [
        f"{len(windows)} windows of {1000 * seconds / len(windows):.1f} ms in {seconds:.1f} s; all threads"
        f" {100 * core:.0f} % of a core (production 32 %)",
        f"windows over 80 % of a core: all threads {100 * busy:.1f} %, the load's threads {100 * own:.1f} %"
        " (production 15 %)",
        f"bursts: {len(lengths)} of one thread, {min(lengths, default=0):.1f} to {max(lengths, default=0):.1f} ms of"
        f" CPU (production 30 to 44 ms); {groups} groups of {GROUP} threads at once",
        f"the thread that returns: {len(returns)} times, every {every:.2f} s (production about 1.4 s)",
        f"windows one thread filled over 60 %: {len(filled)}, the most {max(filled, default=0.0):.1f} ms"
        " (production at most 44 ms)",
    ]
    wrong = []
    if not lengths or min(lengths) < SHORTEST * 1000 or max(lengths) > LONGEST * 1000 + 1:
        wrong.append("a burst is not 30 to 44 ms long")
    if not SHARE[0] <= busy <= SHARE[1]:
        wrong.append(f"{100 * busy:.1f} % of the windows are busy, not about 15 %")
    if alone and not 1.3 <= every <= 1.5:
        wrong.append(f"the thread returns every {every:.2f} s, not about every 1.4 s")
    return Summary(lines, wrong, busy)


def alone(seconds: float = SECONDS) -> Summary:
    """The load without any push, for `seconds`."""
    with Bursts() as load, Windows() as windows:
        time.sleep(seconds)
    return summary(load, windows.found, alone=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["read"]:
        read(sys.argv[2])
    else:
        checked = alone()
        print("\n".join([*checked.lines, *(f"WRONG: {text}" for text in checked.wrong)]))
        sys.exit(bool(checked.wrong))
