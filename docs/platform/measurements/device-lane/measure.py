#!/usr/bin/env python3
# agent-resources: cpus=4 memory=8GiB
"""What the small device calls wait for in front of and around their handlers, on the hub as it serves (V-PR3023).

A hub process of its own (`agent_hub.cli.serve`) on `CORES` cores and a database of its own gets the requests of
`Scene.calls`, one after the other from one client, in four phases on the same hub:

- `quiet`: nothing else runs;
- `load`: `DEVICES` devices pull at the pace of production on 2026-12-24 from 08:52 to 08:58 UTC (8,736 pulls in six
  minutes, each over about 20 scopes and with nothing new) and each pushes eight items about once a second;
- `bursts`: `load`, and the bursts of computing of `../outbox-push/outbox_push_bursts.py`, built after what production's
  process showed at night. There they stand for all of its work, here they come on top of the load, so this is harder;
- `busy`: `load`, and `BUSY` threads of the hub's process compute in Python all the time. In those minutes production's
  process used 131 % of its two cores (#2497), far more than the devices' requests alone need here; what else ran in it
  is not recorded, so the threads stand in for it.

For every request the hub process keeps its own figures (`agent_hub.http.timing.Owner`): the whole time, the wait for a
worker thread, the wait for a connection, the time and the number of its statements. `rest` is what is left: the work of
the process outside of statements and the waits for the interpreter there.

The same script measures an older checkout: run it in the root of that checkout, with its `src` first in `PYTHONPATH`,
by the path of this file. It needs `.[platform,platform-test]`, `AGENT_HUB_TEST_POSTGRES` and the free port 8788:

    python docs/platform/measurements/device-lane/measure.py --title develop --out /tmp/develop.json
"""

# ruff: noqa: PLC0415, PLR0915
# (a measurement script, outside the linted paths of the Makefile; the hub's process imports no test module)

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "hub-switch-interval"), str(HERE.parent / "outbox-push")]

import measure as base  # noqa: E402
import outbox_push_bursts as bursts  # noqa: E402

Json = dict[str, Any]
DEVICES = 13
SCOPES = 20
PULL_S = DEVICES * 360 / 8736
"""The time between two pulls of one device: 8,736 pulls in 360 s from 13 devices."""
PUSH_S = 1.0
CALL_S = 0.1
"""The time between two of the measured requests."""
PIECE = 256 * 1024
BUDGET_MS = 100.0
CORES = 2
"""The cores of the hub's process, as in production (#2497)."""
BUSY = 2
"""The computing threads of the phase `busy`, as in `tests/platform/hub/contexts/test_device_record_reads_load.py`."""
PHASES = {
    "quiet": (False, 0, False),
    "load": (True, 0, False),
    "bursts": (True, 0, True),
    "busy": (True, BUSY, False),
}
"""Per phase: whether the devices pull and push, the threads that compute all the time, and whether the bursts run."""
PARTS = ("ms", "thread", "pool", "db", "rest")
SHORT = "devices without a push left"
"""Counts in the answers of a phase the devices that had no push left when one was due."""


# --- the hub process ---


class Control:
    """Notes every device request while a phase runs; a phase is one line of its input, the file for its figures."""

    def __init__(self) -> None:
        self.requests: list[list[Any]] = []

    def attach(self, _server: Any) -> None:
        from agent_hub.http import timing

        record = timing.TIMINGS.request

        def recorded(method: str, route: str, kind: str, seconds: float) -> None:
            record(method, route, kind, seconds)
            owner = timing.CURRENT.get()
            if owner is not None and route.startswith("/v1/device/"):
                self.requests.append(
                    [
                        f"{method} {route}",
                        seconds * 1000,
                        owner.thread_wait_seconds * 1000,
                        owner.pool_wait_seconds * 1000,
                        owner.statement_seconds * 1000,
                        owner.statements,
                    ]
                )

        timing.TIMINGS.request = recorded  # type: ignore[method-assign]
        threading.Thread(target=self.run, daemon=True).start()

    @staticmethod
    def spin(stop: threading.Event) -> None:
        """Computes in Python until the phase ends, as the hub's other work holds the interpreter."""
        value = 0
        while not stop.is_set():
            value = (value * 31 + 7) % 1_000_003

    def run(self) -> None:
        for line in sys.stdin:
            order = json.loads(line)
            result, stop = Path(order["result"]), threading.Event()
            self.requests.clear()
            before, started = base.usage(), time.perf_counter()
            spinning = [threading.Thread(target=self.spin, args=(stop,), daemon=True) for _ in range(order["busy"])]
            for thread in spinning:
                thread.start()
            with bursts.Bursts() if order["bursts"] else contextlib.nullcontext():
                result.with_suffix(".ready").touch()
                sys.stdin.readline()
            after, seconds = base.usage(), time.perf_counter() - started
            stop.set()
            found = {
                "seconds": seconds,
                "cpu_s": after["cpu_s"] - before["cpu_s"],
                "switch_interval_ms": sys.getswitchinterval() * 1000,
                "requests": list(self.requests),
            }
            part = result.with_suffix(".part")
            part.write_text(json.dumps(found), encoding="utf-8")
            part.rename(result)


