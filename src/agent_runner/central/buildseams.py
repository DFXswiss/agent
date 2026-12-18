"""The inputs of the executor's image builds from the records of other features (ADR-538 section 4c points 1 and 9).

Each is read here and nowhere else:

- `verify` - the check of a rule's item against the platform root of this installation (`PLATFORM_ROOT_KEY`;
  04-crypto.md section 4.15i, `agent_runner.crypto.centralsecrets.buildrule.verify`): an item that is out of form or
  that the root did not sign raises its `CryptoError`, which the steps refuse as `rule_invalid`, so only rules the root
  signed are carried out.
- `refusal`, `conflict` - the content check of a rule with the cores of the package catalogue (`vm_size.ALL_SIZES`) and
  the check across the rules in force (`buildrule.rule_refusal`, `buildrule.conflict`).
- `record` - the newest opened body of a central record of the kinds `registry_token` and `github_app` sealed to this
  executor (`agent_runner.relay.secrets.CentralSecrets`, read by the executor's relay task every 30 seconds and on a
  changed desired state, so possibly after the build's pass): `{secret, username, token_host}` or `{secret, app_id}`.
  Without the record the step is refused `unreachable`, which the hub orders again (at most five times), while the
  executor has read no answer of the hub since the build first missed it (after a restart, or when the operator stored
  the record just before the order: `CentralSecrets.settled`); after such a read, or on an installation that holds no
  central secrets, it is refused `record_missing`. `keep` forgets the builds no longer ordered.
- `channel_ready` - the archive channel of this executor carries archives (ADR-538 section 4b point 3, D-538-6;
  `agent_runner.central.archive`): only with `ARCHIVE_URL`, `ARCHIVE_LISTEN` and `ARCHIVE_TLS` set and the TLS material
  of `ARCHIVE_TLS` loading. Otherwise it is False, so the executor announces no `central.builds`
  (`agent_runner.central.buildrun.configured`) and the hub orders it no step, whatever the rules say: the channel fails
  closed until the operator provisions it.
- `fetch_head`, `upload_image` - the runner device's side of that channel (`agent_runner.ci.central_build`,
  `archive.fetch_head`, `archive.upload_image`): the head archive down and the image archive up, at the URL the hub
  names for the build's executor (`central_builds[].channel`), with this device's keys and the executor's keys of its
  own verified platform log (`peer`); a build whose executor that log does not confirm as a central executor is
  refused (`executor_unknown`).
- `run_build` - the CI area's build without a repository (`agent_runner.ci.central_build.build`).
- `record` also opens the `image_signing` record of an external rule (`signing_key`): without it the step is
  `signing_key_missing` (ADR-538 section 4c, amendment of #1632).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import httpx

from agent_runner import vm_size
from agent_runner.central import archive, role
from agent_runner.central.builds import SIGNING_MISSING, UNREACHABLE, Refused
from agent_runner.crypto.centralsecrets import buildrule
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.relay import secrets, tasks

RECORD_MISSING = "record_missing"
"""The step's refusal when the executor holds no record of the rule's App or registry."""
EXECUTOR_UNKNOWN = "executor_unknown"
"""The device's refusal of a build whose executor its verified platform log does not confirm (`peer`)."""


def verify(context: Any, item: Mapping[str, Any]) -> Mapping[str, Any]:
    """The verified item of a rule version (module docstring); `CryptoError` when the root did not sign it."""
    return buildrule.verify(b64u_decode(str(context.config.platform_root_key), 32), item)


def refusal(rule: Mapping[str, Any]) -> str | None:
    """The content check of a rule (module docstring), None for a rule that may be built."""
    return buildrule.rule_refusal(rule, vm_size.ALL_SIZES)


def conflict(rule: Mapping[str, Any], others: list[Mapping[str, Any]]) -> str | None:
    """The check across the rules in force (module docstring), None without a conflict."""
    return buildrule.conflict(rule, others)


