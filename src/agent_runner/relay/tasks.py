"""Daemon task `model_relay` of a central executor (ADR-538 sections 3a and 5; 05-runner.md section 10.2a).

Runs only on an installation with `RELAY_URL` and `RELAY_LISTEN` (a central executor, `CENTRAL_EXECUTOR=on` of step
P2): it starts the relay's HTTP server on `RELAY_LISTEN`, and every `loop.PASS_S` seconds and whenever the desired
state changed it reads the operator's secrets sealed to this executor (`secrets.refresh`), writes the pool's tokens
into their `use: pool` records (`secrets.CentralSecrets.import_pool`) and runs the loop's pass
(`loop.Relay.run_pass`); in between it writes what the HTTP threads observed every `FLUSH_S` seconds. Until the
device is enrolled and its hub names it in a central certificate the hub lists no session and no secret to it, so the
relay serves nothing. A failing step is logged and the loop goes on; the server stops with the daemon.

`central_secrets(context)` is the executor's `secrets.CentralSecrets` (None on every other installation): the relay,
the DFX key issuer (`dfxkeys.issuer`) and the spend of the platform key (`quota.openrouter`) read their keys there,
never from a file.
"""

from __future__ import annotations

from typing import Any

from agent_runner.credentials import subscriptions
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.model import operator
from agent_runner.registry import TaskSpec
from agent_runner.relay import loop, resolver, secrets, server

FLUSH_S = 2.0
ATTRIBUTE = "model_relay"
SECRETS_ATTRIBUTE = "central_secrets"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.relay {text}\n")
    context.log.flush()


def configured(context: Any) -> bool:
    config = getattr(context, "config", None)
    return getattr(config, "relay_url", None) is not None and getattr(config, "relay_listen", None) is not None


def central_secrets(context: Any) -> secrets.CentralSecrets | None:
    """The executor's central secrets (module docstring), built once per daemon; None on any other installation and
    before enrollment."""
    found = getattr(context, SECRETS_ATTRIBUTE, None)
    if isinstance(found, secrets.CentralSecrets):
        return found
    identity = getattr(context, "identity", None)
    if not configured(context) or identity is None:
        return None
    created = secrets.CentralSecrets(
        root_public=b64u_decode(context.config.platform_root_key, 32),
        device=identity.device.device_id,
        kem=identity.keys.kem_key(),
        log=lambda text: _line(context, text),
    )
    setattr(context, SECRETS_ATTRIBUTE, created)
    return created


def _pool_allowed(context: Any, org_id: str) -> bool:
    pool = operator.pool_for(context)
    return pool is not None and pool.allows(org_id)


def build(context: Any, env: Any, hub: Any) -> loop.Relay:
    """The relay of this central executor (module docstring)."""
    config = context.config
    held = central_secrets(context)
    assert held is not None  # a configured, enrolled installation
    found = loop.Relay(
        executor=context.identity.device.device_id,
        relay_url=str(config.relay_url),
        resolver=resolver.ExecutorResolver(
            context, platform_key=held.platform_key, pool_allowed=lambda org: _pool_allowed(context, org)
        ),
        hub=hub,
        store=env,
        enqueue=env.outbox.enqueue,
        clock=env.clock,
        log=lambda text: _line(context, text),
    )
    setattr(context, ATTRIBUTE, found)
    return found


async def _secrets(context: Any, hub: Any) -> None:
    held = central_secrets(context)
    assert held is not None

    async def store(owner: str, record_id: str, fields: Any) -> int:
        return await subscriptions.store_login(context, owner, record_id, fields, None)

    try:
        await secrets.refresh(held, hub)
        await held.import_pool(store)
    except Exception as exc:
        _line(context, f"central_secrets_failed error={type(exc).__name__}")


async def run(context: Any) -> None:
    if not configured(context):
        return
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the service imports the areas
    from agent_runner.sync.runtime import runtime  # noqa: PLC0415

    relay: loop.Relay | None = None
    http: server.Server | None = None
    since = float("-inf")
    seen: object = None
    try:
        while not context.stopping.is_set():
            service, sync = running_service(context), runtime(context)
            if service is not None and sync is not None:
                if relay is None:
                    relay = build(context, service.env, sync.client)
                    host, port = context.config.relay_listen
                    http = server.Server(server.Relay(relay.book, relay.reports, log=relay.log), host, port)
                    http.start()
                    _line(context, f"relay_listening port={http.port}")
                try:
                    desired = service.env.desired
                    if desired is not seen or service.env.clock() - since >= loop.PASS_S:
                        await _secrets(context, sync.client)
                        await relay.run_pass(desired)
                        since, seen = service.env.clock(), desired
                    else:
                        await relay.flush()
                except Exception as exc:
                    _line(context, f"relay_pass_failed error={type(exc).__name__}")
            await context.host.sleep(FLUSH_S)
    finally:
        if http is not None:
            http.stop()


TASKS = [TaskSpec("model_relay", run)]
