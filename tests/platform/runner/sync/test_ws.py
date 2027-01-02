"""U-RUN-ws: signed upgrade, reconnect order reconcile -> push -> pull, heartbeat providers, hint dispatch, backoff
1 s -> 30 s with reset after 30 s stable, no redirects (03-api.md section 6.2), against the fake hub's real
loopback WebSocket server."""

from __future__ import annotations

import asyncio
import functools
import io
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK
from websockets.frames import Close

from agent_runner import registry
from agent_runner.runplace.stream import channel_for
from agent_runner.sync import outbox
from agent_runner.sync import ws as ws_module
from agent_runner.sync.extensions import HeartbeatSection
from agent_runner.sync.hints import runs_at_once
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.push import SyncFatal
from agent_runner.sync.ws import (
    CENTRAL_FEATURES,
    CODEX_APP_SERVER,
    EARLY_BEAT_S,
    FEATURES,
    HEARTBEAT_S,
    HOST_HEADER,
    NAME_HEADER,
    RUNNER_VERSION,
    VERSION_HEADER,
    WsClient,
    connection_features,
    host_headers,
    name_headers,
)
from agent_runner.vm import golden, records

from .conftest import Harness, run
from .test_outbox import fixture_body

ANNOUNCED = (*FEATURES, *CENTRAL_FEATURES)
"""What every runner of this release announces before its attested runtimes (ADR-538: `CENTRAL_FEATURES` close the
list of `features`)."""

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
CODEX_MODEL = "openai/gpt-codex"


