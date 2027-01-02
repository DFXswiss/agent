#!/usr/bin/env python3
# agent-resources: cpus=8 memory=16GiB
"""How long the devices' calls and their statements wait for the audit lock while many devices work off a backlog.

The load is the one of #5783: `DEVICES` devices each bring a backlog of `BACKLOG` items at once, push it as a runner does
(start to start 100 ms, 500 items, after a push stored in part four times what it stored) and go on reporting, for
`--seconds` a phase. Beside it every device registers an operation every `REGISTER_S` seconds and reads its state every
`STATE_S` seconds. A phase is the number of threads of the hub's process that each want a whole core: the other work of
production's process, which this scene does not have. Every phase gets a database and a hub process of its own
(`agent_hub.cli.serve`, with the hub's own switch interval).

Measured in the hub's process, never at the client (ADR-1191 section 2):

- every device request, by its route, and how many took longer than `LIMIT_MS`;
- every statement of every owner (a request, its work after the answer, a job), as the hub times it itself
  (`agent_hub.http.timing`), the slowest one of each owner with its shape, and how many took longer than `LIMIT_MS`;
- how long the audit lock was held, by owner: from the answer of the statement that took it to the end of its
  transaction. A writer whose lock statement goes out in a pipeline is left out, its statements are not timed singly.

A client that is answered `queued` asks for the answer, as a runner of that hub does; the share of such answers is named.

Usage, as root in the root of a checkout in a fresh VM (`run.sh` of `../device-load` installs what it needs):

    bash docs/platform/measurements/audit-lock/run.sh --title develop --phases 0 1 2
"""

# ruff: noqa: PLC0415, PLR0915
# (a measurement script, outside the linted paths of the Makefile; the hub's process imports no test module)

from __future__ import annotations

import argparse
import contextlib
import gc
import json
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "hub-switch-interval"))

import measure as base  # noqa: E402

Json = dict[str, Any]
DEVICES = 12
BACKLOG = 360
LIMIT_MS = 500.0
LIVE_S = 1.0
"""Every so often a device has `LIVE` new items to report after its backlog."""
LIVE = 6
REGISTER_S = 1.0
STATE_S = 2.0
PUSH_S = 0.1
ASK_S = 0.25
OPERATIONS = "/v1/device/operations"
OUTBOX = "/v1/device/outbox"
STATE = "/v1/device/state"


# --- the hub process ---


