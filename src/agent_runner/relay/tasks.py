"""Daemon task `model_relay` of a central executor (ADR-538 sections 3a and 5; 05-runner.md section 10.2a).

Runs only on a central executor (`executor_named`): an installation with `RELAY_URL` and `RELAY_LISTEN` that a
**central certificate** in the desired state names, verified here under `PLATFORM_ROOT_KEY` (04-crypto.md section
4.15a) - never the hub's word alone and never a setting of its own (the role is the root's signature). With step P2
(#1028) this check becomes the role of `agent_runner.central.role` (`acting`, `current`: the certificate checked
against the device's own verified platform log and its own keys); this module then asks only that. A plain runner
with `RELAY_URL` and `RELAY_LISTEN` therefore never listens, never opens a secret and never issues a DFX key. Once named, the task starts the relay's HTTP server on `RELAY_LISTEN`, and every `loop.PASS_S`
seconds and whenever the desired state changed it reads the operator's secrets sealed to this executor
(`secrets.refresh`), writes the pool's tokens into their `use: pool` records (`secrets.CentralSecrets.import_pool`)
and runs the loop's pass (`loop.Relay.run_pass`); in between it writes what the HTTP threads observed every `FLUSH_S`
seconds. While no certificate names it (any more) the relay serves nothing. A failing step is logged and the loop goes
on; the server stops with the daemon.

`central_secrets(context)` is the executor's `secrets.CentralSecrets` (None on every other installation and while no
certificate names the device): the relay, the DFX key issuer (`dfxkeys.issuer`) and the spend of the platform key
(`quota.openrouter`) read their keys there, never from a file.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.credentials import subscriptions
from agent_runner.crypto import central as central_crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.model import operator
from agent_runner.registry import TaskSpec
from agent_runner.relay import loop, resolver, secrets, server

FLUSH_S = 2.0
ATTRIBUTE = "relay_loop"
SECRETS_ATTRIBUTE = "central_secrets"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.relay {text}\n")
    context.log.flush()


def configured(context: Any) -> bool:
    config = getattr(context, "config", None)
    return getattr(config, "relay_url", None) is not None and getattr(config, "relay_listen", None) is not None


def _desired(context: Any) -> Mapping[str, Any] | None:
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the service imports the areas

    service = running_service(context)
    return None if service is None else service.env.desired


def executor_named(context: Any, desired: Mapping[str, Any] | None) -> bool:
    """This installation is a central executor (module docstring): configured for the relay, enrolled, and named in a
    central certificate of `desired` that verifies under the platform root key. No setting: the role is the root's.
    With #1028 the certificate check is `agent_runner.central.role.acting(context, desired)`."""
    identity = getattr(context, "identity", None)
    if not configured(context) or identity is None:
        return False
    section = None if desired is None else desired.get("central")
    certificates = section.get("certificates") if isinstance(section, Mapping) else None
    if not isinstance(certificates, list):
        return False
    root = b64u_decode(context.config.platform_root_key, 32)
    own = identity.device.device_id
    for item in certificates:
        try:
            body = central_crypto.verify_certificate(root, item)
        except CryptoError:
            continue
        if body["device"] == own:
            return True
    return False


def central_secrets(context: Any) -> secrets.CentralSecrets | None:
    """The executor's central secrets (module docstring), built once per daemon; None on any other installation,
    before enrollment and while no central certificate names this device."""
    if not executor_named(context, _desired(context)):
        return None
    found = getattr(context, SECRETS_ATTRIBUTE, None)
    if isinstance(found, secrets.CentralSecrets):
        return found
    identity = context.identity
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
    assert held is not None  # `run` builds the relay only once a central certificate names this device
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
    if held is None:
        return  # the certificate went away since the check of this round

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
    named = False
    try:
        while not context.stopping.is_set():
            service, sync = running_service(context), runtime(context)
            now_named = service is not None and executor_named(context, service.env.desired)
            if now_named != named:
                named = now_named
                _line(context, f"central_executor named={str(named).lower()}")
                if not named and relay is not None:
                    relay.book.replace({}, {})  # no certificate names this device (any more): nothing is served
            if service is not None and sync is not None and named:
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