async def until(condition: Callable[[], bool], seconds: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


def probe_package(area_package: Callable[[dict[str, str]], str]) -> str:
    return area_package(
        {"probe/connect.py": PROBE_CONNECT, "probe/hints.py": PROBE_HINTS, "probe/heartbeat.py": PROBE_HEARTBEAT}
    )


def configured_catalog(root: Path, *, route: object) -> Path:
    default_root = golden.default_root()
    assert default_root is not None
    source = default_root / "src" / "agent_runner" / "model" / "model-catalog.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    data["models"][CODEX_MODEL] = {"context_window": 200_000, "max_output": 100_000}
    data["access"]["openai_api_key"] = route
    path = root / "model-catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def configure_codex(env: Any, root: Path, catalog: Path | None) -> None:
    env.context.config = SimpleNamespace(
        home=root,
        model_catalog=catalog,
        golden_template=None,
        github_oauth_client_id=None,
        github_client_id=None,
        operator_github_token_file=None,
    )


async def add_ready_golden(env: Any, version: str, lima_name: str) -> None:
    async with env.pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE runner.golden SET state = 'retired' WHERE state = 'ready'")
        await conn.execute(
            "INSERT INTO runner.golden"
            " (version, lima_name, claude_version, guest_version, image_digest, built_at, state)"
            " VALUES (%s, %s, 'test', 'test', 'sha256:test', now(), 'ready')",
            (version, lima_name),
        )


def write_codex_receipt(root: Path, version: str, lima_name: str, *, attestation: object | None = None) -> Path:
    source = golden.load_source()
    capability = attestation
    if capability is None:
        capability = {
            "capability": f"codex-app-server-{source.versions['codex']}",
            "sha256": source.versions["codex_tarball_sha256"],
        }
    records = root / "golden"
    records.mkdir(parents=True, exist_ok=True)
    path = records / f"{version}.json"
    # the build's record that the program's attack-suite gate passed for exactly this attestation (ADR-021)
    build = {"codex_app_server": capability, golden.ATK_PASSED: {"codex_app_server": capability}}
    path.write_text(json.dumps({"version": version, "lima_name": lima_name, "build": build}), encoding="utf-8")
    return path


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
            assert frame["sessions"] is None  # the read failed: unknown, never "the device has none"
            assert frame["capacity"]["pool_ready"] == 0
            assert not {"vm_slots_total", "vm_slots_free", "sessions_per_vm", "vms_max"} & set(frame["capacity"])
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
                "run.placed,run.relay,log.admit,log.org_assign,log.platform_join,log.policy,log.support,log.trust,"
                "log.agents_alongside,log.agent_access,log.agent_chain,"
                "vm.choice,github.ways,github.identities,github.enablement,github.app,prompt.withdraw,subscriptions,"
                "agent.profiles,platform.analysis,subscriptions.parallel,vnc,terminal,terminal.files,browser.operate,"
                "task.model,telegram,"
                "code.runner_outdated,model.access_order,orchestrator.lookups,model.relay,profile.tools,"
                "mac.booking,vm.cpus,capacity.move,review.once,subagent.retry,model.admin_private,"
                "model.program_records,model.program_personal,subscriptions.own,ready.hub,review.ended,"
                "github.release_review,github.person_act,github.person_act_agent,"
                "wait.self_pull,mac.refusal,loki.pending,"
                "subscriptions.addresses,program.sessions,start.confirmed,"
                "subagent.beside,log.capacity,child.program,work.placed,login.program_options,"
                "subscriptions.own_words,child.refusal,idle.live,rerun.heavy,hold.files,"
                "notice.checks_unread,"
                "ci.central_build,ci.placed_check,ci.measuring,ci.hub_check,"
                "central.requests,central.measurement,central.program_renewal,central.renewal_freshness,"
                "central.revocation"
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


WAKING_HINTS = (
    PROBE_HINTS
    + """
from agent_runner.sync.hints import at_once

@at_once
async def start(context, hint):
    context.order.append(("start", hint["session_id"]))

HANDLERS["session.start"] = start
"""
)


def test_a_start_hint_overtakes_a_flood_of_hints_that_wait(
    harness: Harness, area_package: Callable[[dict[str, str]], str]
) -> None:
    """intern#800: `hints_overflow buffer=256` on every device, and a dropped or waiting `session.start` left its
    session without a VM. A handler that only wakes a task runs as its hint arrives, whatever waits before it, and an
    overflow never drops it."""
    package = area_package({"probe/connect.py": PROBE_CONNECT, "probe/hints.py": WAKING_HINTS})

    async def body() -> None:
        async with harness.env(package=package) as env:
            context: Any = env.context
            context.order, context.hub, context.gate = [], env.hub, asyncio.Event()
            task = asyncio.ensure_future(env.sync.ws.run(context.stopping))
            await until(lambda: len(context.order) == 2)
            env.hub.to_send.put_nowait('{"type":"log","org_id":"' + SCOPE + '","seq":1}')
            await until(lambda: ("slow", 1) in context.order)
            last = ws_module.HINT_BUFFER + 1
            early, late = (f"0190f000-0000-7000-8000-00000000000{digit}" for digit in (1, 2))
            for seq in range(1, last + 1):
                env.hub.to_send.put_nowait('{"type":"events","scope_id":"' + SCOPE + f'","scope_seq":{seq}}}')
                if seq in (1, last):
                    started = early if seq == 1 else late
                    env.hub.to_send.put_nowait('{"type":"session.start","session_id":"' + started + '"}')
            await until(lambda: ("start", late) in context.order)
            assert "runner.sync hints_overflow buffer=256" in env.log()
            assert context.order[2:] == [("slow", 1), ("start", early), ("start", late)]  # the slow one still waits
            context.stopping.set()
            await asyncio.wait_for(task, 10)

    run(body)


def test_every_hint_that_only_wakes_a_task_is_run_as_it_arrives() -> None:
    """Such a handler never waits: its coroutine ends at the first step. The others may ask the store, the hub or a
    guest."""
    handlers = registry.hint_handlers()
    waking = {name for name, handler in handlers.items() if runs_at_once(handlers, json.dumps({"type": name}))}
    assert waking == {
        "session.start",
        "reconcile",
        "log",
        "wraps",
        "decertified",
        "events",
        "session.orchestrator",
        "github_events",
        "notice_now",
        "fix_order_now",
        "request",
        "work.call",
    }
    context = SimpleNamespace(identity=None, sync_runtime=None, log=io.StringIO(), config=None)
    for name in sorted(waking):
        with pytest.raises(StopIteration):
            handlers[name](context, {"type": name, "request_id": SCOPE}).send(None)
    assert not runs_at_once(handlers, "no json")
    assert not runs_at_once(handlers, '{"type":"unknown"}')


SLOW_PULL = """
from agent_runner.sync.extensions import ConnectHook

async def pull(context):
    context.order.append("pull started")
    await context.gate.wait()
    context.order.append("pull done")

HOOKS = [ConnectHook("pull", "probe-slow-pull", pull)]
"""


def test_the_socket_is_read_while_the_connect_hooks_run(
    harness: Harness, area_package: Callable[[dict[str, str]], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-16: a new device's connect hook `inbox.pull` ran for many minutes and the socket was read only after the
    connect hooks; the hints the hub sent meanwhile filled the client's queue (`max_queue`), the client stopped reading
    the connection, the pong to its keepalive ping stayed unread and the keepalive ended the connection about every
    50 s (20 s + 20 s + the close). The socket is read while the hooks run: the connection stays up over many keepalive
    periods, and the hints are dispatched in order once the hooks are done."""
    package = area_package({"probe/connect.py": SLOW_PULL, "probe/hints.py": PROBE_HINTS})
    # a keepalive of 0.2 s instead of the 20 s of `websockets`: ten periods pass while the hook runs
    monkeypatch.setattr(
        ws_module, "_NoRedirect", functools.partial(ws_module._NoRedirect, ping_interval=0.2, ping_timeout=0.2)
    )

    async def body() -> None:
        async with harness.env(package=package) as env:
            context: Any = env.context
            context.order, context.hub, context.gate = [], env.hub, asyncio.Event()
            task = asyncio.ensure_future(env.sync.ws.run(context.stopping))
            await until(lambda: "pull started" in context.order)
            for seq in range(1, 65):  # far beyond the client's queue of 16 frames
                env.hub.to_send.put_nowait('{"type":"events","scope_id":"' + SCOPE + f'","scope_seq":{seq}}}')
            await until(env.hub.to_send.empty)
            await asyncio.sleep(2.0)  # ten keepalive periods while the hook runs
            assert "ws_failed" not in env.log()
            assert env.hub.connections == 1
            assert context.order == ["pull started"]  # no hint overtakes the connect hooks
            context.gate.set()
            await until(lambda: ("events", 64) in context.order)
            assert context.order == ["pull started", "pull done", *[("events", seq) for seq in range(1, 65)]]
            assert env.hub.connections == 1
            context.stopping.set()
            await asyncio.wait_for(task, 10)

    run(body)


def test_every_request_names_what_this_runner_does_with_handed_renewals(harness: Harness) -> None:
    """Also before the live channel announced anything: after a rollback the hub tells the runners apart by it."""

    async def body() -> None:
        async with harness.env() as env:
            await env.sync.client.request("GET", "/v1/device/state")
            assert env.hub.ws_features == []
            assert env.hub.renewal_features == ["central.program_renewal,central.renewal_freshness"]

    run(body)


def test_codex_feature_tracks_the_attested_current_ready_golden_on_reconnect(harness: Harness, tmp_path: Path) -> None:
    async def body() -> None:
        async with harness.env() as env:
            catalog = configured_catalog(tmp_path, route={"default": CODEX_MODEL, "allowed": [CODEX_MODEL]})
            configure_codex(env, tmp_path, catalog)
            await add_ready_golden(env, "ready-codex", "golden-ready-codex")
            write_codex_receipt(tmp_path, "ready-codex", "golden-ready-codex")

            task = asyncio.ensure_future(env.sync.ws.run(env.context.stopping))
            await until(lambda: len(env.hub.ws_features) == 1)
            first_features = env.hub.ws_features[0]
            assert first_features is not None
            assert first_features.split(",") == [*ANNOUNCED, CODEX_APP_SERVER]

            await add_ready_golden(env, "ready-older", "golden-ready-older")
            write_codex_receipt(tmp_path, "ready-older", "golden-ready-older", attestation={"capability": "old"})
            env.hub.to_send.put_nowait(None)
            await until(lambda: len(env.hub.ws_features) == 2)
            second_features = env.hub.ws_features[1]
            assert second_features is not None
            assert second_features.split(",") == list(ANNOUNCED)
            env.context.stopping.set()
            await asyncio.wait_for(task, 10)

    run(body)


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "malformed",
        "not_object",
        "missing_build",
        "manual_flag",
        "old_release",
        "wrong_archive",
        "wrong_version",
        "wrong_record",
        "unsafe_version",
    ],
)
def test_codex_feature_omits_unattested_ready_records(harness: Harness, tmp_path: Path, case: str) -> None:
    async def body() -> None:
        async with harness.env() as env:
            catalog = configured_catalog(tmp_path, route={"default": CODEX_MODEL, "allowed": [CODEX_MODEL]})
            configure_codex(env, tmp_path, catalog)
            version = ".." if case == "unsafe_version" else f"ready-{case}"
            lima_name = f"golden-ready-{case}"
            await add_ready_golden(env, version, lima_name)
            if case not in {"missing", "unsafe_version"}:
                path = write_codex_receipt(tmp_path, version, lima_name)
                if case == "malformed":
                    path.write_text("{", encoding="utf-8")
                elif case == "not_object":
                    path.write_text("[]", encoding="utf-8")
                elif case == "missing_build":
                    path.write_text(json.dumps({"version": version, "lima_name": lima_name}), encoding="utf-8")
                elif case == "manual_flag":
                    write_codex_receipt(tmp_path, version, lima_name, attestation=True)
                elif case == "old_release":
                    source = golden.load_source()
                    write_codex_receipt(
                        tmp_path,
                        version,
                        lima_name,
                        attestation={
                            "capability": "codex-app-server-0.0.0",
                            "sha256": source.versions["codex_tarball_sha256"],
                        },
                    )
                elif case == "wrong_archive":
                    source = golden.load_source()
                    write_codex_receipt(
                        tmp_path,
                        version,
                        lima_name,
                        attestation={
                            "capability": f"codex-app-server-{source.versions['codex']}",
                            "sha256": "0" * 64,
                        },
                    )
                elif case == "wrong_version":
                    document = json.loads(path.read_text(encoding="utf-8"))
                    document["version"] = "another-ready-version"
                    path.write_text(json.dumps(document), encoding="utf-8")
                elif case == "wrong_record":
                    document = json.loads(path.read_text(encoding="utf-8"))
                    document["lima_name"] = "another-golden"
                    path.write_text(json.dumps(document), encoding="utf-8")
            assert await connection_features(env.context) == ANNOUNCED

    run(body)


def test_codex_feature_without_a_store_keeps_ordinary_features() -> None:
    config = SimpleNamespace(
        github_oauth_client_id=None,
        github_client_id=None,
        operator_github_token_file=None,
    )
    context = SimpleNamespace(config=config, pool=None)
    assert run(lambda: connection_features(context)) == ANNOUNCED


def test_codex_feature_without_a_ready_golden_keeps_ordinary_features(harness: Harness, tmp_path: Path) -> None:
    async def body() -> None:
        async with harness.env() as env:
            catalog = configured_catalog(tmp_path, route={"default": CODEX_MODEL, "allowed": [CODEX_MODEL]})
            configure_codex(env, tmp_path, catalog)
            assert await connection_features(env.context) == ANNOUNCED

    run(body)


@pytest.mark.parametrize("route", [None, {"default": None, "allowed": []}, [], "invalid_json"])
def test_codex_feature_follows_the_attested_receipt_whatever_the_catalog_says(
    harness: Harness, tmp_path: Path, route: object
) -> None:
    """Rule E-71: the device announces what it can run - the attested runtime of its ready golden -, never a policy of
    its catalog; whether Codex is offered is the hub's decision (ADR-431)."""

    async def body() -> None:
        async with harness.env() as env:
            if route == "invalid_json":
                malformed_catalog = tmp_path / "model-catalog.json"
                malformed_catalog.write_text("{", encoding="utf-8")
                catalog: Path | None = malformed_catalog
            else:
                catalog = None if route is None else configured_catalog(tmp_path, route=route)
            configure_codex(env, tmp_path, catalog)
            await add_ready_golden(env, "ready-route", "golden-ready-route")
            write_codex_receipt(tmp_path, "ready-route", "golden-ready-route")
            assert await connection_features(env.context) == (*ANNOUNCED, ws_module.CODEX_APP_SERVER)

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


def test_every_upgrade_names_the_runner_version_of_this_release(harness: Harness) -> None:
    """KONZEPT E-89: every upgrade request, also a repeated one, carries `Agent-Runner-Version: <RUNNER_VERSION>`; the
    hub judges it, the runner only reports it."""

    async def body() -> None:
        async with harness.env() as env:
            env.hub.refuse_ws = 1
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert env.hub.ws_versions == [str(RUNNER_VERSION), str(RUNNER_VERSION)]
            assert VERSION_HEADER == "Agent-Runner-Version"

    run(body)


COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize("commit", [COMMIT, None])
def test_every_upgrade_names_the_release_commit(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, commit: str | None
) -> None:
    """ADR-075 addendum 12: every upgrade request, also a repeated one, names the commit of the release the daemon runs;
    a runner outside a release directory sends no such header."""
    monkeypatch.setattr(ws_module, "RELEASE_COMMIT", commit)

    async def body() -> None:
        async with harness.env() as env:
            env.hub.refuse_ws = 1
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert env.hub.ws_commits == [commit, commit]

    run(body)


@pytest.mark.parametrize(
    ("directory", "expected"),
    [
        (f"releases/{COMMIT}", COMMIT),
        (f"checkouts/{COMMIT}", None),
        ("releases/0123456789ab", None),
        (f"releases/{COMMIT.upper()}", None),
        ("releases/next", None),
    ],
)
def test_the_release_commit_is_the_name_of_the_release_directory(
    tmp_path: Path, directory: str, expected: str | None
) -> None:
    """The release layout of `scripts/release/runner_update.py`; also through the link `current` to it."""
    package = tmp_path / directory / "src" / "agent_runner" / "sync"
    package.mkdir(parents=True)
    (package / "ws.py").touch()
    assert ws_module.release_commit(package / "ws.py") == expected
    (tmp_path / "current").symlink_to(tmp_path / directory)
    assert ws_module.release_commit(tmp_path / "current/src/agent_runner/sync/ws.py") == expected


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


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("runner-07.example.org", "runner-07"),
        ("runner-07", "runner-07"),
        ("r\u00e9seau-07.example.net", "r%C3%A9seau-07"),
        ("localhost", None),
        ("localhost.lan", None),
        ("", None),
        (" ", None),
        (None, None),
    ],
)
def test_host_headers(host: str | None, expected: str | None) -> None:
    """ADR-3033: the first label of the host name, percent-encoded; none for an empty one or `localhost`."""
    assert HOST_HEADER == "Agent-Host-Name"
    assert host_headers(host) == ({} if expected is None else {HOST_HEADER: expected})


def test_every_upgrade_names_the_host_name_read_again(harness: Harness) -> None:
    """ADR-3033: every upgrade request carries `Agent-Host-Name` beside the hardware name, read again for each
    connection, so a renamed computer reports its new name with its next connection."""

    async def body() -> None:
        hosts = iter(["runner-07.example.org", "runner-08"])

        async with harness.env(options={"device_name": lambda: "Mac mini M4", "host_name": lambda: next(hosts)}) as env:
            env.hub.refuse_ws = 1
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert env.hub.ws_hosts == ["runner-07", "runner-08"]
            assert env.hub.ws_names == ["Mac%20mini%20M4", "Mac%20mini%20M4"]

    run(body)


@pytest.mark.parametrize("outcome", ["none", "localhost", "error"])
def test_the_upgrade_without_a_host_name(harness: Harness, outcome: str) -> None:
    """No host name, `localhost` or a failure to read it: no header, and the connection goes on; the log names the
    class of a failure, never its text."""

    async def body() -> None:
        def host_name() -> str | None:
            if outcome == "error":
                raise RuntimeError("secret detail")
            return None if outcome == "none" else "localhost"

        async with harness.env(options={"host_name": host_name}) as env:
            env.clock.on_sleep = lambda seconds: env.context.stopping.set() if seconds == HEARTBEAT_S else None
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)
            assert env.hub.ws_hosts == [None]
            log = env.log()
            assert ("runner.sync host_name_failed error=RuntimeError\n" in log) is (outcome == "error")
            assert "secret detail" not in log

    run(body)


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


