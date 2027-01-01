"""U-RUN-relay (05-runner.md section 10.2a): the daemon task `model_relay` - only on a central executor: `RELAY_URL`
and `RELAY_LISTEN`, and the role of `agent_runner.central.role` (a central certificate of the desired state that
verifies under the root key names this device, and the platform log it verified certifies it with exactly its own
keys; a plain runner with the two settings never listens, opens no secret and issues no DFX key). It starts the
relay's server once the session service and the sync runtime exist, reads the central secrets and runs a pass on every
new desired state and every `PASS_S`, writes the reports in between, logs a failing step and goes on, serves nothing
once no certificate names it any more, and stops the server with the daemon. The role is checked against a verified
platform log (`tests/platform/runner/central/kit.py`)."""

from __future__ import annotations

import asyncio
import http.client
import io
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.credentials import subscriptions
from agent_runner.model import gateways, operator
from agent_runner.orgs.book import book_for
from agent_runner.relay import loop, runs, secrets, server, tasks
from agent_runner.sync import runtime as sync_runtime

from ..central.kit import DEVICE, OTHER, Env, central, certificate, pid, reverify, world_with_other
from ..credentials.kit import kit_env

URL = "http://127.0.0.1:1/relay/v1"


class Host:
    def __init__(self, context: Any, rounds: int) -> None:
        self.context, self.rounds = context, rounds

    async def sleep(self, _seconds: float) -> None:
        self.rounds -= 1
        if self.rounds <= 0:
            self.context.stopping.set()


def context(relay: bool = True) -> Any:
    """An installation without a verified platform log (for the steps that never ask the role)."""
    return SimpleNamespace(
        config=SimpleNamespace(
            relay_url=URL if relay else None,
            relay_listen=("127.0.0.1", 0) if relay else None,
            openrouter_key_file=None,
        ),
        stopping=asyncio.Event(),
        log=io.StringIO(),
        identity=SimpleNamespace(
            device=SimpleNamespace(device_id=pid(DEVICE), kind="platform"),
            keys=SimpleNamespace(kem_key=X25519PrivateKey.generate),
        ),
    )


def relay_ready(env: Env, rounds: int = 0, *, relay: bool = True) -> Any:
    """The kit's installation (enrolled, its platform log verified) with the relay's settings."""
    found = env.context
    found.config.relay_url = URL if relay else None
    found.config.relay_listen = ("127.0.0.1", 0) if relay else None
    found.config.openrouter_key_file = None
    if rounds:
        found.host = Host(found, rounds)
    return found


def in_world(store_dsn: str, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(store_dsn, world_with_other()) as env:
            await body(env)

    asyncio.run(main())


def serving(monkeypatch: pytest.MonkeyPatch, env: Any) -> None:
    monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=env))
    monkeypatch.setattr(sync_runtime, "runtime", lambda _context: SimpleNamespace(client=object()))


def test_an_installation_without_the_relay_runs_nothing() -> None:
    found = context(relay=False)
    assert not tasks.configured(found)
    asyncio.run(tasks.run(found))
    assert found.log.getvalue() == ""
    assert not tasks.configured(SimpleNamespace())


