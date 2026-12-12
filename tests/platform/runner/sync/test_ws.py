"""U-RUN-ws: signed upgrade, reconnect order reconcile -> push -> pull, heartbeat providers, hint dispatch, backoff
1 s -> 30 s with reset after 30 s stable, no redirects (03-api.md section 6.2), against the fake hub's real
loopback WebSocket server."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from websockets.exceptions import ConnectionClosedOK
from websockets.frames import Close

from agent_runner.sync import outbox
from agent_runner.sync import ws as ws_module
from agent_runner.sync.extensions import HeartbeatSection
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.push import SyncFatal
from agent_runner.sync.ws import EARLY_BEAT_S, HEARTBEAT_S, NAME_HEADER, WsClient, name_headers

from .conftest import Harness, run
from .test_outbox import fixture_body

PROBE_CONNECT = """
from agent_runner.sync.extensions import ConnectHook

async def reconcile(context):
    context.order.append("reconcile")

async def pull(context):
    pushed = [r for r in context.hub.requests if r.target == "/v1/device/outbox"]
    context.order.append(f"pull after {len(pushed)} pushes")

async def broken(context):
    raise RuntimeError("secret detail")

HOOKS = [ConnectHook("reconcile", "probe-reconcile", reconcile), ConnectHook("pull", "probe-pull", pull),
         ConnectHook("pull", "probe-broken", broken)]
"""

PROBE_HINTS = """
from agent_runner.sync.hints import hello

async def events(context, hint):
    context.order.append(("events", hint["scope_seq"]))

def wraps(context, hint):
    context.order.append(("wraps",))

async def reconcile(context, hint):
    raise RuntimeError("secret detail")

async def log(context, hint):
    context.order.append(("slow", hint["seq"]))
    await context.gate.wait()
    context.order.append(("slow done", hint["seq"]))

HANDLERS = {"events": events, "wraps": wraps, "reconcile": reconcile, "hello": hello, "log": log}
"""

PROBE_HEARTBEAT = """
from agent_runner.sync.extensions import HeartbeatSection

async def vms(context):
    return [{"vm_id": "vm-0000abcd", "state": "running"}]

async def sessions(context):
    raise RuntimeError("secret detail")