@pytest.mark.parametrize(("code", "refused"), [(1008, True), (1012, False), (None, False)])
def test_the_streams_hear_whether_the_hub_refused_a_frame(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, code: int | None, refused: bool
) -> None:
    heard: list[bool] = []

    class Ended(ClosingSocket):
        async def __anext__(self) -> str:
            raise ConnectionClosedError(None if code is None else Close(code, ""), None)

        async def send(self, message: str) -> None:
            await asyncio.Event().wait()

    async def body() -> None:
        async with harness.env() as env:

            @asynccontextmanager
            async def connect(url: str, headers: Mapping[str, str]) -> AsyncIterator[ClosingSocket]:
                yield Ended()

            channel = channel_for(env.context)
            monkeypatch.setattr(channel, "detach", lambda *, refused: heard.append(refused))
            env.sync.ws.connect = connect
            env.clock.on_sleep = lambda seconds: env.context.stopping.set()
            await asyncio.wait_for(env.sync.ws.run(env.context.stopping), 20)

    run(body)
    assert heard == [refused]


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
    assert present[-7:] == (*ws_module.RELAY_FEATURES, *ws_module.CENTRAL_FEATURES)
    for absent in (
        {"relay_url": "https://relay.example/relay/v1"},
        {"relay_listen": ("127.0.0.1", 8443)},
        {"relay_url": None, "relay_listen": None},
        {},
    ):
        found = announced(**absent)
        assert not set(ws_module.RELAY_FEATURES) & set(found)
        assert found[-5:] == ws_module.CENTRAL_FEATURES
    assert not set(ws_module.RELAY_FEATURES) & set(ws_module.features(None))


