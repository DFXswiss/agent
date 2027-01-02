#!/usr/bin/env python3
# agent-resources: cpus=8 memory=16GiB
"""What the hub's one process computes under the device requests of production.

On 2026-12-27 from 04:20:45 to 04:27:05 UTC production's hub got 25,649 device requests in 380 s and answered 46 % of
them in more than 100 ms, while its process used a whole core. This script sends a hub of its own the same requests per
minute (`RATES`, from `DEVICES` devices) and says where the process's time goes.

The gaps between two requests of one device to one endpoint are drawn at random around their mean, from a fixed seed, so
every phase and every checkout gets the same sequence; a request due while the one before it runs follows it at once.

It prints:

- every request in its parts, as `../device-lane/measure.py` splits it, per call as means and as the longest single
  wait for a worker thread, wait for a connection, time in statements and single statement;
- the processor time of the process per kind of thread (`/proc/self/task`): the event loop, the device lane, the jobs;
- in the phases that end in `-profile` who holds the interpreter lock, per function, sampled by `py-spy --gil`. Those
  phases are apart, so the sampling never disturbs the figures of the others.

A phase is `<factor>[+<percent>][@<ms>][-profile]`: the factor times the rates of production; a thread of the hub that
computes that share of a core, for the other work of production's process, which this scene does not have; a switch
interval of the interpreter other than the hub's own. `0` leaves the hub alone with its jobs. Endpoints that `RATES`
leaves out (operations, reports of pull requests, the mirror: a seventh of production's requests) are replaced by more
of the others in their proportion.

The phase `pulls` is another one: one client sends pulls, each after the answer before it and for the next device. Its
figures per request - processor time and waits of the process - compare two checkouts that the spread of the phases
above does not tell apart, because nothing queues.

Usage (in the root of a checkout, with `.[platform,platform-test]`, `py-spy`, `AGENT_HUB_TEST_POSTGRES` and the free
port 8788; an older checkout by the path of this file with its `src` first in `PYTHONPATH`):

    python docs/platform/measurements/device-load/measure.py --title develop --phases 0 1 1-profile 2

`--full-pieces` sends beside the load of every phase, from one more client and one each `FULL_S`, the upload and the
read of a checkpoint's largest piece (2 MiB and 28 bytes) and the read of a log's largest (256 KiB and 28, ADR-5846),
and prints what that client waited for the slowest of each; the hub's own figures of the two routes of a checkpoint
hold the smaller pieces of the load as well:

    python docs/platform/measurements/device-load/measure.py --title store --phases 0 1 2 --full-pieces

`--one-lane` serves the same hub without the worker lanes of the reports and of the work starts
(`agent_hub.http.timing.REPORT_ROUTE`, `START_ROUTE`): their work shares the device lane, for a comparison.
"""

# ruff: noqa: PLC0415
# (a measurement script, outside the linted paths of the Makefile; the hub's process imports no test module)

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "device-lane"))
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("device_lane", HERE.parent / "device-lane" / "measure.py")
assert _spec is not None
assert _spec.loader is not None
lane = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lane)
base = lane.base

Json = dict[str, Any]
DEVICES = 8
SECONDS = 60
PRODUCTION = 4050
"""Device requests per minute on production in those minutes."""
RATES = {
    "pull": 1308,
    "outbox": 1006,
    "github-events": 351,
    "chunks": 336,
    "work-start": 285,
    "github-budgets": 77,
    "core-pulls": 58,
    "pr-watch": 45,
    "state": 36,
}
"""Requests per minute by endpoint, from the counts of those 380 s."""
SCALE = PRODUCTION / sum(RATES.values())
CHUNK = 256 * 1024
CHUNKS = 8
FULL_S = 0.3
"""The time between two requests with a piece of the largest size (`--full-pieces`)."""
LOG_PIECE = "/v1/tasks/{task}/logs/{object}/chunks/{index}"
TICKET_POLLS = 6
STRETCH_S = 0.01
PULLS = "pulls"
KINDS = "prompt,settings.skills,settings.workgroup,task.agent_name,task.meta,whiteboard.entry"
FRAME = re.compile(r"^(?P<function>.+) \((?P<file>[^:()]+)(?::\d+)?\)$")