SECTIONS = [HeartbeatSection("vms", vms), HeartbeatSection("sessions", sessions)]
"""

SCOPE = "0190f000-0000-7000-8000-000000000001"


async def until(condition: Callable[[], bool], seconds: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


def probe_package(area_package: Callable[[dict[str, str]], str]) -> str:
    return area_package(
        {"probe/connect.py": PROBE_CONNECT, "probe/hints.py": PROBE_HINTS, "probe/heartbeat.py": PROBE_HEARTBEAT}
    )


def test_session_order_heartbeat_and_hint_dispatch(
    harness: Harness, area_package: Callable[[dict[str, str]], str]
) -> None:
    package = probe_package(area_package)

    async def body() -> None:
        async with harness.env(package=package) as env:
            context: Any = env.context
            context.order, context.hub = [], env.hub
            env.clock.real[HEARTBEAT_S] = 0.05
            await env.enqueue("metrics", fixture_body("metrics"))
            before = env.sync.ws.connected
            task = asyncio.ensure_future(env.sync.ws.run(context.stopping))
            await until(lambda: len(context.order) == 2 and len(env.hub.frames) >= 1)
            during = env.sync.ws.connected
            assert context.order == ["reconcile", "pull after 1 pushes"]
            assert sorted(env.hub.stored) == [1]
            frame = env.hub.frames[0]
            assert frame["vms"] == [{"vm_id": "vm-0000abcd", "state": "running"}]
            assert frame["sessions"] == []
            assert frame["capacity"]["vm_slots_free"] == 0
            for hint in (
                '{"type":"events","scope_id":"' + SCOPE + '","scope_seq":4}',
                "not json",
                '{"type":"bogus"}',
                '{"type":"reconcile"}',
                '{"type":"wraps"}',
                '{"type":"hello","hub_time":"2020-01-01T00:00:00.000Z"}',
                '{"type":"events","scope_id":"' + SCOPE + '","scope_seq":5}',
            ):
                env.hub.to_send.put_nowait(hint)
            await until(lambda: len(context.order) == 5)
            assert context.order[2:] == [("events", 4), ("wraps",), ("events", 5)]
            context.stopping.set()
            await asyncio.wait_for(task, 10)
            assert (before, during, env.sync.ws.connected) == (False, True, False)
            log = env.log()
            assert "runner.sync ws_connected count=1\n" in log
            assert env.hub.ws_features == [
                "log.admit,log.org_assign,log.platform_join,log.policy,log.support,log.trust,log.agents_alongside,"
                "vm.choice,github.ways,github.identities,github.enablement,github.app,prompt.withdraw,subscriptions,"
                "agent.profiles,platform.analysis,subscriptions.parallel,vnc,terminal,terminal.files,task.model,telegram,"
                "model.access_order,orchestrator.lookups,model.relay,central.repo_overview,central.requests,"
                "central.measurement"
            ]
            assert "runner.sync hint_invalid\n" in log
            assert "runner.sync hint_unknown type=bogus\n" in log
            assert "runner.sync hint_failed type=reconcile error=RuntimeError\n" in log
            assert "runner.sync clock_skew seconds=" in log
            assert "connect_hook_failed name=probe-broken error=RuntimeError" in log
            assert "heartbeat_section_failed field=sessions error=RuntimeError" in log
            assert "secret detail" not in log
            async with env.pool.connection() as conn:
                assert await outbox.get_state(conn, outbox.WS_LAST_CONNECT) is not None

    run(body)


def test_a_slow_hint_handler_never_holds_the_reading(
    harness: Harness, area_package: Callable[[dict[str, str]], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-03: handlers that waited for a busy store held the reading of the socket, the hub's buffer overflowed
    and every hint in it - seven stops among them - became one `reconcile`. The socket is read on while a handler
    waits; the hints wait in order, and beyond `HINT_BUFFER` they become one `reconcile`, as at the hub. A handler
    still running when the daemon stops is cancelled."""
    package = probe_package(area_package)
    monkeypatch.setattr(ws_module, "HINT_BUFFER", 2)

    async def body() -> None:
        async with harness.env(package=package) as env:
            context: Any = env.context
            context.order, context.hub, context.gate = [], env.hub, asyncio.Event()
            task = asyncio.ensure_future(env.sync.ws.run(context.stopping))
            await until(lambda: len(context.order) == 2)
            env.hub.to_send.put_nowait('{"type":"log","org_id":"' + SCOPE + '","seq":1}')
            await until(lambda: ("slow", 1) in context.order)
            for seq in (6, 7):
                env.hub.to_send.put_nowait('{"type":"events","scope_id":"' + SCOPE + f'","scope_seq":{seq}}}')
            await until(env.hub.to_send.empty)
            await asyncio.sleep(0.05)
            assert context.order[2:] == [("slow", 1)]  # the next hints wait for their turn, in order
            env.hub.to_send.put_nowait('{"type":"events","scope_id":"' + SCOPE + '","scope_seq":8}')
            await until(lambda: "runner.sync hints_overflow buffer=2" in env.log())  # read while the handler waits
            context.gate.set()
            await until(lambda: ("events", 8) in context.order)
            # 6 and 7 became one `reconcile` (the probe's reconcile fails, which is logged), then 8
            assert context.order[2:] == [("slow", 1), ("slow done", 1), ("events", 8)]
            assert "runner.sync hint_failed type=reconcile error=RuntimeError" in env.log()
            context.gate.clear()
            env.hub.to_send.put_nowait('{"type":"log","org_id":"' + SCOPE + '","seq":2}')
            await until(lambda: ("slow", 2) in context.order)
            context.stopping.set()  # the daemon stops: the waiting handler is cancelled
            await asyncio.wait_for(task, 10)
            assert ("slow done", 2) not in context.order

    run(body)