def test_login_ready_resolves_the_login_program_like_the_login_and_the_doctor(tmp_path: Path) -> None:
    host = SimpleNamespace(env={"PATH": str(tmp_path)})
    assert ws_module.login_ready(SimpleNamespace()) is True  # no login settings: nothing to check
    assert ws_module.login_ready(SimpleNamespace(config=SimpleNamespace(login_argv=None))) is True
    assert ws_module.login_ready(SimpleNamespace(config=LOGINS)) is False  # no host environment: no `PATH`
    assert ws_module.login_ready(SimpleNamespace(config=LOGINS, host=host)) is False
    missing = ws_module.features(SimpleNamespace(config=LOGINS, host=host))
    assert missing[-6:] == (ws_module.LOGIN_CLI_MISSING, *ws_module.CENTRAL_FEATURES)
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


PROGRAM_LOGINS = SimpleNamespace(login_argv=None, golden_template=None)
"""A daemon configuration for the second program's login: its command is fixed in the code
(`config.PROGRAM_LOGIN_ARGV`, no device setting), which `installed` points at the test's double."""


def installed(monkeypatch: pytest.MonkeyPatch, program: Path) -> Path:
    """The fixed login command of the second program pointed at `program` (where the installation would put it), for
    the announcement and for the doctor check."""
    from agent_runner import config  # noqa: PLC0415

    argv = (str(program), "-c", 'cli_auth_credentials_store="file"', "login", "--device-auth")
    monkeypatch.setattr(config, "PROGRAM_LOGIN_ARGV", argv)
    return program