def test_only_a_central_certificate_this_device_confirms_names_the_executor(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found = relay_ready(env)
        assert tasks.executor_named(found, central(env, DEVICE))
        assert tasks.executor_named(found, central(env, OTHER, DEVICE))
        assert not tasks.executor_named(found, None)
        assert not tasks.executor_named(found, {})
        assert not tasks.executor_named(found, {"central": []})
        assert not tasks.executor_named(found, {"central": {"certificates": "x"}})
        assert not tasks.executor_named(found, central(env, OTHER))  # another device's certificate
        # the hub's word alone: not the root's signature
        assert not tasks.executor_named(found, {"central": {"certificates": [certificate(env, DEVICE, root="alice")]}})
        # a certificate from before the device's certification in the verified platform log
        certified = book_for(found).platform_state.devices[pid(DEVICE)]  # type: ignore[union-attr]
        early = certificate(env, DEVICE, seq=certified - 1)
        assert not tasks.executor_named(found, {"central": {"certificates": [early]}})
        broken = central(env, DEVICE)
        broken["central"]["certificates"] = [{"cert": {}, "sig": "x"}, *broken["central"]["certificates"]]
        assert tasks.executor_named(found, broken)  # an item out of form is skipped
        found.config.central_executor = False  # a setting names no role: only the root's certificate does
        assert tasks.executor_named(found, central(env, DEVICE))
        found.config.relay_url = None  # without the relay's settings the installation runs no relay
        assert not tasks.executor_named(found, central(env, DEVICE))
        found.config.relay_url = URL
        # a decertified device loses the role at once, whatever certificate the hub still sends
        env.world.platform.add("device_decertify", device=pid(DEVICE))
        reverify(env)
        assert not tasks.executor_named(found, central(env, DEVICE))

    in_world(store_dsn, body)


def test_a_runner_with_the_settings_but_no_certificate_never_listens(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        found = relay_ready(env, 2)
        service = SimpleNamespace(desired=central(env, OTHER, relay={"sessions": []}), clock=lambda: 0.0)
        serving(monkeypatch, service)
        started: list[bool] = []
        monkeypatch.setattr(server.Server, "start", lambda self: started.append(True))
        await tasks.run(found)
        assert started == []
        assert "relay_listening" not in found.log.getvalue()
        assert tasks.central_secrets(found) is None
        assert getattr(found, tasks.ATTRIBUTE, None) is None

    in_world(store_dsn, body)


def test_the_task_serves_and_passes(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        found = relay_ready(env, 4)
        clock = [0.0]
        desired = central(env, DEVICE, relay={"sessions": []})
        service = SimpleNamespace(desired=desired, clock=lambda: clock[0], outbox=SimpleNamespace(enqueue=None))
        passes: list[Any] = []
        flushes: list[int] = []

        async def run_pass(self: loop.Relay, seen: Any) -> None:
            passes.append(seen)
            if len(passes) == 2:
                raise RuntimeError("pass")

        async def flush(self: loop.Relay) -> None:
            flushes.append(1)

        monkeypatch.setattr(loop.Relay, "run_pass", run_pass)
        monkeypatch.setattr(loop.Relay, "flush", flush)
        monkeypatch.setattr(secrets, "refresh", _no_refresh)
        serving(monkeypatch, service)
        stopped = _stops(monkeypatch)
        second = central(env, DEVICE)
        unloaded: list[bool] = []
        original_sleep = found.host.sleep

        async def sleep(seconds: float) -> None:
            await original_sleep(seconds)
            # the second round sees a new desired state, the third the same one again within PASS_S, the fourth one
            # without a certificate of this device: nothing is served any more
            if found.host.rounds == 3:
                service.desired = second
            if found.host.rounds == 1:
                relay = getattr(found, tasks.ATTRIBUTE)
                monkeypatch.setattr(relay.book, "unload", lambda: unloaded.append(True))
                relay.run_entries = ({b"digest": ("grant", "run:1")}, {})
                service.desired = {"central": {}}

        found.host.sleep = sleep
        await tasks.run(found)
        # the failed pass of the new state is tried again in the next round
        assert passes == [desired, second, second]
        assert flushes == []
        assert stopped == ["server", "runs"]  # what the runs used is counted once no request comes any more
        assert unloaded == [True]
        text = found.log.getvalue()
        assert "runner.relay central_executor named=true" in text
        assert "runner.relay central_executor named=false" in text
        assert "runner.relay relay_listening port=" in text
        assert "runner.relay relay_pass_failed error=RuntimeError" in text
        relay = getattr(found, tasks.ATTRIBUTE)
        assert isinstance(relay, loop.Relay)
        assert relay.run_entries == ({}, {})  # a certificate that comes back brings no run of before with it

    in_world(store_dsn, body)


def test_a_token_gets_no_final_answer_before_the_first_whole_pass(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The running task over its real socket: `503` while the first pass waits for the hub, after a failed first pass
    and while no certificate names the device, also right after one names it again; `401` after each pass that loaded
    the book."""

    async def body(env: Env) -> None:
        found = relay_ready(env, 5)
        named = central(env, DEVICE, relay={"sessions": []})
        service = SimpleNamespace(desired=named, clock=lambda: 0.0, outbox=SimpleNamespace(enqueue=None))
        ports: list[int] = []
        seen: list[tuple[str, int]] = []
        passes: list[int] = []
        original_start = server.Server.start

        def start(self: server.Server) -> None:
            ports.append(self.port)
            original_start(self)

        def ask(when: str) -> None:
            connection = http.client.HTTPConnection("127.0.0.1", ports[0], timeout=10)
            bearer = {"Authorization": "Bearer " + "A" * 43}
            connection.request("POST", "/relay/v1/anthropic-messages/v1/messages", body=b"{}", headers=bearer)
            seen.append((when, connection.getresponse().status))
            connection.close()

        async def refresh(_held: Any, _hub: Any) -> None:
            ask("waiting")

        async def run_pass(self: loop.Relay, _desired: Any) -> None:
            passes.append(1)
            if len(passes) == 1:
                raise RuntimeError("pass")
            self.book.replace({}, {})

        async def no_withdrawal(self: loop.Relay, _desired: Any) -> None:
            return None

        monkeypatch.setattr(server.Server, "start", start)
        monkeypatch.setattr(loop.Relay, "run_pass", run_pass)
        monkeypatch.setattr(loop.Relay, "withdraw", no_withdrawal)
        monkeypatch.setattr(secrets, "refresh", refresh)
        _stops(monkeypatch)
        serving(monkeypatch, service)
        original_sleep = found.host.sleep
        # after the rounds: a failed pass, a whole one, no certificate, the same state as before with a whole pass
        states = [named, {"central": {}}, named, {"central": {}}]

        async def sleep(seconds: float) -> None:
            ask("after")
            if states:
                service.desired = states.pop(0)
            await original_sleep(seconds)

        found.host.sleep = sleep
        await tasks.run(found)
        assert seen == [
            ("waiting", 503),
            ("after", 503),  # the first pass failed
            ("waiting", 503),
            ("after", 401),
            ("after", 503),  # no certificate names the device
            ("waiting", 503),  # named again
            ("after", 401),
            ("after", 503),
        ]

    in_world(store_dsn, body)


async def _no_refresh(held: Any, hub: Any) -> None:
    return None


def _stops(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The order in which the server and the runs' count end with the task."""
    stopped: list[str] = []
    original = server.Server.stop

    def stop(self: server.Server) -> None:
        stopped.append("server")
        original(self)

    async def close(self: runs.Runs) -> None:
        stopped.append("runs")

    monkeypatch.setattr(server.Server, "stop", stop)
    monkeypatch.setattr(runs.Runs, "close", close, raising=False)
    return stopped


def test_a_hub_that_hangs_delays_no_withdrawal(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The request for the central secrets may wait for the hub for a minute: what the desired state withdraws from a
    run has left the relay's book before, and its grant the store."""

    async def body(env: Env) -> None:
        found = relay_ready(env, 2)
        service = SimpleNamespace(
            desired=central(env, DEVICE, relay={"sessions": [], "runs": []}),
            clock=lambda: 0.0,
            outbox=SimpleNamespace(enqueue=None),
        )
        seen: list[Any] = []

        async def refresh(_held: Any, _hub: Any) -> None:
            seen.append(getattr(found, tasks.ATTRIBUTE).book.sessions())

        async def end_withdrawn(self: runs.Runs, _now: Any) -> None:
            seen.append("stored")

        async def run_pass(self: loop.Relay, _desired: Any) -> None:
            entries: Any = ({b"digest": ("grant", "run:1")}, {"run:1": object()})
            self.run_entries = entries
            self.book.amend(runs.KEY, *entries)

        monkeypatch.setattr(loop.Relay, "run_pass", run_pass)
        monkeypatch.setattr(runs.Runs, "end_withdrawn", end_withdrawn, raising=False)
        monkeypatch.setattr(secrets, "refresh", refresh)
        serving(monkeypatch, service)
        original_sleep = found.host.sleep

        async def sleep(seconds: float) -> None:
            await original_sleep(seconds)
            assert getattr(found, tasks.ATTRIBUTE).book.sessions() == ["run:1"]
            service.desired = central(env, DEVICE, relay={"sessions": [], "runs": []})

        found.host.sleep = sleep
        await tasks.run(found)
        assert seen == ["stored", [], "stored", []]

    in_world(store_dsn, body)


def test_between_passes_the_reports_are_written(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        found = relay_ready(env, 2)
        service = SimpleNamespace(desired=central(env, DEVICE), clock=lambda: 0.0, outbox=SimpleNamespace(enqueue=None))
        calls: list[str] = []

        async def run_pass(self: loop.Relay, seen: Any) -> None:
            calls.append("pass")

        async def flush(self: loop.Relay) -> None:
            calls.append("flush")

        monkeypatch.setattr(loop.Relay, "run_pass", run_pass)
        monkeypatch.setattr(loop.Relay, "flush", flush)
        monkeypatch.setattr(secrets, "refresh", _no_refresh)
        serving(monkeypatch, service)
        await tasks.run(found)
        assert calls == ["pass", "flush"]

    in_world(store_dsn, body)


def test_the_task_waits_for_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    found.host = Host(found, 1)
    monkeypatch.setattr(gateways, "running_service", lambda _context: None)
    monkeypatch.setattr(sync_runtime, "runtime", lambda _context: None)
    asyncio.run(tasks.run(found))
    assert found.log.getvalue() == ""


def test_the_pool_rule_of_a_real_executor_without_a_pool(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2, defect 1: a central executor has no pool of its own (`operator.pool_for` is None).
    The relay built by `tasks.build` still applies the runner's rule of a sealed `use.pool` from the verified platform
    log - the organization granted the operator's subscriptions and the record's owner holding the role `operator` -
    and refuses everything else."""
    from agent_runner.crypto.log import vectors as v  # noqa: PLC0415

    from ..credentials.kit import ALICE, BOB  # noqa: PLC0415

    granted, other = "01a269d0-0000-7000-8000-0000000000f1", "01a269d0-0000-7000-8000-0000000000f2"

    async def body(env: Env) -> None:
        found = relay_ready(env)
        assert operator.pool_for(found) is None
        env.world.platform.add("user_certify", user=pid("alice"), pub=v.pub("alice"))
        env.world.platform.add("role_grant", subject=pid("alice"), role="operator")
        env.world.platform.add("org_operator_subscriptions", org=granted, granted=True)
        env.world.platform.add("org_operator_subscriptions", org=other, granted=False)
        reverify(env)
        service = SimpleNamespace(desired=central(env, DEVICE), clock=lambda: 0.0, outbox=SimpleNamespace(enqueue=None))
        serving(monkeypatch, service)
        built = tasks.build(found, service, object())
        service.desired = central(env, DEVICE)  # what the hub takes is asked of the state held now
        assert built.runs is not None
        assert built.state() is service.desired
        assert built.runs.newest() is service.desired
        sealed = built.resolver.sealed  # type: ignore[attr-defined]
        pool = {"pool": True, "orgs": []}
        assert sealed(ALICE, pool, granted)
        assert not sealed(ALICE, pool, other)  # the platform log does not grant the organization the pool
        assert not sealed(BOB, pool, granted)  # the record's owner holds no role `operator`
        assert sealed(BOB, {"pool": False, "orgs": [other]}, other)  # a use that names the organization
        assert not sealed(ALICE, "x", granted)

    in_world(store_dsn, body)


def test_the_central_secrets_of_an_installation(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        service = SimpleNamespace(desired=central(env, DEVICE))
        serving(monkeypatch, service)
        assert tasks.central_secrets(context(relay=False)) is None
        found = relay_ready(env)
        held = tasks.central_secrets(found)
        assert held is not None
        assert held.device == pid(DEVICE)
        assert tasks.central_secrets(found) is held
        service.desired = central(env, OTHER)  # no certificate names the device any more: no secret is handed out
        assert tasks.central_secrets(found) is None
        service.desired = {}
        assert tasks.central_secrets(found) is None
        monkeypatch.setattr(gateways, "running_service", lambda _context: None)  # before the first reconcile
        assert tasks.central_secrets(found) is None

    in_world(store_dsn, body)


def test_a_failing_secrets_step_is_logged(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        found = relay_ready(env)
        serving(monkeypatch, SimpleNamespace(desired=central(env, DEVICE)))

        class Hub:
            async def request(self, method: str, target: str, body: Any = None) -> Any:
                raise OSError("hub")

        await tasks._secrets(found, Hub())
        assert "runner.relay central_secrets_failed error=OSError" in found.log.getvalue()

    in_world(store_dsn, body)


def test_the_secrets_step_without_a_certificate_does_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env) -> None:
        found = relay_ready(env)
        serving(monkeypatch, SimpleNamespace(desired=central(env, OTHER)))

        class Hub:
            async def request(self, method: str, target: str, body: Any = None) -> Any:
                raise AssertionError("no request without a certificate")

        await tasks._secrets(found, Hub())
        assert "runner.relay" not in found.log.getvalue()

    in_world(store_dsn, body)


def test_the_secrets_step_writes_the_pool_through_the_subscription_store(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        found = relay_ready(env)
        serving(monkeypatch, SimpleNamespace(desired=central(env, DEVICE)))
        stored: list[tuple[Any, ...]] = []

        async def store_login(context: Any, owner: str, record: str, fields: Any, request: Any) -> int:
            stored.append((owner, record, request))
            return 1

        async def import_pool(self: Any, store: Any) -> int:
            await store("owner", "record", {})
            return 1

        class Hub:
            async def request(self, method: str, target: str, body: Any = None) -> Any:
                return {"secrets": []}

        monkeypatch.setattr(subscriptions, "store_login", store_login)
        monkeypatch.setattr(secrets.CentralSecrets, "import_pool", import_pool)
        await tasks._secrets(found, Hub())
        assert stored == [("owner", "record", None)]

    in_world(store_dsn, body)


def test_the_task_is_registered() -> None:
    assert [spec.name for spec in tasks.TASKS] == ["model_relay"]