class Figures:
    """The requests, the statements and the holds of the audit lock while a phase runs."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, float]] = []
        self.statements: dict[str, list[Any]] = {}
        self.holds: dict[str, list[float]] = defaultdict(list)
        self.longest: dict[str, list[Any]] = {}
        """Of each owner's longest hold: its time, the modules the process loaded meanwhile, and its statements, each
        with its end after the lock and its own time."""
        self.under: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
        self.took = threading.local()
        self.lock = threading.Lock()
        self.now_held: dict[int, list[Any]] = {}
        """By thread: the owner of the running hold and the end of its last statement."""
        self.stops: list[Any] = []
        """What stopped the hub's own code (`watch`): a collection of the garbage collector, a stall of the whole
        process with the time it computed meanwhile, and the stack of a thread that held the lock without a
        statement."""
        self.reads: list[list[float]] = []
        """Every state read: its time from its first statement to its end, its statements' time, and their number."""

    def attach(self, _server: Any) -> None:
        from agent_hub.audit.chain import AUDIT_LOCK
        from agent_hub.http import timing

        request, statement = timing.TIMINGS.request, timing.TIMINGS.statement

        def requested(method: str, route: str, kind: str, seconds: float) -> None:
            request(method, route, kind, seconds)
            if kind == "plain":
                with self.lock:
                    self.requests.append((f"{method} {route}", seconds * 1000))

        def done(name: str, shape: Any, seconds: float, *limit: float) -> None:
            statement(name, shape, seconds, *limit)
            now, text, ms = time.perf_counter(), shape.text, seconds * 1000
            if getattr(self.took, "asked", False) and getattr(self.took, "since", None) is None:
                self.took.since, self.took.line, self.took.modules = now, [], set(sys.modules)
            elif getattr(self.took, "since", None) is not None:
                self.took.line.append(((now - self.took.since) * 1000, ms, text[:70]))
            ended = text.startswith(("COMMIT", "ROLLBACK")) and "TO SAVEPOINT" not in text
            if getattr(self.took, "since", None) is not None:
                self.now_held[threading.get_ident()] = [name, now]
                if ended:
                    self.now_held.pop(threading.get_ident(), None)
            if name == f"GET {STATE}":
                if getattr(self.took, "read", None) is None:
                    self.took.read = [now - seconds, 0.0, 0]
                self.took.read[1] += ms
                self.took.read[2] += 1
                if ended:
                    begun, took, number = self.took.read
                    self.reads.append([(now - begun) * 1000, took, number])
                    self.took.read = None
            with self.lock:
                found = self.statements.setdefault(name, [0, 0, 0.0, ""])
                found[0] += 1
                found[1] += ms > LIMIT_MS
                if ms > found[2]:
                    found[2], found[3] = ms, text[:110]
                since = getattr(self.took, "since", None)
                if since is not None and since != now:
                    counted = self.under[name][text[:160]]
                    counted[0] += 1
                    counted[1] += ms
                if ended and since is not None:
                    held = (now - since) * 1000
                    if held > max(self.holds[name], default=0.0):
                        self.longest[name] = [held, sorted(set(sys.modules) - self.took.modules), self.took.line]
                    self.holds[name].append(held)
                    self.took.since = None

        execute = timing.TimedCursor.execute

        def executed(cursor: Any, query: Any, params: Any = None, **options: Any) -> Any:
            """Notes whether the statement takes the audit lock: other advisory locks have the same text."""
            self.took.asked = (
                isinstance(query, str)
                and "pg_advisory_xact_lock" in query
                and isinstance(params, tuple | list)
                and AUDIT_LOCK in params
            )
            try:
                return execute(cursor, query, params, **options)
            finally:
                self.took.asked = False

        timing.TimedCursor.execute = executed  # type: ignore[method-assign]
        timing.TIMINGS.request = requested  # type: ignore[method-assign]
        timing.TIMINGS.statement = done  # type: ignore[method-assign]
        gc.callbacks.append(self.collected)
        threading.Thread(target=self.run, daemon=True).start()
        threading.Thread(target=self.watch, daemon=True).start()

    def collected(self, step: str, info: Json) -> None:
        """A collection that took at least 20 ms; no other thread runs the hub's code meanwhile."""
        if step == "start":
            self.collecting = time.perf_counter()
        elif (ms := (time.perf_counter() - self.collecting) * 1000) >= 20:
            self.stops.append([ms, f"collection of generation {info['generation']}"])

    def watch(self) -> None:
        """Every 10 ms: a stall of this thread of at least 100 ms, and the stack of a thread that holds the audit lock
        and ended no statement for 60 ms."""
        seen: set[tuple[int, float]] = set()
        while True:
            before, computed = time.perf_counter(), time.process_time()
            time.sleep(0.01)
            now = time.perf_counter()
            if (ms := (now - before) * 1000) >= 100:
                own = (time.process_time() - computed) * 1000
                self.stops.append([ms, f"stall of the process, {own:.0f} ms of it computing"])
            for thread, (name, ended) in list(self.now_held.items()):
                if now - ended < 0.06 or (thread, ended) in seen:
                    continue
                seen.add((thread, ended))
                frame = sys._current_frames().get(thread)
                if frame is not None:
                    found = [f"{Path(one.filename).name}:{one.lineno} {one.name}" for one in traceback.extract_stack(frame)]
                    self.stops.append([(now - ended) * 1000, f"{name}: " + " < ".join(reversed(found[-14:]))])

    @staticmethod
    def spin(stop: threading.Event) -> None:
        value = 0
        while not stop.is_set():
            value = (value * 31 + 7) % 1_000_003

    def run(self) -> None:
        order, stop = json.loads(sys.stdin.readline()), threading.Event()
        result = Path(order["result"])
        with self.lock:
            self.requests.clear()
            self.statements.clear()
            self.holds.clear()
            self.longest.clear()
            self.under.clear()
            self.stops.clear()
            self.reads.clear()
        before, started = base.usage(), time.perf_counter()
        spinning = [threading.Thread(target=self.spin, args=(stop,), daemon=True) for _ in range(order["busy"])]
        for thread in spinning:
            thread.start()
        result.with_suffix(".ready").touch()
        sys.stdin.readline()
        stop.set()
        after, seconds = base.usage(), time.perf_counter() - started
        with self.lock:
            found = {
                "seconds": seconds,
                "cpu_s": after["cpu_s"] - before["cpu_s"],
                "switch_interval_ms": sys.getswitchinterval() * 1000,
                "requests": list(self.requests),
                "statements": {name: list(value) for name, value in self.statements.items()},
                "holds": {name: list(value) for name, value in self.holds.items()},
                "longest": dict(self.longest),
                "stops": list(self.stops),
                "reads": list(self.reads),
                "under": {name: {text: list(one) for text, one in value.items()} for name, value in self.under.items()},
            }
        part = result.with_suffix(".part")
        part.write_text(json.dumps(found), encoding="utf-8")
        part.rename(result)