def serve(environ: Json) -> int:
    from agent_hub import cli
    from agent_hub.config import load_config

    if hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, set(sorted(os.sched_getaffinity(0))[:CORES]))
    cli.SERVER_OBSERVERS.append(Control().attach)
    return cli.serve(load_config(environ))


# --- the scene ---


class Scene:
    """The devices with their cursors and pushes, the measured requests, and the settings of the hub."""

    def __init__(self) -> None:
        self.devices: list[tuple[Any, list[str], list[Json]]] = []
        self.calls: list[tuple[Any, Json]] = []
        self.org = ""
        self.full: list[tuple[Any, Json]] = []
        """With `build(…, full=True)`: the reads of a checkpoint's and of a log's piece of the largest size, and the
        body of an upload of one, whose object ID the sender fills in (`{object}`)."""


class Pusher:
    """One pushing device with its session: the pushes of `tests/platform/hub/outbox/test_early_items.py` (two session
    events, four `runtime` items, one `metrics` and one `usage`), written here because an older checkout has no such
    module and both are to get the same."""

    def __init__(self, outbox: Any, actor: Any, vm: str) -> None:
        self.outbox, self.actor, self.vm = outbox, actor, vm
        self.session = outbox.session(actor)[1]
        self.seq = 0

    def mix(self) -> list[Json]:
        from agent_hub.crypto.encoding import format_time
        from tests.platform.hub.outbox.support import item, sample, usage_body

        outbox, session, base_seq = self.outbox, self.session, self.seq
        self.seq += 8
        end = outbox.hub.clock()
        ran = {
            "session_id": session,
            "vm_id": self.vm,
            "vm_kind": "session",
            "size": "session",
            "from": format_time(end - timedelta(seconds=5)),
            "to": format_time(end),
            "runtime_ms": 5000,
        }
        found = [item(base_seq + number, "runtime", dict(ran)) for number in (1, 3, 5, 7)]
        for number in (2, 6):
            found.append(outbox.event(base_seq + number, outbox.scene.session_event(self.actor, session)))
        found.append(item(base_seq + 4, "metrics", {"samples": [sample("session", session, outbox.now())]}))
        found.append(item(base_seq + 8, "usage", usage_body(session)))
        return sorted(found, key=lambda one: int(one["origin_seq"]))