def record(context: Any, kind: str, name: str, build: str) -> Mapping[str, Any]:
    """The opened body of the executor's `registry_token` or `github_app` record `name` for a step of `build` (module
    docstring); without it `Refused(unreachable)` until a read of the hub's answer settles it, then
    `Refused(record_missing)`."""
    held = tasks.central_secrets(context)
    if held is None:
        raise Refused(RECORD_MISSING)
    readers = {secrets.REGISTRY: held.registry_token, secrets.APP: held.github_app, secrets.SIGNING: held.image_signing}
    opened = readers[kind](name)
    if opened is None:
        raise Refused(RECORD_MISSING if held.settled(build) else UNREACHABLE)
    if kind == secrets.REGISTRY:
        return {"secret": opened.value, "username": opened.username, "token_host": opened.token_host}
    if kind == secrets.SIGNING:
        return {"secret": opened.value}
    return {"secret": opened.value, "app_id": opened.app_id}


def signing_key(context: Any, rule: Mapping[str, Any], build: str) -> Any:
    """The private key of the `image_signing` record an external rule names (`signing`), in memory only;
    `Refused(signing_key_missing)` while the executor holds none (`record`), `unreachable` before its answer settled."""
    from agent_runner.ci import signing  # noqa: PLC0415 - only the external rules sign

    try:
        found = record(context, secrets.SIGNING, str(rule["signing"]), build)
    except Refused as refused:
        raise Refused(SIGNING_MISSING if refused.code == RECORD_MISSING else refused.code) from None
    return signing.load_key(str(found["secret"]))


def keep(context: Any, builds: Iterable[str]) -> None:
    """Forget the builds no longer ordered (module docstring, `record`)."""
    held = tasks.central_secrets(context)
    if held is not None:
        held.keep(builds)


def channel_ready(context: Any) -> bool:
    """The archive channel carries archives (module docstring): `ARCHIVE_URL`, `ARCHIVE_LISTEN` and `ARCHIVE_TLS` set
    and the TLS material loading; False otherwise, so nothing is built until the operator provisions the channel."""
    config = getattr(context, "config", None)
    return (
        getattr(config, "archive_url", None) is not None
        and getattr(config, "archive_listen", None) is not None
        and archive.tls_ready(getattr(config, "archive_tls", None))
    )


def peer(context: Any, order: Mapping[str, Any]) -> archive.Peer:
    """This device and the build's executor as the device sees them (module docstring, `fetch_head`): the executor
    only when a central certificate of the newest desired state names it and this device's verified platform log
    certifies it, with the keys of that log - never the hub's word alone."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports the VM area

    service = running_service(context)
    desired = None if service is None else service.env.desired
    executor = str(order["executor"])
    found = role.executors(context, desired).get(executor)
    channel = order.get("channel")
    if found is None or not isinstance(channel, str) or not channel.startswith("https://"):
        raise Refused(EXECUTOR_UNKNOWN)
    identity = context.identity
    return archive.Peer(
        device=identity.device.device_id,
        signing=identity.keys.signing_key(),
        kem=identity.keys.kem_key(),
        executor=executor,
        executor_keys=archive.Keys(found.kem, found.sig),
        url=channel,
    )


def _client() -> httpx.AsyncClient:
    """The device's client of the channel: `https` with the system's trust store, no redirect."""
    return httpx.AsyncClient(timeout=archive.TIMEOUT_S, follow_redirects=False)


async def fetch_head(context: Any, order: Mapping[str, Any], target: Path) -> None:
    """The head archive of a build from the executor the hub named, over its archive channel (kind `ci_head`, sealed
    to this device's key, each part signed by the executor), into `target` (module docstring)."""
    found = peer(context, order)
    async with _client() as client:
        await archive.fetch_head(client, found, str(order["build_id"]), int(order["placement"]), target)


async def upload_image(context: Any, order: Mapping[str, Any], path: Path) -> None:
    """The image archive of a build to the executor over its archive channel (kind `ci_image`, sealed to the
    executor's key, each request signed by this device; module docstring)."""
    found = peer(context, order)
    async with _client() as client:
        await archive.upload_image(client, found, str(order["build_id"]), int(order["placement"]), path)


async def run_build(context: Any, order: Mapping[str, Any], head: Path) -> Any:
    """The CI area's build without a repository (`agent_runner.ci.central_build.build`, `Area.build_head`): the
    platform's fixed command in a fresh CI VM of scope `ci` with the order's cores and limits, from the head archive
    `head` in the device's spool; `agent_runner.ci.central_build.Built`."""
    from agent_runner.ci import central_build  # noqa: PLC0415 - the device's build job imports these seams

    return await central_build.build(context, order, head)