# --- the hub process ---


def threads() -> dict[str, float]:
    """The processor seconds of this process's threads by kind: a thread's name without its number."""
    names = {thread.native_id: thread.name for thread in threading.enumerate()}
    tick, found = os.sysconf("SC_CLK_TCK"), defaultdict(float)
    for entry in Path("/proc/self/task").iterdir():
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except OSError:  # it ended meanwhile
            continue
        name = re.sub(r"[-_]\d+(_\d+)?$", "", names.get(int(entry.name), "other"))
        found[name] += (int(fields[11]) + int(fields[12])) / tick
    return dict(found)


def compute(share: float, stop: threading.Event) -> None:
    """Computes `share` of a core in Python: stretches of `STRETCH_S` of its own processor time and the pause to it."""
    while share and not stop.is_set():
        begun, value = time.thread_time(), 0
        while time.thread_time() - begun < STRETCH_S:
            value = (value * 31 + 7) % 1_000_003
        stop.wait(STRETCH_S * (1 / share - 1))


LONGEST, LONGEST_WAIT = "longest_statement", "longest_pipeline_wait_seconds"
"""Where `longest_statements` keeps, beside the hub's own sum, the longest single statement of an owner with its shape
and its longest wait of a pipeline."""
SHAPE_CHARS = 80
"""As many characters of a statement's shape go into the figures of a request."""


def longest_statements(timing: Any) -> None:
    """From now on every owner of statements (`timing.Owner`) also keeps its longest single one, with its shape. The hub
    itself keeps only their number and their sum per request; the measurement needs the single maximum.

    What the hub counts as one statement is not always one: every wait of a connection while a pipeline is on counts
    under the fixed shape `timing.PIPELINE_SHAPE` and may cover several statements (a report runs its statements in
    pipelines). So the longest such wait is kept apart and never named a statement. A statement sent in a pipeline
    counts only its send under its own shape; the server's time of it is in that wait. The longest single statement
    is therefore the longest among those timed singly."""
    record = timing.TIMINGS.statement

    def recorded(name: str, shape: Any, seconds: float, *limit: float) -> None:
        record(name, shape, seconds, *limit)  # the hub names the maximum of the owner's route; it is handed on as it is
        owner = timing.CURRENT.get()
        if owner is None:
            return
        with owner._lock:  # several worker threads of one request may run statements
            if shape == timing.PIPELINE_SHAPE:
                owner.__dict__[LONGEST_WAIT] = max(seconds, owner.__dict__.get(LONGEST_WAIT, 0.0))
            elif seconds > owner.__dict__.get(LONGEST, (0.0, ""))[0]:
                owner.__dict__[LONGEST] = (seconds, shape.text[:SHAPE_CHARS])

    timing.TIMINGS.statement = recorded