def test_the_upgrade_names_the_hardware_once(harness: Harness) -> None:
    """The proposal for the device's label rides on every upgrade request (percent-encoded), determined once."""

    async def body() -> None:
        asked: list[int] = []

        def device_name() -> str:
            asked.append(1)
            return " Mac Studio M5 Ultra \u2013 Büro\n"

        async with harness.env(options={"device_name": device_name}) as env:
            env.hub.refuse_ws = 1
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            encoded = "Mac%20Studio%20M5%20Ultra%20%E2%80%93%20B%C3%BCro"
            assert env.hub.ws_names == [encoded, encoded]
            assert asked == [1]

    run(body)


@pytest.mark.parametrize("outcome", ["none", "error"])
def test_the_upgrade_without_a_hardware_name(harness: Harness, outcome: str) -> None:
    async def body() -> None:
        def device_name() -> str | None:
            if outcome == "error":
                raise RuntimeError("secret detail")
            return None

        async with harness.env(options={"device_name": device_name}) as env:
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert env.hub.ws_names == [None]
            log = env.log()
            assert ("runner.sync device_name_failed error=RuntimeError\n" in log) is (outcome == "error")
            assert "secret detail" not in log

    run(body)


def test_name_headers() -> None:
    assert name_headers(None) == {}
    assert name_headers(" \n ") == {}
    assert name_headers("MacBook Pro M4 Max") == {NAME_HEADER: "MacBook%20Pro%20M4%20Max"}


def test_beat_soon_sends_the_next_heartbeat_at_once(harness: Harness) -> None:
    """A capacity change (VM area) does not wait for the 15 s period: the hub's estimate uses `pool_ready`."""

    async def body() -> None:
        async with harness.env() as env:
            env.clock.real[HEARTBEAT_S] = 60.0
            ws = env.sync.ws
            ws.beat_soon()  # without a socket: nothing to send, the first frame follows the connect
            task = asyncio.ensure_future(ws.run(env.context.stopping))
            await until(lambda: len(env.hub.frames) == 1)
            await asyncio.sleep(0.1)
            assert len(env.hub.frames) == 1
            ws.beat_soon()
            ws.beat_soon()
            await until(lambda: len(env.hub.frames) == 2)
            await asyncio.sleep(0.1)
            assert len(env.hub.frames) == 2  # coalesced into one frame
            assert env.clock.sleeps.count(EARLY_BEAT_S) == 1  # an early frame waits the minimum spacing first
            env.context.stopping.set()
            await asyncio.wait_for(task, 10)

    run(body)


