"""Daemon task `model_relay` of a central executor (ADR-538 section 3a; 05-runner.md section 10.2a).

Runs only on an installation with `RELAY_URL` and `RELAY_LISTEN` (a central executor, `CENTRAL_EXECUTOR=on` of step
P2): it starts the relay's HTTP server on `RELAY_LISTEN` and runs the loop's pass (`loop.Relay.run_pass`) every
`loop.PASS_S` seconds and whenever the desired state changed, and writes what the HTTP threads observed every
`FLUSH_S` seconds. Until the device is enrolled and its hub names it in a central certificate the hub lists no session
to it, so the relay serves nothing. A failing pass is logged and the loop goes on; the server stops with the daemon.
"""

from __future__ import annotations

from typing import Any

from agent_runner.model import dfxkey, operator
from agent_runner.registry import TaskSpec
from agent_runner.relay import loop, resolver, server

FLUSH_S = 2.0
ATTRIBUTE = "model_relay"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.relay {text}\n")
    context.log.flush()


def configured(context: Any) -> bool:
    config = getattr(context, "config", None)
    return getattr(config, "relay_url", None) is not None and getattr(config, "relay_listen", None) is not None


def _pool_allowed(context: Any, org_id: str) -> bool:
    pool = operator.pool_for(context)
    return pool is not None and pool.allows(org_id)


def _file_token(context: Any, name: str) -> str | None:
    pool = operator.pool_for(context)
    found = None if pool is None else pool.files.get(name)
    return None if found is None else found.token


def build(context: Any, env: Any, hub: Any) -> loop.Relay:
    """The relay of this central executor (module docstring)."""
    config = context.config
    found = loop.Relay(
        executor=context.identity.device.device_id,
        relay_url=str(config.relay_url),
        resolver=resolver.ExecutorResolver(
            context,
            platform_key=lambda: dfxkey.platform_key(context),
            pool_allowed=lambda org: _pool_allowed(context, org),
            file_token=lambda name: _file_token(context, name),
        ),
        hub=hub,
        store=env,
        enqueue=env.outbox.enqueue,
        clock=env.clock,
        log=lambda text: _line(context, text),
    )
    setattr(context, ATTRIBUTE, found)
    return found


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
