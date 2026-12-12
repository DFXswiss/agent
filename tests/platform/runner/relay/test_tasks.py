"""U-RUN-relay (05-runner.md section 10.2a): the daemon task `model_relay` - only on a central executor: `RELAY_URL`
and `RELAY_LISTEN`, enrolled, and named in a central certificate of the desired state that verifies under the platform
root key (a plain runner with the two settings never listens, opens no secret and issues no DFX key). It starts the
relay's server once the session service and the sync runtime exist, reads the central secrets and runs a pass on every
new desired state and every `PASS_S`, writes the reports in between, logs a failing step and goes on, serves nothing
once no certificate names it any more, and stops the server with the daemon."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.credentials import subscriptions
from agent_runner.crypto import central as central_crypto
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.model import gateways, operator
from agent_runner.relay import loop, secrets, server, tasks
from agent_runner.sync import runtime as sync_runtime

ROOT = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
OTHER_ROOT = Ed25519PrivateKey.from_private_bytes(bytes(range(1, 33)))
EXECUTOR = "01a269d0-0000-7000-8000-000000000004"
OTHER = "01a269d0-0000-7000-8000-000000000009"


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
            platform_root_key=b64u_encode(ROOT.public_key().public_bytes_raw()),
        ),
        stopping=asyncio.Event(),
        log=io.StringIO(),
        identity=SimpleNamespace(
            device=SimpleNamespace(device_id=EXECUTOR, kind="platform"),
            keys=SimpleNamespace(kem_key=X25519PrivateKey.generate),
        ),
    )
    return found


def named(state: dict[str, Any] | None = None, *, device: str = EXECUTOR, root: Any = ROOT) -> dict[str, Any]:
    """`state` with a central certificate of `device` signed by `root` (the hub sends the valid ones)."""
    found = dict(state or {})
    section = dict(found.get("central") or {})
    section["certificates"] = [central_crypto.make_certificate(root, device=device, seq=1)]
    found["central"] = section
    return found


def serving(monkeypatch: pytest.MonkeyPatch, env: Any) -> None:
    monkeypatch.setattr(gateways, "running_service", lambda _context: SimpleNamespace(env=env))
    monkeypatch.setattr(sync_runtime, "runtime", lambda _context: SimpleNamespace(client=object()))


def test_an_installation_without_the_relay_runs_nothing() -> None:
    found = context(relay=False)
    assert not tasks.configured(found)
    asyncio.run(tasks.run(found))
    assert found.log.getvalue() == ""
    assert not tasks.configured(SimpleNamespace())


def test_only_a_central_certificate_that_verifies_names_the_executor() -> None:
    found = context()
    assert tasks.executor_named(found, named())
    assert not tasks.executor_named(found, None)
    assert not tasks.executor_named(found, {})
    assert not tasks.executor_named(found, {"central": []})
    assert not tasks.executor_named(found, {"central": {"certificates": "x"}})
    assert not tasks.executor_named(found, named(device=OTHER))  # another device's certificate
    assert not tasks.executor_named(found, named(root=OTHER_ROOT))  # the hub's word alone: not the root's signature
    broken = named()
    broken["central"]["certificates"] = [{"cert": {}, "sig": "x"}, *named()["central"]["certificates"]]
    assert tasks.executor_named(found, broken)  # an item out of form is skipped
    assert not tasks.executor_named(context(relay=False), named())
    unenrolled = context()
    unenrolled.identity = None
    assert not tasks.executor_named(unenrolled, named())
    with_a_setting = context()
    with_a_setting.config.central_executor = False  # a setting names no role: only the root's certificate does
    assert tasks.executor_named(with_a_setting, named())


def test_a_runner_with_the_settings_but_no_certificate_never_listens(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    found.host = Host(found, 2)
    env = SimpleNamespace(desired={"central": {"relay": {"sessions": []}}}, clock=lambda: 0.0)
    serving(monkeypatch, env)
    started: list[bool] = []
    monkeypatch.setattr(server.Server, "start", lambda self: started.append(True))
    asyncio.run(tasks.run(found))
    assert started == []
    assert "relay_listening" not in found.log.getvalue()
    assert tasks.central_secrets(found) is None
    assert getattr(found, tasks.ATTRIBUTE, None) is None


def test_the_task_serves_and_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    found.host = Host(found, 4)
    clock = [0.0]
    desired: dict[str, Any] = named({"central": {"relay": {"sessions": []}}})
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
    serving(monkeypatch, env)
    stopped: list[bool] = []
    original = server.Server.stop

    def stop(self: server.Server) -> None:
        stopped.append(True)
        original(self)

    monkeypatch.setattr(server.Server, "stop", stop)
    second = named({"central": {}})
    replaced: list[Any] = []

    async def main() -> None:
        original_sleep = found.host.sleep

        async def sleep(seconds: float) -> None:
            await original_sleep(seconds)
            # the second round sees a new desired state, the third the same one again within PASS_S, the fourth one
            # without a certificate of this device: nothing is served any more
            if found.host.rounds == 3:
                env.desired = second
            if found.host.rounds == 1:
                relay = getattr(found, tasks.ATTRIBUTE)
                monkeypatch.setattr(relay.book, "replace", lambda *args: replaced.append(args))
                env.desired = {"central": {}}

        found.host.sleep = sleep
        await tasks.run(found)

    asyncio.run(main())
    # the failed pass of the new state is tried again in the next round
    assert passes == [desired, second, second]
    assert flushes == []
    assert stopped == [True]
    assert replaced == [({}, {})]
    text = found.log.getvalue()
    assert "runner.relay central_executor named=true" in text
    assert "runner.relay central_executor named=false" in text
    assert "runner.relay relay_listening port=" in text
    assert "runner.relay relay_pass_failed error=RuntimeError" in text
    assert isinstance(getattr(found, tasks.ATTRIBUTE), loop.Relay)


def test_between_passes_the_reports_are_written(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    found.host = Host(found, 2)
    env = SimpleNamespace(desired=named(), clock=lambda: 0.0, outbox=SimpleNamespace(enqueue=None))
    calls: list[str] = []

    async def run_pass(self: loop.Relay, seen: Any) -> None:
        calls.append("pass")

    async def flush(self: loop.Relay) -> None:
        calls.append("flush")

    monkeypatch.setattr(loop.Relay, "run_pass", run_pass)
    monkeypatch.setattr(loop.Relay, "flush", flush)
    serving(monkeypatch, env)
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


def test_the_central_secrets_of_an_installation(monkeypatch: pytest.MonkeyPatch) -> None:
    env = SimpleNamespace(desired=named())
    serving(monkeypatch, env)
    assert tasks.central_secrets(context(relay=False)) is None
    unenrolled = context()
    unenrolled.identity = None
    assert tasks.central_secrets(unenrolled) is None
    found = context()
    held = tasks.central_secrets(found)
    assert held is not None
    assert held.device == EXECUTOR
    assert tasks.central_secrets(found) is held
    env.desired = {}  # no certificate names the device any more: no secret is handed out
    assert tasks.central_secrets(found) is None
    monkeypatch.setattr(gateways, "running_service", lambda _context: None)
    assert tasks.central_secrets(found) is None


def test_a_failing_secrets_step_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    serving(monkeypatch, SimpleNamespace(desired=named()))

    class Hub:
        async def request(self, method: str, target: str, body: Any = None) -> Any:
            raise OSError("hub")

    asyncio.run(tasks._secrets(found, Hub()))
    assert "runner.relay central_secrets_failed error=OSError" in found.log.getvalue()


def test_the_secrets_step_without_a_certificate_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    serving(monkeypatch, SimpleNamespace(desired={}))

    class Hub:
        async def request(self, method: str, target: str, body: Any = None) -> Any:
            raise AssertionError("no request without a certificate")

    asyncio.run(tasks._secrets(found, Hub()))
    assert found.log.getvalue() == ""


def test_the_secrets_step_writes_the_pool_through_the_subscription_store(monkeypatch: pytest.MonkeyPatch) -> None:
    found = context()
    serving(monkeypatch, SimpleNamespace(desired=named()))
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
    asyncio.run(tasks._secrets(found, Hub()))
    assert stored == [("owner", "record", None)]


def test_the_task_is_registered() -> None:
    assert [spec.name for spec in tasks.TASKS] == ["model_relay"]
