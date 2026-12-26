#!/usr/bin/env python3
# agent-resources: cpus=1 memory=2GiB
"""`GET /v1/device/pull` and `POST /v1/device/outbox` on the hub as it serves, at both switch intervals, beside the
bursts of `outbox_push_bursts.py`.

Each turn of `INTERVALS_MS` gets a database and a hub process of its own (`agent_hub.cli.serve`, its `SWITCH_INTERVAL_S`
set to the interval; nothing else differs). This process drives it over HTTP: `DEVICES` devices, one thread each. In a
round of `ROUND_S` every device sends one pull, all within `PULLS_WITHIN_S`, and one push of eight items as a runner
sends them, spread over the round. A pull goes on from the last event of the pull before, as the runner's does.

A turn has two phases on the same hub: `QUIET_ROUNDS` rounds without a burst, then `ROUNDS` rounds beside the bursts. The
number of requests is fixed. So are the bursts: every turn gets the same ones from the same seed, their groups as often
as the first turn's quiet phase asks for (`outbox_push_bursts.group_every`), so that the CPU time compares.

A turn beside the bursts is valid when 12 to 18 % of the windows of the hub's process are over 80 % of a core. After all
turns every invalid one is run once more, with its groups 15 % rarer or more frequent, while `--seconds` lasts. Both are
printed, whatever they gave.

Measured in the hub process: every request by the hub's own time (`agent_hub.http.timing`), the CPU time and the context
switches of the process, the CPU time of the load's threads, the borrowers that waited for a connection, the statements
over 100 ms. Measured by the client: every request from its sending to its answer; that holds what the hub's own time
does not see, the wait until the event loop took the request.

The tables are small, unlike production's. Databases and devices come from `../hub-switch-interval/measure.py`. In the
root of a checkout with `.[platform,platform-test]` installed and `AGENT_HUB_TEST_POSTGRES` set; port 8788 must be free:

    python docs/platform/measurements/outbox-push/served_routes.py --out /tmp/served.json
"""

# ruff: noqa: T201, PLC0415
# (a measurement script, outside the linted paths of the Makefile; the hub's process imports no test module)

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "hub-switch-interval")]

import measure as base  # noqa: E402
import outbox_push_bursts as bursts  # noqa: E402

Json = dict[str, Any]
INTERVALS_MS = (5.0, 0.2, 0.2, 5.0)
DEVICES = 12
ROUNDS = 72
QUIET_ROUNDS = 16
ROUND_S = 1.25
PULLS_WITHIN_S = 0.03
ROUTES = {"/v1/device/pull": "pull", "/v1/device/outbox": "push"}
BUDGET_MS = 100.0
SHOWN = 6
"""How many of the slowest requests of a route the summary names; `--out` keeps all."""


# --- the hub process ---


class Control:
    """Runs one phase per line of its input: `{"every": seconds or null, "result": file}`; the next line ends it."""

    def __init__(self) -> None:
        self.server: Any = None
        self.requests: list[tuple[str, float, float]] = []

    def attach(self, server: Any) -> None:
        """Called by `cli.serve` with its server, before it runs."""
        from agent_hub.http import timing

        self.server = server
        record = timing.TIMINGS.request

        def recorded(method: str, route: str, kind: str, seconds: float) -> None:
            ended = time.perf_counter()
            record(method, route, kind, seconds)
            if route in ROUTES:
                self.requests.append((ROUTES[route], ended - seconds, ended))

        timing.TIMINGS.request = recorded  # type: ignore[method-assign]
        threading.Thread(target=self.run, daemon=True).start()

    def opened(self) -> None:
        """Called when a phase begins (`push_parts.py`)."""

    def closed(self) -> None:
        """Called when a phase ended, while its load still runs (`push_parts.py`)."""

    def kept(self, result: Path, load: bursts.Bursts) -> None:
        """Called once the load of the phase ended, before its figures are written (`push_parts.py`)."""

    def run(self) -> None:
        for line in sys.stdin:
            order = json.loads(line)
            result = Path(order["result"])
            every = order["every"]
            load = bursts.Bursts(every or bursts.GROUP_EVERY, computing=every is not None)
            pool = self.server.hub_pool()
            with load, bursts.Windows() as windows:
                self.requests.clear()
                self.opened()
                before, waits, started = base.usage(), dict(pool.get_stats()), time.perf_counter()
                result.with_suffix(".ready").touch()
                sys.stdin.readline()
                after, waited, seconds = base.usage(), dict(pool.get_stats()), time.perf_counter() - started
                self.closed()
            self.kept(result, load)
            found: Json = {
                "switch_interval_ms": sys.getswitchinterval() * 1000,
                "seconds": seconds,
                "own_share": sum(window.full() for window in windows.found) / len(windows.found),
                "load_cpu_s": sum(burst.cpu for burst in load.done),
                "waited": waited.get("requests_queued", 0) - waits.get("requests_queued", 0),
                "wait_ms": waited.get("requests_wait_ms", 0) - waits.get("requests_wait_ms", 0),
                "requests": [
                    [route, (ended - begun) * 1000, load.met(begun, ended)] for route, begun, ended in self.requests
                ],
                **{name: after[name] - before[name] for name in after},
            }
            if every is not None:
                checked = bursts.summary(load, windows.found, alone=False)
                found |= {"load": checked.lines, "wrong": checked.wrong}
            part = result.with_suffix(".part")
            part.write_text(json.dumps(found), encoding="utf-8")
            part.rename(result)


