"""U-RUN-relay (05-runner.md section 10.2a): the daemon task `model_relay` - only with `RELAY_URL` and `RELAY_LISTEN`,
it starts the relay's server once the session service and the sync runtime exist, reads the central secrets and runs
a pass on every new desired state and every `PASS_S`, writes the reports in between, logs a failing step and goes on,
and stops the server with the daemon."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.model import gateways, operator
from agent_runner.relay import loop, server, tasks
from agent_runner.sync import runtime as sync_runtime


class Host:
    def __init__(self, context: Any, rounds: int) -> None:
        self.context, self.rounds = context, rounds

    async def sleep(self, _seconds: float) -> None:
        self.rounds -= 1
        if self.rounds <= 0:
            self.context.stopping.set()


def context(relay: bool = True) -> Any:
    found = SimpleNamespace(
        config=SimpleNamespace(
            relay_url="http://127.0.0.1:1/relay/v1" if relay else None,
            relay_listen=("127.0.0.1", 0) if relay else None,
            openrouter_key_file=None,
            platform_root_key="A" * 43,
        ),
        stopping=asyncio.Event(),
        log=io.StringIO(),
        identity=SimpleNamespace(
            device=SimpleNamespace(device_id="exec", kind="platform"),
            keys=SimpleNamespace(kem_key=X25519PrivateKey.generate),
        ),
    )
    return found


def test_an_installation_without_the_relay_runs_nothing() -> None:
    found = context(relay=False)
    assert not tasks.configured(found)
    asyncio.run(tasks.run(found))
    assert found.log.getvalue() == ""
    assert not tasks.configured(SimpleNamespace())


def test_the_task_serves_and_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    found.host = Host(found, 3)
    clock = [0.0]
    desired: dict[str, Any] = {"central": {"relay": {"sessions": []}}}
    env = SimpleNamespace(desired=desired, clock=lambda: clock[0], outbox=SimpleNamespace(enqueue=None))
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
    monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=env))
    monkeypatch.setattr(sync_runtime, "runtime", lambda _context: SimpleNamespace(client=object()))
    stopped: list[bool] = []
    original = server.Server.stop

    def stop(self: server.Server) -> None:
        stopped.append(True)
        original(self)

    monkeypatch.setattr(server.Server, "stop", stop)

    async def main() -> None:
        original_sleep = found.host.sleep

        async def sleep(seconds: float) -> None:
            await original_sleep(seconds)
            # the second round sees a new desired state, the third the same one again within PASS_S
            if found.host.rounds == 2:
                env.desired = {"central": {}}

        found.host.sleep = sleep
        await tasks.run(found)

    asyncio.run(main())
    # the failed pass of the new state is tried again in the next round; a fourth round would only flush
    assert passes == [desired, {"central": {}}, {"central": {}}]
    assert flushes == []
    assert stopped == [True]
    text = found.log.getvalue()
    assert "runner.relay relay_listening port=" in text
    assert "runner.relay relay_pass_failed error=RuntimeError" in text
    assert isinstance(getattr(found, tasks.ATTRIBUTE), loop.Relay)


def test_between_passes_the_reports_are_written(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    found.host = Host(found, 2)
    env = SimpleNamespace(desired={}, clock=lambda: 0.0, outbox=SimpleNamespace(enqueue=None))
    calls: list[str] = []

    async def run_pass(self: loop.Relay, seen: Any) -> None:
        calls.append("pass")

    async def flush(self: loop.Relay) -> None:
        calls.append("flush")

    monkeypatch.setattr(loop.Relay, "run_pass", run_pass)
    monkeypatch.setattr(loop.Relay, "flush", flush)
    monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=env))
    monkeypatch.setattr(sync_runtime, "runtime", lambda _context: SimpleNamespace(client=object()))
    asyncio.run(tasks.run(found))
    assert calls == ["pass", "flush"]


def test_the_task_waits_for_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    found.host = Host(found, 1)
    monkeypatch.setattr(gateways, "running_service", lambda _context: None)
    monkeypatch.setattr(sync_runtime, "runtime", lambda _context: None)
    asyncio.run(tasks.run(found))
    assert found.log.getvalue() == ""


def test_the_pool_grant_of_the_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    monkeypatch.setattr(operator, "pool_for", lambda _context: None)
    assert not tasks._pool_allowed(found, "org")
    pool = SimpleNamespace(allows=lambda org: org == "org")
    monkeypatch.setattr(operator, "pool_for", lambda _context: pool)
    assert tasks._pool_allowed(found, "org")
    assert not tasks._pool_allowed(found, "other")


def test_the_central_secrets_of_an_installation() -> None:
    assert tasks.central_secrets(context(relay=False)) is None
    unenrolled = context()
    unenrolled.identity = None
    assert tasks.central_secrets(unenrolled) is None
    found = context()
    held = tasks.central_secrets(found)
    assert held is not None
    assert held.device == "exec"
    assert tasks.central_secrets(found) is held


def test_a_failing_secrets_step_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()

    class Hub:
        async def request(self, method: str, target: str, body: Any = None) -> Any:
            raise OSError("hub")

    asyncio.run(tasks._secrets(found, Hub()))
    assert "runner.relay central_secrets_failed error=OSError" in found.log.getvalue()


def test_the_secrets_step_writes_the_pool_through_the_subscription_store(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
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

    monkeypatch.setattr(tasks.subscriptions, "store_login", store_login)
    monkeypatch.setattr(tasks.secrets.CentralSecrets, "import_pool", import_pool)
    asyncio.run(tasks._secrets(found, Hub()))
    assert stored == [("owner", "record", None)]


def test_the_task_is_registered() -> None:
    assert [spec.name for spec in tasks.TASKS] == ["model_relay"]