def test_only_the_regular_heartbeat_measures_and_an_early_one_never_moves_it(harness: Harness) -> None:
    """ADR-819 section 2 (the owner: measured every 15 seconds): a section marked `timed` - the capacity - is told
    whether the heartbeat is the regular one. An early heartbeat (`beat_soon`) carries no measurement and leaves the
    regular one where it was due, 15 s after the previous regular one; an early one whose wait reaches that time is
    the regular one; and a new connection within the period starts with an early one."""

    async def body() -> None:
        async with harness.env() as env:
            ws = env.sync.ws
            now = [100.0]
            sleeps: list[float] = []
            asked: list[tuple[bool, float]] = []
            sent: list[dict[str, Any]] = []
            period = asyncio.Event()

            async def sleep(seconds: float) -> None:
                sleeps.append(seconds)
                if seconds != EARLY_BEAT_S:
                    await period.wait()  # the period ends when the test says so
                    period.clear()
                now[0] += seconds

            async def capacity(_context: Any, regular: bool) -> dict[str, int]:
                asked.append((regular, now[0]))
                measured = {"cpu_use_pct": 63, "memory_use_pct": 47} if regular else {}
                return {**ws_module.EMPTY_CAPACITY, **measured}

            async def vms(_context: Any) -> list[dict[str, str]]:
                return []

            class Sink:
                async def send(self, message: str) -> None:
                    sent.append(json.loads(message))

            ws.clock, ws.sleep = (lambda: now[0]), sleep
            ws.sections = {
                "capacity": HeartbeatSection("capacity", capacity, timed=True),
                "vms": HeartbeatSection("vms", vms),
            }
            ws.announced = await ws.announcement()
            task = asyncio.ensure_future(ws._heartbeats(cast(Any, Sink())))
            await until(lambda: len(sent) == 1)  # the first heartbeat of the daemon is a regular one
            now[0] = 105.0
            ws.beat_soon()
            await until(lambda: len(sent) == 2)  # early: no measurement, the regular one stays due at 115
            now[0] = 114.9
            ws.beat_soon()
            await until(lambda: len(sent) == 3)  # its wait of 0.25 s reaches 115: this is the regular one
            period.set()
            await until(lambda: len(sent) == 4)  # the period of 15 s is over: regular
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            # a new connection 5 s later: the regular heartbeat is not due yet, so it starts with an early one
            now[0] += 5.0
            task = asyncio.ensure_future(ws._heartbeats(cast(Any, Sink())))
            await until(lambda: len(sent) == 5 and len(sleeps) == 7)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert [regular for regular, _at in asked] == [True, False, True, True, False]
            assert [at for _regular, at in asked] == pytest.approx([100.0, 105.25, 115.15, 130.15, 135.15])
            measured = [set(ws_module.LOAD_KEYS) <= set(frame["capacity"]) for frame in sent]
            assert measured == [True, False, True, True, False]
            assert not any(set(ws_module.LOAD_KEYS) & set(frame["capacity"]) for frame in (sent[1], sent[4]))
            # after a regular heartbeat the whole period, after an early one only what is left of it
            assert sleeps == pytest.approx(
                [HEARTBEAT_S, EARLY_BEAT_S, 9.75, EARLY_BEAT_S, HEARTBEAT_S, HEARTBEAT_S, 10.0]
            )
            for frame in sent:
                env.hub.check("ws/device/heartbeat.json", frame)

    run(body)