class Control(lane.Control):  # type: ignore[misc, name-defined]
    """Notes the device requests and the processor time of a phase."""

    def attach(self, _server: Any) -> None:
        """As `lane.Control.attach`, and each request with three more values: its longest single statement in ms, the
        shape of that statement and its longest wait of a pipeline in ms."""
        from agent_hub.http import timing

        longest_statements(timing)
        record = timing.TIMINGS.request

        def recorded(method: str, route: str, kind: str, seconds: float) -> None:
            record(method, route, kind, seconds)
            owner = timing.CURRENT.get()
            if owner is not None and (route.startswith("/v1/device/") or route == LOG_PIECE):
                longest, shape = owner.__dict__.get(LONGEST, (0.0, ""))
                self.requests.append(
                    [
                        f"{method} {route}",
                        seconds * 1000,
                        owner.thread_wait_seconds * 1000,
                        owner.pool_wait_seconds * 1000,
                        owner.statement_seconds * 1000,
                        owner.statements,
                        longest * 1000,
                        shape,
                        owner.__dict__.get(LONGEST_WAIT, 0.0) * 1000,
                    ]
                )

        timing.TIMINGS.request = recorded
        threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        for line in sys.stdin:
            order = json.loads(line)
            result, own = Path(order["result"]), sys.getswitchinterval()
            sys.setswitchinterval(order["switch_ms"] / 1000 if order["switch_ms"] else own)
            stop = threading.Event()
            other = threading.Thread(target=compute, args=(order["other"], stop), name="other-work", daemon=True)
            other.start()
            self.requests.clear()
            before, kinds, started = base.usage(), threads(), time.perf_counter()
            result.with_suffix(".ready").touch()
            sys.stdin.readline()
            after, ended, seconds = base.usage(), threads(), time.perf_counter() - started
            sys.setswitchinterval(own)
            stop.set()
            other.join()
            found = {
                "seconds": seconds,
                "cpu_s": after["cpu_s"] - before["cpu_s"],
                "switches": after["voluntary_switches"] - before["voluntary_switches"],
                "threads": {name: value - kinds.get(name, 0.0) for name, value in ended.items()},
                "requests": list(self.requests),
            }
            part = result.with_suffix(".part")
            part.write_text(json.dumps(found), encoding="utf-8")
            part.rename(result)


def serve(environ: Json, one_lane: bool = False) -> int:
    from agent_hub import cli
    from agent_hub.config import load_config
    from agent_hub.http import timing

    if one_lane:
        # no route is the reports' or the work starts' own: their work shares the device lane, as before those lanes
        timing.REPORT_ROUTE = timing.START_ROUTE = ""
    cli.SERVER_OBSERVERS.append(Control().attach)
    return cli.serve(load_config(environ))


# --- the requests ---


class Mix:
    """The requests of one device by endpoint; those of one endpoint follow each other, as a runner sends them."""

    def __init__(self, scene: Any, index: int) -> None:
        self.auth, self.cursors, self.bodies = scene.devices[index]
        self.session = next(i for i in self.bodies[0]["items"] if i["item_kind"] == "runtime")["body"]["session_id"]
        self.scene, self.uploads, self.polls = scene, 0, 0
        self.object = ""
        # one content of its own per device; base64url without padding, as the hub takes it
        self.piece = base64.urlsafe_b64encode(secrets.token_bytes(CHUNK)).decode().rstrip("=")

    def request(self, endpoint: str) -> tuple[Any, Json] | None:
        found: tuple[Any, Json] | None = getattr(self, endpoint.replace("-", "_"))()
        return found

    def pull(self) -> tuple[Any, Json]:
        """As the runner's inbox pulls (`agent_runner.inbox.pull`): the kinds it has a consumer for, and the heads."""
        params = {"cursor": self.cursors, "kinds": KINDS, "limit": "200", "heads": "true"}
        return self.auth, {"method": "GET", "url": "/v1/device/pull", "params": params}

    def outbox(self) -> tuple[Any, Json] | None:
        if not self.bodies:
            return None
        return self.auth, {"method": "POST", "url": "/v1/device/outbox", "json": self.bodies.pop(0)}

    def github_events(self) -> tuple[Any, Json]:
        found: tuple[Any, Json] = self.scene.calls[7]
        return found

    def chunks(self) -> tuple[Any, Json]:
        from agent_hub.crypto.ids import uuid7

        index = self.uploads % CHUNKS
        if index == 0:
            self.object = uuid7()
        self.uploads += 1
        url = f"/v1/device/contexts/{self.object}/chunks/{index}"
        return self.auth, {"method": "PUT", "url": url, "json": {"session_id": self.session, "ct": self.piece}}

    def work_start(self) -> tuple[Any, Json]:
        """A ticket polled `TICKET_POLLS` times and closed, then the next one."""
        ticket, step = divmod(self.polls, TICKET_POLLS + 1)
        self.polls += 1
        action = "close" if step == TICKET_POLLS else "poll"
        size = {"cpus": 1, "kind": "work"}  # a work VM has one core
        body = {"session_id": self.session, "ticket": f"{ticket + 1:016x}", **size, "action": action}
        return self.auth, {"method": "POST", "url": "/v1/device/work-start", "json": body}

    def github_budgets(self) -> tuple[Any, Json]:
        """A dozen budgets with a few dozen labels each (`agent_hub.github_budgets.routes`, `MAX_CALLS`)."""
        now, lanes = int(time.time()), {"write": 1, "read": 5, "background": 2}
        calls = [
            {"kind": f"work.{n}", "endpoint": f"GET /repos/{{owner}}/x{n}", "outcome": "counted", "count": 1}
            for n in range(24)
        ]
        budgets = [
            {
                "identity": f"installation:{number}",
                "resource": "core",
                "limit": 6750,
                "remaining": 6000,
                "reset": now + 1800,
                "seen": now,
                "counted": lanes,
                "held": lanes,
                "longest": lanes,
                "sessions": [],
                "calls": calls,
            }
            for number in range(12)
        ]
        auth = self.scene.calls[8][0]
        return auth, {"method": "POST", "url": "/v1/device/github-budgets", "json": {"budgets": budgets}}

    def core_pulls(self) -> tuple[Any, Json]:
        found: tuple[Any, Json] = self.scene.calls[6]
        return found

    def pr_watch(self) -> tuple[Any, Json]:
        return self.auth, {"method": "GET", "url": "/v1/device/pr-watch"}

    def state(self) -> tuple[Any, Json]:
        return self.auth, {"method": "GET", "url": "/v1/device/state"}