def build(database: Any, pushes: int, *, full: bool = False) -> Scene:
    """An organization with `SCOPES - 1` workgroups that every device reads, stored through the hub's own routes; with
    `full` the pieces of `Scene.full` too, which a checkout from before ADR-5846 cannot store."""
    from agent_core.record.connection import parse_connection_string
    from agent_hub.config import load_config
    from agent_hub.crypto.encoding import format_time
    from agent_hub.crypto.ids import uuid7
    from agent_hub.db.pool import open_pool
    from tests.platform.hub import conftest
    from tests.platform.hub.contexts import test_core_pull_read as pull_read
    from tests.platform.hub.contexts import test_core_pull_task as pull_task
    from tests.platform.hub.contexts import test_pr_links as pr_links
    from tests.platform.hub.contexts.support import Checkpoints
    from tests.platform.hub.device.support import Fleet
    from tests.platform.hub.orgs import support as orgs
    from tests.platform.hub.outbox.support import Outbox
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
    made = Scene()
    try:
        config = load_config(conftest.hub_environ(database))
        with contextlib.contextmanager(conftest.start_hub)(config, pool, clock) as hub:
            world = orgs.World(hub)
            desk = Desk.build(world)
            scene, fleet = desk.scene, Fleet(world)
            outbox = Outbox(desk, fleet)
            actors = [scene.device, scene.other_device]
            for _ in range(DEVICES - 2):
                actor = world.device()
                world.join(scene.draft, actor, wgs={scene.wg: "device"})
                actors.append(actor)
            desk.execute(
                "UPDATE hub.device SET owner_org = %s WHERE id = ANY(%s::uuid[])", desk.org, [a.id for a in actors]
            )
            wgs = [scene.wg]
            for _ in range(SCOPES - 2):
                wg = uuid7()
                scene.draft.add("wg_create", scene.admin, wg=wg, epoch=1)
                for actor in actors:
                    scene.draft.add("device_assign", scene.admin, device=actor.id, wg=wg)
                wraps = scene.draft.wraps(scene.admin, "wg", wg, 1, [scene.admin, *actors])
                answer = scene.draft.post(scene.admin, wraps)
                assert answer.status_code == 200, answer.text
                wgs.append(wg)
            for actor in actors:
                desk.online(actor)
            pushers = [Pusher(outbox, actor, f"vm-{index:08x}") for index, actor in enumerate(actors)]
            bodies: list[list[Json]] = [[] for _ in pushers]
            for _ in range(pushes):
                for found, pusher in zip(bodies, pushers, strict=True):
                    found.append({"items": pusher.mix()})
                clock.advance(0.25)
            checkpoints = Checkpoints(outbox)
            task, session = outbox.session()
            piece = checkpoints.saved(task, session, [b"x" * PIECE])
            assert pr_links.post(checkpoints, session)[0] == 200
            platform = fleet.platform_device()[0]
            known = SimpleNamespace(desk=desk, hub=hub, scene=scene)
            # a repository of `core_repos.json`: the hub unlists every other one at its start
            repo_id = pull_task.repo(known, "dfxswiss/agent")
            pull_read.kept(known, repo_id)
            # younger than any phase takes: the hub answers a state older than 120 s with `kept` false
            fresh = started + timedelta(days=1)
            desk.execute("UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s", fresh, repo_id)

            def signer(actor: Any) -> Any:
                found = fleet.client(actor).auth
                found.clock = lambda: datetime.now(UTC)
                return found

            rows = desk.rows("SELECT scope_id, seq FROM hub.scope_head")
            heads = {str(row[0]): int(row[1]) for row in rows}
            cursors = [f"{scope}:{heads.get(scope, 0)}" for scope in sorted([scene.org, *wgs])]
            made.org = scene.org
            made.devices = [(signer(a), list(cursors), found) for a, found in zip(actors, bodies, strict=True)]
            device, link = signer(outbox.device), {"session_id": session, "epoch": 1, "tag": pr_links.TAG}

            def get(path: str, auth: Any = device) -> tuple[Any, Json]:
                return auth, {"method": "GET", "url": path}

            made.calls = [
                get(f"/v1/device/contexts/{piece.object_id}"),
                get(f"/v1/device/contexts/{piece.object_id}/chunks/0"),
                get(f"/v1/device/pr-links/{scene.wg}/1/{pr_links.TAG}"),
                (device, {"method": "POST", "url": "/v1/device/pr-links", "json": link}),
                get("/v1/device/fix-orders"),
                get("/v1/device/core-repos"),
                get(pull_read.path(session, repo_name="dfxswiss/agent")),
                get("/v1/device/github-events?after=0", signer(platform)),
                (signer(platform), {"method": "POST", "url": "/v1/device/github-budgets", "json": {"budgets": []}}),
            ]
            if full:
                from agent_hub.crypto import context
                from agent_hub.crypto.encoding import b64u_encode

                largest = os.urandom(context.CHUNK_BYTES)
                task, session = outbox.session()
                saved = checkpoints.saved(task, session, [largest])
                log = checkpoints.outside(checkpoints.logged(task, session, largest))
                reader = scene.reader.browser.auth
                reader.clock = lambda: datetime.now(UTC)
                sent = {"session_id": session, "ct": b64u_encode(os.urandom(context.CHUNK_CT_BYTES))}
                made.full = [
                    get(f"/v1/device/contexts/{saved.object_id}/chunks/0"),
                    get(f"/v1/tasks/{task}/logs/{log.object_id}/chunks/0", reader),
                    (device, {"method": "PUT", "url": "/v1/device/contexts/{object}/chunks/0", "json": sent}),
                ]
            return made
    finally:
        orgs.OrgDraft.invite = invite
        pool.close()