def serve(order: Json, control: Control | None = None) -> int:
    from agent_hub import cli
    from agent_hub.config import load_config

    cli.SWITCH_INTERVAL_S = order["interval_ms"] / 1000
    cli.SERVER_OBSERVERS.append((control or Control()).attach)
    return cli.serve(load_config(order["environ"]))


# --- the driving process ---


def drive(devices: list[Any], rounds: range, round_s: float) -> list[tuple[str, float]]:
    """The requests of these rounds on the fixed schedule, a late one at once; the client's time of each (ms)."""
    import httpx

    errors: list[BaseException] = []
    times: list[tuple[str, float]] = []
    started = time.perf_counter() + 0.2

    def run(index: int, device: Any) -> None:
        def sent(route: str, moment: float, **request: Any) -> Any:
            time.sleep(max(0.0, started + moment - time.perf_counter()))
            begun = time.perf_counter()
            answer = client.request(auth=device.auth, **request)
            times.append((route, (time.perf_counter() - begun) * 1000))
            if answer.status_code != 200:
                raise RuntimeError(f"{route}: {answer.status_code} {answer.text[:300]}")
            return answer.json()

        try:
            with httpx.Client(base_url=base.BASE, timeout=60) as client:
                for number, turn in enumerate(rounds):
                    begin = number * round_s
                    pulled = sent(
                        "pull",
                        begin + PULLS_WITHIN_S * index / len(devices),
                        method="GET",
                        url="/v1/device/pull",
                        params={"cursor": device.cursor},
                    )
                    if pulled["events"]:
                        last = pulled["events"][-1]
                        device.cursor = f"{last['scope_id']}:{last['scope_seq']}"
                    pushed = sent(
                        "push",
                        begin + round_s * (index + 1) / (len(devices) + 1),
                        method="POST",
                        url="/v1/device/outbox",
                        json=device.pushes[turn],
                    )
                    device.answers.update(result["status"] for result in pushed["results"])
        except BaseException as error:  # raised below, in the main thread
            errors.append(error)

    threads = [threading.Thread(target=run, args=(index, device)) for index, device in enumerate(devices)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]
    return times


def turn(
    interval_ms: float,
    every: float | None,
    options: argparse.Namespace,
    *,
    script: str = __file__,
    extra: Json | None = None,
    environ_of_hub: dict[str, str] | None = None,
) -> Json:
    """One turn: both phases on a hub of its own. Without `every` its quiet phase decides how often the groups come.
    `push_parts.py` starts its own `script` as the hub, with `extra` in its order."""
    from tests.platform.hub.conftest import hub_environ

    begun = time.monotonic()
    with base.fresh_database() as database, tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        devices = base.build_devices(database, DEVICES, options.quiet_rounds + options.rounds)
        order, log = folder / "order.json", folder / "hub.log"
        environ = hub_environ(database, AGENT_HUB_PORT=base.PORT)
        told_hub = {"environ": environ, "interval_ms": interval_ms, **(extra or {})}
        order.write_text(json.dumps(told_hub), encoding="utf-8")
        with log.open("wb") as sink:
            command = [sys.executable, script, "--serve", str(order)]
            hub = subprocess.Popen(  # noqa: S603
                command, stdin=subprocess.PIPE, stdout=sink, stderr=sink, env=environ_of_hub
            )
        assert hub.stdin is not None
        phases: dict[str, Json] = {}
        try:
            base.wait_for(base.healthy, hub, "the hub did not start", log)
            setup = time.monotonic() - begun
            for name, first, count in (
                ("quiet", 0, options.quiet_rounds),
                ("bursts", options.quiet_rounds, options.rounds),
            ):
                if name == "bursts" and every is None:
                    every = bursts.group_every(phases["quiet"]["own_share"])
                result = folder / f"{name}.json"
                line = json.dumps({"every": every if name == "bursts" else None, "result": str(result)})
                hub.stdin.write(line.encode() + b"\n")
                hub.stdin.flush()
                base.wait_for(result.with_suffix(".ready").exists, hub, "the hub began no phase", log)
                counted = log.stat().st_size
                client = drive(devices, range(first, first + count), options.round_s)
                hub.stdin.write(b"end\n")
                hub.stdin.flush()
                base.wait_for(result.exists, hub, "the hub wrote no figures", log)
                found: Json = json.loads(result.read_text(encoding="utf-8"))
                text = log.read_bytes()[counted:].decode(errors="replace")
                slow = [line for line in text.splitlines() if "hub.statement owner=" in line]
                found |= {"client": client, "statements_over": [line[-300:] for line in slow]}
                expected = {"pull": DEVICES * count, "push": DEVICES * count}
                if Counter(route for route, *_ in found["requests"]) != expected:
                    raise SystemExit(f"not every request was measured: {len(found['requests'])} of {expected}")
                phases[name] = found
        finally:
            hub.terminate()
            hub.wait(timeout=60)
    answers = sum((device.answers for device in devices), Counter())
    if set(answers) != {"ok"}:
        raise SystemExit(f"not every item was taken: {dict(answers)}")
    return {"interval_ms": interval_ms, "every": every, "setup_s": setup, "s": time.monotonic() - begun, **phases}