def drive(mixes: list[Mix], factor: float, seconds: float) -> Counter[str]:
    """The requests of all devices for `seconds`; the statuses of the answers and the requests sent late."""
    import httpx

    answers: Counter[str] = Counter()
    errors: list[BaseException] = []
    started = 0.0
    ready = threading.Barrier(len(mixes) * len(RATES) + 1)

    def endless(mix: Mix, endpoint: str, index: int) -> None:
        every = 60 * len(mixes) / (RATES[endpoint] * SCALE * factor)
        gaps = random.Random(f"{endpoint} {index}")
        # the start of many clients takes seconds: the clock of the phase starts after it, or they send a burst first
        with httpx.Client(base_url=base.BASE, timeout=60, verify=False) as client:
            ready.wait(120)
            ready.wait(120)
            due = started + gaps.expovariate(1 / every)
            while due < started + seconds:
                time.sleep(max(0.0, due - time.perf_counter()))
                asked = mix.request(endpoint)
                if asked is None:
                    answers["pushes ran out"] += 1
                    return
                auth, request = asked
                found = client.request(auth=auth, **request)
                answers[f"{endpoint} {found.status_code}"] += 1
                if found.status_code != 200 and answers[f"{endpoint} {found.status_code}"] == 1:
                    print(f"{endpoint}: {found.status_code} {found.text[:300]}", flush=True)
                if endpoint == "pull" and found.status_code == 200:  # past the events nobody asked for, as the inbox
                    mix.cursors[:] = [f"{scope}:{seq}" for scope, seq in found.json()["heads"].items()]
                if endpoint == "work-start":
                    answers[f"work-start {found.json().get('state')}"] += 1
                due += gaps.expovariate(1 / every)
                if time.perf_counter() > due:  # the hub answered after the next one was due: sent at once, counted
                    answers["sent late"] += 1

    def kept(work: Callable[..., None], *args: Any) -> None:
        try:
            work(*args)
        except BaseException as error:  # raised below, in the main thread
            errors.append(error)

    if factor == 0:
        time.sleep(seconds)
        return answers
    running = [
        threading.Thread(target=kept, args=(endless, mix, endpoint, index))
        for index, mix in enumerate(mixes)
        for endpoint in RATES
    ]
    for thread in running:
        thread.start()
    ready.wait(120)
    started = time.perf_counter() + 1
    ready.wait(120)
    for thread in running:
        thread.join()
    if errors:
        raise errors[0]
    return answers