# --- the driving process ---


def paced(
    bodies: list[Json], send: Callable[[Json], None], done: threading.Event, due: float, every: float = PUSH_S
) -> bool:
    """Sends the first of `bodies` at `due` and one more each `every` seconds until `done` is set, each once: the next
    phase goes on with the rest. False when a push was due and none was left, so the phase had less load from there."""
    while not done.wait(max(0.0, due - time.perf_counter())):
        if not bodies:
            return False
        send(bodies.pop(0))
        due += every
    return True


def drive(scene: Scene, rounds: int, *, load: bool) -> Counter[str]:
    """`rounds` times every measured request, one each `CALL_S`; with `load` beside the pulls and pushes of all
    devices. The statuses of the answers."""
    import httpx

    answers: Counter[str] = Counter()
    errors: list[BaseException] = []
    done = threading.Event()

    def pulls(index: int, auth: Any, cursors: list[str]) -> None:
        with httpx.Client(base_url=base.BASE, timeout=60) as client:
            due = time.perf_counter() + PULL_S * index / DEVICES
            while not done.wait(max(0.0, due - time.perf_counter())):
                found = client.get("/v1/device/pull", params={"cursor": cursors}, auth=auth)
                answers[f"pull {found.status_code}"] += 1
                for event in found.json()["events"]:
                    at = next(n for n, item in enumerate(cursors) if item.startswith(event["scope_id"]))
                    cursors[at] = f"{event['scope_id']}:{event['scope_seq']}"
                due = max(due + PULL_S, time.perf_counter())

    def pushes(index: int, auth: Any, bodies: list[Json]) -> None:
        with httpx.Client(base_url=base.BASE, timeout=60) as client:

            def push(body: Json) -> None:
                found = client.post("/v1/device/outbox", json=body, auth=auth)
                answers[f"push {found.status_code}"] += 1
                for result in found.json().get("results", []):
                    if result["status"] != "ok":
                        answers[f"item {result['status']}"] += 1

            if not paced(bodies, push, done, time.perf_counter() + PUSH_S * index / DEVICES):
                answers[SHORT] += 1

    def kept(work: Any, *args: Any) -> None:
        try:
            work(*args)
        except BaseException as error:  # raised below, in the main thread
            errors.append(error)

    threads = []
    if load:
        for index, (auth, cursors, bodies) in enumerate(scene.devices):
            threads.append(threading.Thread(target=kept, args=(pulls, index, auth, cursors)))
            threads.append(threading.Thread(target=kept, args=(pushes, index, auth, bodies)))
    for thread in threads:
        thread.start()
    try:
        with httpx.Client(base_url=base.BASE, timeout=60) as client:
            time.sleep(2 if load else 0)
            due = time.perf_counter()
            for _ in range(rounds):
                for auth, request in scene.calls:
                    time.sleep(max(0.0, due - time.perf_counter()))
                    found = client.request(auth=auth, **request)
                    answers[f"{request['method']} {request['url'].split('?')[0][:24]} {found.status_code}"] += 1
                    if "/core-pulls/" in request["url"] and not found.json()["kept"]:
                        answers[f"core-pulls not kept: {found.json()['reason']}"] += 1
                    due += CALL_S
    finally:
        done.set()
        for thread in threads:
            thread.join()
    if errors:
        raise errors[0]
    return answers