def test_login_program_is_announced_only_while_the_programs_login_command_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner decision of 2026-12-14 (#1248): the hub sends `program.login` only to a device that announces
    `login.program`, so the runner announces it only while its login area handles the kind and the second program's
    login command resolves as the login would start it - never on a device where every login would end at once."""
    from agent_runner import config  # noqa: PLC0415

    host = SimpleNamespace(env={"PATH": str(tmp_path)})
    # the real command is the absolute path of the installation, never a name looked up in the daemon's `PATH`
    assert Path(config.PROGRAM_LOGIN_ARGV[0]).is_absolute()
    program = installed(monkeypatch, tmp_path / "program")
    assert ws_module.PROGRAM_LOGIN == "login.program"
    assert ws_module.program_login_ready(SimpleNamespace()) is False  # no daemon configuration: no login runs here
    assert ws_module.program_login_ready(SimpleNamespace(config=None, host=host)) is False
    assert ws_module.program_login_ready(SimpleNamespace(config=PROGRAM_LOGINS, host=host)) is False
    assert ws_module.PROGRAM_LOGIN not in ws_module.features(SimpleNamespace(config=PROGRAM_LOGINS, host=host))
    program.mkdir()  # a directory has the execute bit, but is no program
    assert ws_module.program_login_ready(SimpleNamespace(config=PROGRAM_LOGINS, host=host)) is False
    program.rmdir()
    program.write_text("", encoding="utf-8")  # not executable
    assert ws_module.program_login_ready(SimpleNamespace(config=PROGRAM_LOGINS, host=host)) is False
    program.chmod(0o755)
    assert ws_module.program_login_ready(SimpleNamespace(config=PROGRAM_LOGINS)) is True  # absolute: no PATH
    announced = ws_module.features(SimpleNamespace(config=PROGRAM_LOGINS, host=host))
    assert announced == (*ws_module.FEATURES, ws_module.PROGRAM_LOGIN, *ws_module.CENTRAL_FEATURES)
    # a central executor runs the login itself (`login.program_login`): it announces the feature too
    relay_url = "https://relay.example/relay/v1"
    central = SimpleNamespace(login_argv=None, relay_url=relay_url, relay_listen=("127.0.0.1", 8443))
    assert ws_module.features(SimpleNamespace(config=central, host=host))[-8:] == (
        ws_module.PROGRAM_LOGIN,
        *ws_module.RELAY_FEATURES,
        *ws_module.CENTRAL_FEATURES,
    )


def test_the_central_executor_announces_login_program_once_the_release_installed_its_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#787: the release installs the central executor's pinned Linux build as `host/codex-<sha12>/codex`, linked as
    `host/bin/codex` (`scripts/release/runner_update.py` `install_program`). Without it the Linux host announces no
    `login.program` and the hub sends an organization's `program.login` to no device; with it the host announces the
    feature beside `host.central_executor`."""
    host_tools = tmp_path / "host"
    link = installed(monkeypatch, host_tools / "bin" / "codex")
    host = SimpleNamespace(env={"PATH": str(tmp_path / "bin")})  # the daemon's PATH holds no codex: never looked up
    context = SimpleNamespace(config=SimpleNamespace(**vars(PROGRAM_LOGINS), container_host=True), host=host)
    assert ws_module.program_login_ready(context) is False  # no pinned build installed yet
    announced = ws_module.features(context)
    assert ws_module.CENTRAL_HOST in announced
    assert ws_module.PROGRAM_LOGIN not in announced
    build = host_tools / "codex-94eb707605ec" / "codex"
    build.parent.mkdir(parents=True)
    executable(build)
    link.parent.mkdir()
    link.symlink_to(build)
    assert ws_module.program_login_ready(context) is True
    announced = ws_module.features(context)
    assert ws_module.PROGRAM_LOGIN in announced
    assert ws_module.CENTRAL_HOST in announced


def test_login_program_needs_the_login_areas_handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_runner.login import requests as login_requests  # noqa: PLC0415

    installed(monkeypatch, executable(tmp_path / "program"))
    context = SimpleNamespace(config=PROGRAM_LOGINS)
    assert ws_module.program_login_ready(context) is True
    handlers = {kind: handler for kind, handler in login_requests.HANDLERS.items() if kind != "program.login"}
    monkeypatch.setattr(login_requests, "HANDLERS", handlers)
    assert ws_module.program_login_ready(context) is False


def test_the_announcement_and_the_doctor_check_agree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One lookup (`login.relay.resolved`) for the feature `login.program` and the doctor check `program_login_cli`:
    for every state of the program the device announces the feature exactly when the check finds the program."""
    from agent_runner.doctor import checks  # noqa: PLC0415
    from agent_runner.vm import golden as golden_module  # noqa: PLC0415

    pin = str(golden_module.load_source().versions["codex"])
    program = installed(monkeypatch, tmp_path / "program")
    path = str(tmp_path)
    host = SimpleNamespace(env={"PATH": path})
    home = tmp_path / "home"
    (home / "ms-playwright").mkdir(parents=True)  # a device of the legacy path: its login browser exists
    config = SimpleNamespace(**vars(PROGRAM_LOGINS), home=home)

    def agree(expected: bool) -> None:
        found = checks.check_program_login_cli(config, path, 5.0)  # type: ignore[arg-type]
        assert ws_module.program_login_ready(SimpleNamespace(config=config, host=host)) is expected
        assert (found.result == checks.OK) is expected, found

    from agent_runner.login import relay  # noqa: PLC0415

    assert relay.resolved(None, path) is None  # no command: nothing to start
    assert relay.resolved((), path) is None
    agree(False)  # missing
    program.mkdir()  # a directory
    agree(False)
    program.rmdir()
    program.write_text(f"#!/bin/sh\necho 'codex-cli {pin}'\n", encoding="utf-8")  # not executable
    agree(False)
    program.chmod(0o755)
    agree(True)
    # a stripped device (no login browser) without the program: the doctor does not fail, and nothing is announced
    program.unlink()
    (home / "ms-playwright").rmdir()
    found = checks.check_program_login_cli(config, path, 5.0)  # type: ignore[arg-type]
    assert (found.result, found.detail) == (checks.OK, "stripped")
    assert ws_module.program_login_ready(SimpleNamespace(config=config, host=host)) is False


def test_login_program_is_announced_only_where_the_first_programs_login_is_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision A of the ADR-1027 amendment: the second program's login takes the first program's paths only, so a
    device that offers no subscription login of the first program (`login_ready` false: it announces
    `login.cli_missing`, as a stripped device does) announces no `login.program` either, even with the program there."""
    installed(monkeypatch, executable(tmp_path / "program"))
    bins = tmp_path / "bin"
    bins.mkdir()
    host = SimpleNamespace(env={"PATH": str(bins)})
    config = SimpleNamespace(**{**vars(PROGRAM_LOGINS), "login_argv": ("claude", "setup-token")})
    context = SimpleNamespace(config=config, host=host)
    assert ws_module.login_ready(context) is False
    assert ws_module.program_login_ready(context) is False
    announced = ws_module.features(context)
    assert ws_module.LOGIN_CLI_MISSING in announced
    assert ws_module.PROGRAM_LOGIN not in announced
    executable(bins / "claude")
    assert ws_module.program_login_ready(context) is True
    announced = ws_module.features(context)
    assert set(ws_module.LOGIN_FEATURES) <= set(announced)
    assert ws_module.PROGRAM_LOGIN in announced


def test_a_device_announces_the_program_login_once_its_command_is_installed(
    harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-checked after every heartbeat: once the second program's login command is there, the session ends and the new
    connection announces `login.program`."""
    installed(monkeypatch, tmp_path / "program")

    async def body() -> None:
        async with harness.env() as env:
            env.context.config = SimpleNamespace(**vars(PROGRAM_LOGINS))
            env.clock.real[HEARTBEAT_S] = 0.05
            task = asyncio.ensure_future(env.sync.ws.run(env.context.stopping))
            await until(lambda: len(env.hub.frames) >= 2)
            assert ws_module.PROGRAM_LOGIN not in (env.hub.ws_features[0] or "").split(",")
            executable(tmp_path / "program")
            await until(lambda: len(env.hub.ws_features) == 2)
            assert ws_module.PROGRAM_LOGIN in (env.hub.ws_features[1] or "").split(",")
            env.context.stopping.set()
            await asyncio.wait_for(task, 10)

    run(body)


def test_default_heartbeat_frame(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            frame = await env.sync.ws.heartbeat_frame()
            env.hub.check("ws/device/heartbeat.json", frame)
            assert frame["sessions"] == []
            assert frame["vms"] == []

    run(body)


def _receipt(
    build: object, *, version: str = "v1", lima_name: str = "golden-v1", gate: object = "same"
) -> dict[str, object]:
    """A receipt whose gate record (`atk_passed`) is by default the attested programs themselves (all passed)."""
    if isinstance(build, dict) and gate == "same":
        build = {**build, golden.ATK_PASSED: dict(build)}
    elif isinstance(build, dict):
        build = {**build, golden.ATK_PASSED: gate}
    return {"version": version, "lima_name": lima_name, "build": build}


def test_a_program_is_announced_only_when_the_receipt_says_its_gate_passed_for_exactly_its_pins() -> None:
    """ADR-021, E-76: the passed attack-suite gate is a fact of the release (the build's `atk_passed`), not a choice."""
    source = golden.load_source()
    ready = records.GoldenRef(version="v1", lima_name="golden-v1")
    both = {runtime.attestation: golden.attestation(runtime, source.versions) for runtime in golden.RUNTIMES}
    assert ws_module.attested_runtimes(_receipt(both, gate={}), ready, source) == ()
    assert ws_module.attested_runtimes({"version": "v1", "lima_name": "golden-v1", "build": both}, ready, source) == ()
    for gate in ("passed", ["codex_app_server"], {"codex_app_server": True}, None):
        assert ws_module.attested_runtimes(_receipt(both, gate=gate), ready, source) == ()
    stale = {"codex_app_server": {**both["codex_app_server"], "capability": "codex-app-server-0.0.1"}}  # type: ignore[dict-item]
    assert ws_module.attested_runtimes(_receipt(both, gate=stale), ready, source) == ()
    only_codex = {"codex_app_server": both["codex_app_server"]}
    assert ws_module.attested_runtimes(_receipt(both, gate=only_codex), ready, source) == (ws_module.CODEX_APP_SERVER,)
    # the gate alone announces nothing: the program must be attested by the build as well
    assert ws_module.attested_runtimes(_receipt({}, gate=both), ready, source) == ()


def test_the_receipt_of_a_build_with_the_releases_record_announces_only_the_accepted_program() -> None:
    """Today's record (`images/atk-gate.json`, ADR-1911): passed for the second program's pin, not for the third -
    this release's build announces `agent.codex-app-server` alone."""
    source = golden.load_source()
    ready = records.GoldenRef(version="v1", lima_name="golden-v1")
    build: dict[str, Any] = {}
    gate: dict[str, Any] = {}
    for runtime in golden.RUNTIMES:
        build[runtime.attestation] = golden.attestation(runtime, source.versions)
        passed = golden.gate_passed(runtime, source)
        if passed is not None:
            gate[runtime.attestation] = passed
    assert ws_module.attested_runtimes(_receipt(build, gate=gate), ready, source) == (ws_module.CODEX_APP_SERVER,)


def test_both_further_programs_are_announced_only_from_their_exact_attestation() -> None:
    """ADR-1027: `agent.codex-app-server` and `agent.antigravity-cli` come from the attested golden receipt only, each
    for the checkout's current pins; an announcement, never a choice of the device."""
    source = golden.load_source()
    ready = records.GoldenRef(version="v1", lima_name="golden-v1")
    both = {runtime.attestation: golden.attestation(runtime, source.versions) for runtime in golden.RUNTIMES}
    assert ws_module.attested_runtimes(_receipt(both), ready, source) == (
        ws_module.CODEX_APP_SERVER,
        ws_module.ANTIGRAVITY_CLI,
    )
    only_third = {"antigravity_cli": both["antigravity_cli"]}
    assert ws_module.attested_runtimes(_receipt(only_third), ready, source) == (ws_module.ANTIGRAVITY_CLI,)
    stale = {"antigravity_cli": {**both["antigravity_cli"], "capability": "antigravity-cli-0.0.1"}}  # type: ignore[dict-item]
    assert ws_module.attested_runtimes(_receipt(stale), ready, source) == ()
    assert ws_module.attested_runtimes(_receipt(both, version="v2"), ready, source) == ()
    assert ws_module.attested_runtimes(_receipt(both, lima_name="other"), ready, source) == ()
    assert ws_module.attested_runtimes(_receipt([both]), ready, source) == ()
    assert ws_module.attested_runtimes([both], ready, source) == ()
    assert ws_module.RUNTIME_FEATURES == {
        "codex_app_server": "agent.codex-app-server",
        "antigravity_cli": "agent.antigravity-cli",
    }


def test_a_checkout_without_the_pins_of_a_program_announces_nothing_for_it() -> None:
    source = golden.load_source()
    unpinned = SimpleNamespace(versions={key: value for key, value in source.versions.items() if key != "agy"})
    ready = records.GoldenRef(version="v1", lima_name="golden-v1")
    assert ws_module.attested_runtimes(_receipt({}), ready, cast(Any, unpinned)) == ()
    codex_only = {"codex_app_server": golden.attestation(golden.RUNTIMES[0], source.versions)}
    assert ws_module.attested_runtimes(_receipt(codex_only), ready, cast(Any, unpinned)) == (
        ws_module.CODEX_APP_SERVER,
    )