def serve(environ: Json) -> int:
    from agent_hub import cli
    from agent_hub.config import load_config

    cli.SERVER_OBSERVERS.append(Figures().attach)
    return cli.serve(load_config(environ))


# --- the scene ---


class Reporter:
    """One device: its signer, its items in the order of their numbers, and the registrations it sends."""

    def __init__(self, auth: Any) -> None:
        self.auth = auth
        self.items: list[Json] = []
        self.registrations: list[Json] = []
        self.answers: Counter[str] = Counter()


def build(database: Any, seconds: float) -> list[Reporter]:
    """The organization with its devices, the operations their backlogs report on (registered through the hub's own
    route), the items and the registrations of the run, all sealed before it."""
    from agent_core.record.connection import parse_connection_string
    from agent_hub.config import load_config
    from agent_hub.crypto.encoding import format_time
    from agent_hub.db.pool import open_pool
    from tests.platform.hub import conftest
    from tests.platform.hub.device.support import Fleet
    from tests.platform.hub.operations.support import Ops
    from tests.platform.hub.orgs import support as orgs
    from tests.platform.hub.outbox.support import Outbox, item
    from tests.platform.hub.tasks.support import Desk

    started = datetime.now(UTC)
    clock = conftest.FixedClock(started)
    invite, later = orgs.OrgDraft.invite, format_time(started + timedelta(days=1))

    def valid_invite(self: Any, *args: Any, **options: Any) -> Any:
        """The helper's own default expiry is a date of the tests' fixed clock."""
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
            outbox = Outbox(desk, fleet)
            ops = Ops(outbox, fleet)
            actors = [scene.device, scene.other_device]
            for _ in range(DEVICES - 2):
                actor = world.device()
                world.join(scene.draft, actor, wgs={scene.wg: "device"})
                actors.append(actor)
            desk.execute(
                "UPDATE hub.device SET owner_org = %s WHERE id = ANY(%s::uuid[])", desk.org, [a.id for a in actors]
            )
            reporters = []
            for actor in actors:
                desk.online(actor)
                _task, session = outbox.session(actor)
                found = Reporter(fleet.client(actor).auth)
                found.auth.clock = lambda: datetime.now(UTC)
                signing = fleet.client(actor)

                def add(kind: str, body: Json, into: Reporter = found) -> None:
                    into.items.append(item(len(into.items) + 1, kind, body))

                def output(actor: Any = actor, session: str = session, put: Any = add) -> None:
                    put("event", {"event": scene.session_event(actor, session)})

                def turn(session: str = session, put: Any = add) -> None:
                    for state in ("idle", "working"):
                        put("session_transition", {"session_id": session, "state": state, "reason": None, "at": outbox.now()})

                while len(found.items) < BACKLOG:
                    body = ops.request(session, device=actor)
                    answer = signing.post(OPERATIONS, json=body)
                    assert answer.status_code == 200, answer.text
                    clock.advance(0.02)
                    operation = body["operation_id"]
                    add("operation_transition", {"operation_id": operation, "state": "executing", "at": outbox.now()})
                    result = scene.wg_event(actor, "operation.result", ref=operation)
                    add("event", {"event": result})
                    ended = {"result_event_id": result["header"]["id"], "at": outbox.now()}
                    add("operation_transition", {"operation_id": operation, "state": "succeeded", **ended})
                    output()
                    output()
                    turn()
                    output()
                    output()
                for _ in range(int(seconds / LIVE_S) + 2):
                    for _ in range(LIVE - 2):
                        output()
                    turn()
                found.registrations = [ops.request(session, device=actor) for _ in range(int(seconds / REGISTER_S) + 2)]
                reporters.append(found)
            return reporters
    finally:
        orgs.OrgDraft.invite = invite
        pool.close()


# --- the driving process ---