def told(answers: Counter[str]) -> str:
    """What the answers of a phase say beside its figures: those other than 200, and a load that ran short."""
    refused = {name: count for name, count in answers.items() if name != SHORT and not name.endswith(" 200")}
    text = f"\nAnswers other than 200: {refused or 'none'}"
    if answers[SHORT]:
        text += f"\n\nLess load at the end: {answers[SHORT]} of {DEVICES} devices had no push left"
    return text


def split(request: list[Any]) -> dict[str, float]:
    """One request in its parts (ms): the waits do not overlap the statements."""
    _name, ms, thread, pool, db, _statements = request
    return {"ms": ms, "thread": thread, "pool": pool, "db": db, "rest": ms - thread - pool - db}


def report(title: str, phase: str, found: Json) -> None:
    calls: dict[str, list[list[Any]]] = defaultdict(list)
    for request in found["requests"]:
        calls[request[0]].append(request)
    total = sum(request[5] for request in found["requests"])
    print(
        f"\n### {title}, {phase}: {found['seconds']:.0f} s, hub CPU {100 * found['cpu_s'] / found['seconds']:.0f} % of"
        f" a core, {total / found['seconds']:.0f} statements/s, switch interval {found['switch_interval_ms']:g} ms\n"
    )
    print("| Call | Requests | Over 100 ms | Slowest (ms) | thread | connection | statements | rest | Number |")
    print("|---|---|---|---|---|---|---|---|---|")
    for name, requests in sorted(calls.items()):
        worst = max(requests, key=lambda request: request[1])
        parts = split(worst)
        over = sum(request[1] > BUDGET_MS for request in requests)
        cells = " | ".join(f"{parts[part]:.1f}" for part in PARTS)
        print(f"| `{name}` | {len(requests)} | {over} | {cells} | {worst[5]} |")
    parts = [split(request) for request in found["requests"]]
    whole = sum(item["ms"] for item in parts)
    print(
        "\nShare of all time: " + ", ".join(f"{part} {sum(i[part] for i in parts) / whole:.0%}" for part in PARTS[1:])
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="the small device calls of the served hub in their parts")
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--title", default="hub")
    parser.add_argument("--rounds", type=int, default=100)
    parser.add_argument("--phases", nargs="+", choices=PHASES, default=list(PHASES))
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.serve is not None:
        return serve(json.loads(options.serve.read_text(encoding="utf-8")))
    from tests.platform.hub.conftest import hub_environ

    figures: Json = {}
    with base.fresh_database() as database, tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        scene = build(database, 4 * int(options.rounds * 9 * CALL_S / PUSH_S))
        environ, log = folder / "environ.json", folder / "hub.log"
        named = {"AGENT_HUB_PORT": base.PORT, "AGENT_HUB_CORE_REPOS_ORG": scene.org}
        named["AGENT_HUB_SLOW_REQUEST_MS"] = f"{BUDGET_MS:g}"
        environ.write_text(json.dumps(hub_environ(database, **named)), encoding="utf-8")
        with log.open("wb") as sink:
            command = [sys.executable, __file__, "--serve", str(environ)]
            hub = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=sink, stderr=sink)
        assert hub.stdin is not None
        try:
            base.wait_for(base.healthy, hub, "the hub did not start", log)
            for phase in options.phases:
                (load, busy, burst), result = PHASES[phase], folder / f"{phase}.json"
                order = {"result": str(result), "busy": busy, "bursts": burst}
                hub.stdin.write((json.dumps(order) + "\n").encode())
                hub.stdin.flush()
                base.wait_for(result.with_suffix(".ready").exists, hub, "the hub began no phase", log)
                answers = drive(scene, options.rounds, load=load)
                hub.stdin.write(b"end\n")
                hub.stdin.flush()
                base.wait_for(result.exists, hub, "the hub wrote no figures", log)
                figures[phase] = json.loads(result.read_text(encoding="utf-8"))
                report(options.title, phase, figures[phase])
                print(told(answers), flush=True)
            slow = [line for line in log.read_text(encoding="utf-8").splitlines() if "hub.slow" in line]
            print(f"\nThe hub's lines of requests over {BUDGET_MS:g} ms: {len(slow)}")
        finally:
            hub.terminate()
            hub.wait(timeout=60)
    if options.out is not None:
        options.out.write_text(json.dumps(figures), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