def test_backoff_doubles_to_the_cap_with_jitter(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env(options={"random": lambda: 1.0}) as env:
            env.hub.refuse_ws = 7
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            first_beat = env.clock.sleeps.index(HEARTBEAT_S)
            assert env.clock.sleeps[:first_beat] == pytest.approx([1.2, 2.4, 4.8, 9.6, 19.2, 36.0, 36.0])
            assert env.hub.connections == 1
            assert env.log().count("ws_failed error=InvalidStatus") == 7

    run(body)


def test_backoff_resets_after_30_s_stable(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env(options={"random": lambda: 0.0}) as env:
            env.hub.refuse_ws = 2
            beats = []

            def on_sleep(seconds: float) -> None:
                if seconds == HEARTBEAT_S:
                    beats.append(seconds)
                    if len(beats) == 2:
                        env.hub.to_send.put_nowait(None)  # the hub closes after 30 s
                elif beats:
                    env.context.stopping.set()

            env.clock.on_sleep = on_sleep
            env.clock.real[HEARTBEAT_S] = 0.05
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            failures = [s for s in env.clock.sleeps if s != HEARTBEAT_S]
            assert failures == pytest.approx([0.8, 1.6, 0.8])
            assert "runner.sync ws_closed\n" in env.log()

    run(body)


class ClosingSocket:
    """A socket the hub has closed normally just as the runner sends: `send` raises `ConnectionClosedOK`, the receive
    side has not ended yet (the order the race produces on a loaded device)."""

    def __aiter__(self) -> ClosingSocket:
        return self

    async def __anext__(self) -> str:
        await asyncio.Event().wait()
        raise StopAsyncIteration

    async def send(self, message: str) -> None:
        raise ConnectionClosedOK(Close(1000, "bye"), Close(1000, "bye"), True)


def test_a_normal_close_seen_while_sending_is_a_close(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:

            @asynccontextmanager
            async def connect(url: str, headers: Mapping[str, str]) -> AsyncIterator[ClosingSocket]:
                yield ClosingSocket()

            env.sync.ws.connect = connect
            env.clock.on_sleep = lambda seconds: env.context.stopping.set()
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert "runner.sync ws_closed\n" in env.log()
            assert "ws_failed" not in env.log()

    run(body)


def test_redirects_are_not_followed(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            env.hub.redirect_ws = 1
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert env.clock.sleeps[:2] == [1.0, HEARTBEAT_S]
            assert "ws_failed error=InvalidStatus" in env.log()
            assert env.hub.connections == 1

    run(body)


def test_upgrade_with_a_signature_the_hub_refuses(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            env.hub.wall = lambda: env.wall.now + 3600
            env.clock.on_sleep = lambda _s: env.context.stopping.set()
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert env.hub.connections == 0
            assert "ws_failed error=InvalidStatus" in env.log()

    run(body)


def test_unreachable_hub_socket(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await env.hub.stop_ws()
            env.clock.on_sleep = lambda _s: env.context.stopping.set()
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert "ws_failed error=ConnectionRefusedError" in env.log()
            # a stopped client does not connect at all
            await env.sync.ws.run(env.context.stopping)

    run(body)


@pytest.mark.parametrize(
    ("error", "line"),
    [
        (SyncFatal("origin_seq_conflict"), "connect_push_stopped code=origin_seq_conflict"),
        (HubRefusal(403, "forbidden"), "connect_push_refused error=forbidden"),
        (HubTransportError("hub_unreachable"), "connect_push_failed reason=hub_unreachable"),
    ],
)
def test_push_failures_on_connect_do_not_end_the_session(harness: Harness, error: Exception, line: str) -> None:
    async def body() -> None:
        async with harness.env() as env:
            ws: WsClient = env.sync.ws

            async def failing() -> Any:
                raise error

            ws.pusher.drain = failing  # type: ignore[method-assign]
            await ws.on_connect()
            assert line in env.log()

    run(body)


LOGINS = SimpleNamespace(login_argv=("claude", "setup-token"), subscription_login_argv=("claude", "auth", "login"))
"""The login settings of a daemon with the default programs (`Config.login_argv`, `subscription_login_argv`)."""


def executable(path: Path) -> Path:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_a_device_without_its_login_program_announces_no_logins_until_it_is_installed(
    harness: Harness, tmp_path: Path
) -> None:
    """Production 2026-12-07: a device without Claude Code on its host announced `subscriptions`, the hub chose it for
    every login and each ended at once with `login_cli_failed`. While the program is missing in the daemon's `PATH`
    the device announces `login.cli_missing` instead of the login features; once it is installed the session ends at
    the next heartbeat and the new connection announces the logins again."""

    async def body() -> None:
        async with harness.env() as env:
            env.context.config = LOGINS
            env.context.host.env = {**env.context.host.env, "PATH": str(tmp_path)}
            env.clock.real[HEARTBEAT_S] = 0.05
            task = asyncio.ensure_future(env.sync.ws.run(env.context.stopping))
            await until(lambda: len(env.hub.frames) >= 2)
            first = (env.hub.ws_features[0] or "").split(",")
            assert ws_module.LOGIN_CLI_MISSING in first
            assert not set(ws_module.LOGIN_FEATURES) & set(first)
            assert len(env.hub.ws_features) == 1  # nothing changed: the connection stays
            executable(tmp_path / "claude")
            await until(lambda: len(env.hub.ws_features) == 2)
            second = (env.hub.ws_features[1] or "").split(",")
            assert set(ws_module.LOGIN_FEATURES) <= set(second)
            assert ws_module.LOGIN_CLI_MISSING not in second
            assert "runner.sync features_changed\n" in env.log()
            env.context.stopping.set()
            await asyncio.wait_for(task, 10)

    run(body)


def test_relay_and_secrets_are_announced_only_while_the_installation_can_serve_them() -> None:
    """A capability report, not a choice: with `RELAY_URL` and `RELAY_LISTEN` (`relay.tasks.configured`) the runner
    announces `central.relay` and `central.secrets` before the central features; without either setting it announces
    neither, so the hub never names `relay` or `secrets` for an executor that cannot serve them."""

    def announced(**relay: Any) -> tuple[str, ...]:
        return ws_module.features(SimpleNamespace(config=SimpleNamespace(login_argv=None, **relay)))

    assert ws_module.RELAY_FEATURES == ("central.relay", "central.secrets")
    present = announced(relay_url="https://relay.example/relay/v1", relay_listen=("127.0.0.1", 8443))
    assert present[-4:] == (*ws_module.RELAY_FEATURES, *ws_module.CENTRAL_FEATURES)
    for absent in (
        {"relay_url": "https://relay.example/relay/v1"},
        {"relay_listen": ("127.0.0.1", 8443)},
        {"relay_url": None, "relay_listen": None},
        {},
    ):
        found = announced(**absent)
        assert not set(ws_module.RELAY_FEATURES) & set(found)
        assert found[-2:] == ws_module.CENTRAL_FEATURES
    assert not set(ws_module.RELAY_FEATURES) & set(ws_module.features(None))


def test_login_ready_resolves_the_login_program_like_the_login_and_the_doctor(tmp_path: Path) -> None:
    host = SimpleNamespace(env={"PATH": str(tmp_path)})
    assert ws_module.login_ready(SimpleNamespace()) is True  # no login settings: nothing to check
    assert ws_module.login_ready(SimpleNamespace(config=SimpleNamespace(login_argv=None))) is True
    assert ws_module.login_ready(SimpleNamespace(config=LOGINS)) is False  # no host environment: no `PATH`
    assert ws_module.login_ready(SimpleNamespace(config=LOGINS, host=host)) is False
    missing = ws_module.features(SimpleNamespace(config=LOGINS, host=host))
    assert missing[-3:] == (ws_module.LOGIN_CLI_MISSING, *ws_module.CENTRAL_FEATURES)
    (tmp_path / "claude").mkdir()  # a directory has the execute bit, but is no program
    assert ws_module.login_ready(SimpleNamespace(config=LOGINS, host=host)) is False
    (tmp_path / "claude").rmdir()
    executable(tmp_path / "claude")
    assert ws_module.login_ready(SimpleNamespace(config=LOGINS, host=host)) is True
    assert ws_module.features(SimpleNamespace(config=LOGINS, host=host)) == (
        *ws_module.FEATURES,
        *ws_module.CENTRAL_FEATURES,
    )
    # a double as `LOGIN_ARGV` (absolute, as the end-to-end tests set it) decides alone, as in the doctor check
    double = tmp_path / "double"
    double.write_text("", encoding="utf-8")  # not executable
    (tmp_path / "claude").unlink()
    replaced = SimpleNamespace(login_argv=(str(double), "setup-token"), subscription_login_argv=("claude", "auth"))
    assert ws_module.login_ready(SimpleNamespace(config=replaced, host=host)) is False
    double.chmod(0o755)
    assert ws_module.login_ready(SimpleNamespace(config=replaced, host=host)) is True


def test_default_heartbeat_frame(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            frame = await env.sync.ws.heartbeat_frame()
            env.hub.check("ws/device/heartbeat.json", frame)
            assert frame["sessions"] == []
            assert frame["vms"] == []

    run(body)