def drive(reporters: list[Reporter], seconds: float, *, later: list[str]) -> None:
    """The load of one phase (module docstring). `later`: the calls with which the devices say that they take an answer
    later, as a runner does toward a hub that names it."""
    import httpx

    started, errors = time.perf_counter() + 1, list[BaseException]()

    def over() -> bool:
        return time.perf_counter() >= started + seconds

    def answered(client: httpx.Client, one: Reporter, path: str, body: Json, name: str) -> Any:
        """The answer of a call, asked for until it is there; None after a refusal, which is counted."""
        found = client.post(path, json={**body, "later": True} if name in later else body, auth=one.auth)
        one.answers[f"{name} {found.status_code}"] += 1
        key, pause = None, ASK_S
        while found.status_code == 200 and "queued" in found.json():
            one.answers[f"{name} queued"] += 1
            key = found.json()["queued"]
            time.sleep(pause)
            pause = min(1.0, 2 * pause)  # as the runner does
            asked = {"push" if path == OUTBOX else "operation_id": key}
            found = client.post(f"{path}/answer", json=asked, auth=one.auth)
        if found.status_code != 200:
            one.answers[f"{name} refused {found.status_code}"] += 1
            if one.answers[f"{name} refused {found.status_code}"] == 1:
                print(f"{name}: {found.status_code} {found.text[:300]}", flush=True)
            return None
        return found.json()

    def pushes(one: Reporter) -> None:
        at, most = 0, 500
        with httpx.Client(base_url=base.BASE, timeout=120) as client:
            time.sleep(max(0.0, started - time.perf_counter()))
            while not over():
                begun = time.perf_counter()
                ready = BACKLOG + LIVE * int((begun - started) / LIVE_S)
                batch = one.items[at : min(ready, at + most)]
                if batch:
                    found = answered(client, one, OUTBOX, {"items": batch}, "push")
                    if found is not None:
                        for result in found["results"]:
                            one.answers[f"item {result['status']}"] += 1
                        stored = found["acked_through"] - at
                        at = found["acked_through"]
                        if at >= BACKLOG and not one.answers["backlog done (s)"]:
                            one.answers["backlog done (s)"] = round(time.perf_counter() - started)
                        most = 500 if stored == len(batch) else min(500, max(32, 4 * stored))
                time.sleep(max(0.0, begun + PUSH_S - time.perf_counter()))

    def paced(every: float, one: Reporter, index: int, call: Callable[[httpx.Client, int], None]) -> None:
        with httpx.Client(base_url=base.BASE, timeout=120) as client:
            number, due = 0, started + every * index / len(reporters)
            while due < started + seconds:
                time.sleep(max(0.0, due - time.perf_counter()))
                if over():
                    return
                call(client, number)
                number, due = number + 1, max(due + every, time.perf_counter())

    def registers(one: Reporter, index: int) -> None:
        def call(client: httpx.Client, number: int) -> None:
            found = answered(client, one, OPERATIONS, one.registrations[number], "registration")
            if found is not None:
                one.answers[f"registration {found['state']}"] += 1

        paced(REGISTER_S, one, index, call)

    def reads(one: Reporter, index: int) -> None:
        def call(client: httpx.Client, _number: int) -> None:
            one.answers[f"state {client.get(STATE, auth=one.auth).status_code}"] += 1

        paced(STATE_S, one, index, call)

    def kept(work: Any, *args: Any) -> None:
        try:
            work(*args)
        except BaseException as error:  # raised below, in the main thread
            errors.append(error)

    threads = []
    for index, one in enumerate(reporters):
        threads.append(threading.Thread(target=kept, args=(pushes, one)))
        threads += [threading.Thread(target=kept, args=(work, one, index)) for work in (registers, reads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]


def percentile(values: list[float], share: float) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * share))]