def full_pieces(calls: list[tuple[Any, Json]], seconds: float, waited: dict[str, list[float]]) -> None:
    """The requests of `lane.Scene.full` in turn for `seconds`, one each `FULL_S`; the ms its client waited by call."""
    import httpx

    from agent_hub.crypto.ids import uuid7

    with httpx.Client(base_url=base.BASE, timeout=60) as client:
        due = time.perf_counter()
        ends, number = due + seconds, 0
        while due < ends:
            time.sleep(max(0.0, due - time.perf_counter()))
            auth, request = calls[number % len(calls)]
            sent = {**request, "url": request["url"].replace("{object}", uuid7())}
            begun = time.perf_counter()
            found = client.request(auth=auth, **sent)
            spent = (time.perf_counter() - begun) * 1000
            kind = "log" if "/logs/" in sent["url"] else "checkpoint"
            waited[f"{sent['method']} {kind} {found.status_code}"].append(spent)
            number, due = number + 1, due + FULL_S


def pulls(mixes: list[Mix], seconds: float) -> Counter[str]:
    """One pull after the other for `seconds`: the phase `pulls`. The devices take turns, or the rate limit of one
    device refuses a part of them and the figures count refusals."""
    import httpx

    answers: Counter[str] = Counter()
    with httpx.Client(base_url=base.BASE, timeout=60, verify=False) as client:
        ends = time.perf_counter() + seconds
        while time.perf_counter() < ends:
            mix = mixes[answers["pull 200"] % len(mixes)]
            auth, request = mix.pull()
            found = client.request(auth=auth, **request)
            found.raise_for_status()
            answers["pull 200"] += 1
            mix.cursors[:] = [f"{scope}:{seq}" for scope, seq in found.json()["heads"].items()]
    return answers


# --- the figures ---


def percentile(values: list[float], share: float) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * share))]