def told(title: str, found: Json) -> list[str]:
    """The lines of one turn in the summary."""
    lines = [f"{title}, {found['interval_ms']:g} ms; {found['s']:.0f} s, {found['setup_s']:.0f} s of it to set up"]
    for name in ("quiet", "bursts"):
        phase, parts = found[name], []
        for route in ("pull", "push"):
            own = [(ms, met) for kind, ms, met in phase["requests"] if kind == route]
            client = max(ms for kind, ms in phase["client"] if kind == route)
            over = sum(ms > BUDGET_MS for ms, _met in own)
            met = f", met {sum(met for _ms, met in own)}" if name == "bursts" else ""
            parts.append(f"{route} {max(own)[0]:.1f} ({over}/{len(own)}{met}; client {client:.0f})")
        load = phase["load_cpu_s"]
        valid = "" if name == "quiet" else " INVALID" if phase["wrong"] else " valid"
        lines.append(f" {name}: {' | '.join(parts)} | busy {100 * phase['own_share']:.1f} %{valid}")
        lines.append(
            f"  hub CPU {phase['cpu_s']:.1f} s in {phase['seconds']:.0f} s, without the load"
            f" {1000 * (phase['cpu_s'] - load) / len(phase['requests']):.1f} ms a request; switches"
            f" {phase['involuntary_switches']}+{phase['voluntary_switches']}; waited for a connection"
            f" {phase['waited']} ({phase['wait_ms']} ms); statements over {len(phase['statements_over'])}"
        )
    for route in ("pull", "push"):
        slowest = sorted((ms for kind, ms, _met in found["bursts"]["requests"] if kind == route), reverse=True)
        lines.append(f"  slowest {route}: {' '.join(f'{ms:.0f}' for ms in slowest[:SHOWN])}")
    return [*lines, *(f"  invalid: {text}" for text in found["bursts"]["wrong"])]


def main() -> int:
    parser = argparse.ArgumentParser(description="pull and push on the served hub at both switch intervals")
    parser.add_argument("--serve", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--intervals-ms", type=float, nargs="+", default=INTERVALS_MS)
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--quiet-rounds", type=int, default=QUIET_ROUNDS)
    parser.add_argument("--round-s", type=float, default=ROUND_S)
    parser.add_argument("--seconds", type=float, default=900, help="no turn is repeated that would end after this")
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    if options.serve is not None:
        return serve(json.loads(options.serve.read_text(encoding="utf-8")))
    begun, turns, every = time.monotonic(), [], None
    print(
        f"served hub: {DEVICES} devices x {options.rounds} rounds of {options.round_s:g} s after"
        f" {options.quiet_rounds} quiet ones; slowest ms (over 100 ms/requests)",
        flush=True,
    )

    def run(title: str, interval_ms: float, groups: float | None) -> Json:
        found = {"title": title, **turn(interval_ms, groups, options)}
        turns.append(found)
        if options.out is not None:
            options.out.write_text(json.dumps(turns), encoding="utf-8")
        print("\n".join(told(title, found)), flush=True)
        return found

    for number, interval_ms in enumerate(options.intervals_ms, start=1):
        every = run(f"turn {number}", interval_ms, every)["every"]
        if number == 1:
            print(f"a group of bursts about every {every:.2f} s in every turn", flush=True)
    good = True
    for found in [found for found in turns if found["bursts"]["wrong"]]:
        if time.monotonic() - begun + found["s"] * 1.1 > options.seconds:
            print(f"{found['title']}: no time to repeat it", flush=True)
            good = False
            continue
        rarer = found["bursts"]["own_share"] > bursts.TARGET
        again = run(f"{found['title']} again", found["interval_ms"], found["every"] * (1.15 if rarer else 1 / 1.15))
        good = good and not again["bursts"]["wrong"]
    print(f"in all {time.monotonic() - begun:.0f} s; every turn valid or validly repeated: {good}", flush=True)
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