def report(title: str, busy: int, found: Json, reporters: list[Reporter]) -> None:
    print(
        f"\n### {title}, {busy} computing threads: {found['seconds']:.0f} s, hub CPU"
        f" {100 * found['cpu_s'] / found['seconds']:.0f} % of a core, switch interval {found['switch_interval_ms']:g} ms"
    )
    calls: dict[str, list[float]] = defaultdict(list)
    for name, ms in found["requests"]:
        calls[name].append(ms)
    print(f"\n| Request | Number | Over {LIMIT_MS:g} ms | Median | p99 | Slowest |\n|---|---|---|---|---|---|")
    for name, values in sorted(calls.items()):
        over = sum(ms > LIMIT_MS for ms in values)
        figures = f"{percentile(values, 0.5):.0f} | {percentile(values, 0.99):.0f} | {max(values):.0f}"
        print(f"| `{name}` | {len(values)} | {over} | {figures} |")
    print(f"\n| Statements of | Number | Over {LIMIT_MS:g} ms | Slowest | Which |\n|---|---|---|---|---|")
    for name, (number, over, slowest, shape) in sorted(found["statements"].items(), key=lambda one: -one[1][2])[:25]:
        print(f"| `{name}` | {number} | {over} | {slowest:.0f} | `{shape}` |")
    print("\n| Held the audit lock | Times | Median | p99 | Longest | Together (s) |\n|---|---|---|---|---|---|")
    for name, values in sorted(found["holds"].items(), key=lambda one: -sum(one[1]))[:20]:
        figures = f"{percentile(values, 0.5):.0f} | {percentile(values, 0.99):.0f} | {max(values):.0f}"
        print(f"| `{name}` | {len(values)} | {figures} | {sum(values) / 1000:.1f} |")
    for name in (f"POST {OUTBOX}", f"POST {OPERATIONS}", f"POST {OPERATIONS} (late)"):
        if name not in found["holds"]:
            continue
        times = max(1, len(found["holds"].get(name, [])))
        print(f"\n| Under the lock of `{name}` | A hold | ms a hold |\n|---|---|---|")
        for shape, (number, ms) in sorted(found["under"].get(name, {}).items(), key=lambda one: -one[1][1])[:30]:
            print(f"| `{shape}` | {number / times:.1f} | {ms / times:.1f} |")
        if name in found["longest"]:
            held, modules, line = found["longest"][name]
            print(f"\nLongest hold of `{name}`: {held:.0f} ms, modules loaded meanwhile: {modules}; what took most of it:\n")
            ends = [0.0, *(end for end, _ms, _text in line)]
            waits = [(end - before, ms, text) for before, (end, ms, text) in zip(ends, line, strict=False)]
            for gap, ms, text in sorted(waits, key=lambda one: -one[0])[:6]:
                print(f"- {gap:.0f} ms to the end of a statement of {ms:.0f} ms: `{text}`")
    stops = sorted(found["stops"], key=lambda one: -one[0])
    print(f"\nWhat stopped the hub's own code, {len(stops)} times, the longest:\n")
    for ms, what in stops[:12]:
        print(f"- {ms:.0f} ms: {what}")
    print("\n| State reads, the slowest: from the first statement to the end | Of it statements | Number |\n|---|---|---|")
    for took, statements, number in sorted(found["reads"], reverse=True)[:8]:
        print(f"| {took:.0f} | {statements:.0f} | {number:.0f} |")
    answers: Counter[str] = Counter()
    for one in reporters:
        answers.update({name: count for name, count in one.answers.items() if "(s)" not in name})
    print(f"\nAnswers: {dict(sorted(answers.items()))}")
    print(f"Backlogs done after (s): {sorted(one.answers['backlog done (s)'] for one in reporters)}", flush=True)


def phase(title: str, busy: int, seconds: float, *, later: list[str]) -> Json:
    from tests.platform.hub.conftest import hub_environ

    with base.fresh_database() as database, tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        reporters = build(database, seconds)
        environ, log, result = folder / "environ.json", folder / "hub.log", folder / "figures.json"
        environ.write_text(json.dumps(hub_environ(database, AGENT_HUB_PORT=base.PORT)), encoding="utf-8")
        with log.open("wb") as sink:
            command = [sys.executable, __file__, "--serve", str(environ)]
            hub = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=sink, stderr=sink)
        assert hub.stdin is not None
        try:
            base.wait_for(base.healthy, hub, "the hub did not start", log)
            hub.stdin.write((json.dumps({"result": str(result), "busy": busy}) + "\n").encode())
            hub.stdin.flush()
            base.wait_for(result.with_suffix(".ready").exists, hub, "the hub began no phase", log)
            drive(reporters, seconds, later=later)
            hub.stdin.write(b"end\n")
            hub.stdin.flush()
            base.wait_for(result.exists, hub, "the hub wrote no figures", log)
            found: Json = json.loads(result.read_text(encoding="utf-8"))
            report(title, busy, found, reporters)
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            errors = [line for line in lines if "ERROR" in line or "Traceback" in line]
            print(f"Error lines of the hub: {len(errors)}", *errors[:5], sep="\n", flush=True)
            return found
        finally:
            hub.terminate()
            hub.wait(timeout=60)


def main() -> int:
    parser = argparse.ArgumentParser(description="the waits for the audit lock while devices work off a backlog")
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--title", default="hub")
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--phases", nargs="+", type=int, default=[0, 1, 2], help="the computing threads of each phase")
    parser.add_argument(
        "--later", nargs="*", default=[], choices=["push", "registration"], help="the calls answered later"
    )
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.serve is not None:
        return serve(json.loads(options.serve.read_text(encoding="utf-8")))
    figures = {busy: phase(options.title, busy, options.seconds, later=options.later) for busy in options.phases}
    if options.out is not None:
        options.out.write_text(json.dumps(figures), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