def report(title: str, phase: str, found: Json) -> None:
    seconds, requests = found["seconds"], found["requests"]
    print(
        f"\n### {title}, {phase}: {len(requests) / seconds * 60:.0f} requests a minute,"
        f" hub CPU {100 * found['cpu_s'] / seconds:.0f} % of a core, {found['switches'] / seconds:.0f} waits/s\n"
    )
    kinds = sorted(found["threads"].items(), key=lambda item: -item[1])
    print("CPU by thread: " + ", ".join(f"{name} {100 * cpu / seconds:.1f} %" for name, cpu in kinds if cpu > 0.05))
    if not requests:
        return
    if phase == PULLS:
        count = len(requests)
        print(f"Per request: {1000 * found['cpu_s'] / count:.3f} ms CPU, {found['switches'] / count:.2f} waits")
    calls: dict[str, list[list[Any]]] = defaultdict(list)
    for request in requests:
        calls[request[0]].append(request)
    calls = {"all": requests, **dict(sorted(calls.items(), key=lambda item: -len(item[1])))}
    print(
        "\n| Call | Requests | Over 100 ms | Median | p99 | Slowest | thread | connection | db | rest | Statements"
        " | Longest thread | Longest connection | Longest db | Most statements | Longest statement"
        " | Longest pipeline wait |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    shapes: dict[str, tuple[float, str]] = {}
    for name, those in calls.items():
        ms = [request[1] for request in those]
        parts = [lane.split(request[:6]) for request in those]
        means = " | ".join(f"{sum(p[key] for p in parts) / len(parts):.1f}" for key in lane.PARTS[1:])
        longest = " | ".join(f"{max(p[key] for p in parts):.1f}" for key in lane.PARTS[1:4])
        single = [(request[6], request[7]) for request in those if len(request) > 8]  # older figures have none
        waits = [request[8] for request in those if len(request) > 8]
        if single:
            shapes[name] = max(single)
        print(
            f"| `{name}` | {len(those)} | {sum(value > lane.BUDGET_MS for value in ms)} | {percentile(ms, 0.5):.1f}"
            f" | {percentile(ms, 0.99):.1f} | {max(ms):.1f} | {means} | {sum(r[5] for r in those) / len(those):.1f}"
            f" | {longest} | {max(r[5] for r in those)} | {f'{shapes[name][0]:.1f}' if single else '-'}"
            f" | {f'{max(waits):.1f}' if waits else '-'} |"
        )
    print("\n(thread, connection, db and rest: the mean in ms. Longest thread and connection: the longest wait of one")
    print("request for a worker thread and for a connection. Longest db: the largest sum of the statements of one")
    print("request, no wait and not one statement. Longest statement: the longest single statement or transaction")
    print("command among those timed singly; of a statement sent in a pipeline only its send is timed under its own")
    print("shape. Longest pipeline wait: the longest wait of a connection while a pipeline was on, which holds the")
    print("server's time of the statements sent in it and may cover several. Each maximum is of whichever request")
    print("had it.)")
    if shapes:
        print("\nThe longest single statement of each call:\n")
        for name, (longest_ms, shape) in shapes.items():
            print(f"- `{name}`: {longest_ms:.1f} ms, `{shape}`")
    tenths = [0] * 10
    for number, request in enumerate(requests):  # in the order of their ends
        tenths[number * 10 // len(requests)] += request[1] > lane.BUDGET_MS
    print(f"\nOver 100 ms by tenth of the phase: {tenths}")


def profile(folded: Path, top: int = 45) -> None:
    """The samples of the interpreter lock's holder: per kind of thread, per function and per part of the hub."""
    kinds: Counter[str] = Counter()
    own: Counter[str] = Counter()
    under: Counter[str] = Counter()
    for line in folded.read_text(encoding="utf-8").splitlines():
        stack, _, number = line.rpartition(" ")
        count, frames = int(number), stack.split(";")
        kind = "event loop"
        if frames[0].startswith("thread"):
            kind = re.sub(r'^thread \([^)]*\):? ?"?|"?$', "", frames[0])
            kind = re.sub(r"[-_]\d+(_\d+)?$", "", kind) or "?"
            frames = frames[1:]
        kinds[kind] += count
        named = []
        for frame in frames:
            match = FRAME.match(frame)
            named.append(f"{match['function']} ({match['file'].rsplit('site-packages/', 1)[-1]})" if match else frame)
        if named:
            own[named[-1]] += count
        for name in set(named):
            under[name] += count
    total = sum(kinds.values()) or 1
    print(f"\nHolders of the interpreter lock, {total} samples")
    print("\nBy thread: " + ", ".join(f"{name} {count / total:.1%}" for name, count in kinds.most_common(15)))
    for title, counted, limit in (("Itself", own, top), ("With what it calls", under, 3 * top)):
        print(f"\n{title}:\n")
        for name, count in counted.most_common(limit):
            print(f"- {count / total:6.1%} {name}")


def main() -> int:
    parser = argparse.ArgumentParser(description="the hub's processor time under production's device requests")
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--title", default="hub")
    parser.add_argument("--seconds", type=float, default=SECONDS)
    parser.add_argument("--phases", nargs="+", default=["0", "1", "1-profile", "2"])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--one-lane", action="store_true", help="reports and work starts share the device lane")
    parser.add_argument("--full-pieces", action="store_true", help="pieces of the largest size beside every phase")
    options = parser.parse_args()
    if options.serve is not None:
        return serve(json.loads(options.serve.read_text(encoding="utf-8")), options.one_lane)
    from tests.platform.hub.conftest import hub_environ

    lane.DEVICES = DEVICES
    form = re.compile(r"([\d.]+)(?:\+(\d+))?(?:@([\d.]+))?")
    phases = [(phase, *form.match("0" if phase == PULLS else phase).groups()) for phase in options.phases]
    pushes = sum(float(phase[1]) for phase in phases) * 1.2 * RATES["outbox"] * SCALE / 60 * options.seconds / DEVICES
    figures: Json = {}
    with base.fresh_database() as database, tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        scene = lane.build(database, int(pushes) + 2 * len(phases) + 5, full=options.full_pieces)
        present(database)
        mixes = [Mix(scene, index) for index in range(DEVICES)]
        environ, log = folder / "environ.json", folder / "hub.log"
        named = {"AGENT_HUB_PORT": base.PORT, "AGENT_HUB_CORE_REPOS_ORG": scene.org}
        environ.write_text(json.dumps(hub_environ(database, **named)), encoding="utf-8")
        with log.open("wb") as sink:
            command = [sys.executable, __file__, "--serve", str(environ), *(["--one-lane"] * options.one_lane)]
            hub = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=sink, stderr=sink)
        assert hub.stdin is not None
        try:
            base.wait_for(base.healthy, hub, "the hub did not start", log)
            for number, (phase, factor, other, switch) in enumerate(phases, 1):
                result, folded = folder / f"{number}.json", folder / f"{number}.folded"
                order = {"result": str(result), "switch_ms": float(switch or 0), "other": int(other or 0) / 100}
                hub.stdin.write((json.dumps(order) + "\n").encode())
                hub.stdin.flush()
                base.wait_for(result.with_suffix(".ready").exists, hub, "the hub began no phase", log)
                spy = None
                if phase.endswith("-profile"):
                    asked = ["record", "--pid", str(hub.pid), "--gil", "--threads", "--nolineno", "--format", "raw"]
                    asked += ["--rate", "200", "--duration", str(int(options.seconds)), "--output", str(folded)]
                    spy = subprocess.Popen([shutil.which("py-spy") or "py-spy", *asked], stdout=subprocess.DEVNULL)
                waited: dict[str, list[float]] = defaultdict(list)
                full = None
                if options.full_pieces:
                    full = threading.Thread(target=full_pieces, args=(scene.full, options.seconds, waited))
                    full.start()
                if phase == PULLS:
                    answers = pulls(mixes, options.seconds)
                else:
                    answers = drive(mixes, float(factor), options.seconds)
                if full is not None:
                    full.join()
                hub.stdin.write(b"end\n")
                hub.stdin.flush()
                base.wait_for(result.exists, hub, "the hub wrote no figures", log)
                figures[f"{number}. {phase}"] = json.loads(result.read_text(encoding="utf-8"))
                report(options.title, phase, figures[f"{number}. {phase}"])
                print(f"\nAnswers: {dict(sorted(answers.items()))}", flush=True)
                for name, ms in sorted(waited.items()):
                    print(f"Largest piece, {name}: {len(ms)} requests, the client waited at most {max(ms):.1f} ms")
                if spy is not None and spy.wait(timeout=120) == 0:
                    profile(folded)
            lines = log.read_text(encoding="utf-8").splitlines()
            print("\n" + "\n".join([line for line in lines if "hub.load" in line][-3:]))
            errors = [line for line in lines if "ERROR" in line or "Traceback" in line]
            print(f"\nError lines of the hub: {len(errors)}", *errors[:5], sep="\n")
        finally:
            hub.terminate()
            hub.wait(timeout=60)
    if options.out is not None:
        options.out.write_text(json.dumps(figures), encoding="utf-8")
    return 0


def present(database: Any) -> None:
    """Every device stays connected for the whole run: no live channel is open here that would report it."""
    import psycopg

    with psycopg.connect(**{**database.admin_params, "dbname": database.name}, autocommit=True) as admin:
        admin.execute("UPDATE hub.device_presence SET last_heartbeat_at = now() + interval '1 day'")


if __name__ == "__main__":
    raise SystemExit(main())
