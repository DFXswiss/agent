"""The production wiring of placed runs (rule E-92, ADR-1776): the session's side (`source_for`) and the placed side
(`target_for`) from the daemon's own identity, its verified platform log, its signed hub client and its test runs.

Both answer None while the device cannot take part: not enrolled, no hub client yet, no work VMs. The keys of a peer
come only from this runner's verified platform log (`agent_runner.central.operations.device_keys`: a device certified
there now), never from the hub.
"""

from __future__ import annotations

from typing import Any

from agent_runner.runplace.source import Keys, Source
from agent_runner.runplace.target import Target

TARGET_ATTRIBUTE = "_runplace_target"


def _peer_keys(context: Any) -> Any:
    from agent_runner.central.operations import device_keys  # noqa: PLC0415 - the central area imports the work VMs

    found = device_keys(context)

    def keys(device: str) -> Keys | None:
        found_keys = found(device)
        return None if found_keys is None else Keys(kem=found_keys.kem, sig=found_keys.sig)

    return keys


def _parts(context: Any) -> tuple[str, Any, Any, Any, Any] | None:
    from agent_runner.sync.runtime import runtime  # noqa: PLC0415
    from agent_runner.workvm.service import HubLink  # noqa: PLC0415

    sync = runtime(context)
    identity = getattr(context, "identity", None)
    if sync is None or identity is None:
        return None
    keys = identity.keys
    return identity.device.device_id, HubLink(context).post, sync.client, keys.kem_key(), keys.signing_key()


def _log(context: Any) -> Any:
    def line(text: str) -> None:
        context.log.write(text + "\n")
        context.log.flush()

    return line


def source_for(context: Any) -> Source | None:
    """The session's side for one run, None while the device cannot take part (module docstring)."""
    found = _parts(context)
    if found is None:
        return None
    device, post, client, kem, signing = found
    return Source(
        device=device,
        post=post,
        client=client,
        peer_keys=_peer_keys(context),
        kem=kem,
        signing=signing,
        log=_log(context),
        queue_seconds=float(context.config.workvm_queue_seconds),
    )


def target_for(context: Any) -> Target | None:
    """The daemon's placed side (built once), None while the device cannot take part (module docstring)."""
    existing = getattr(context, TARGET_ATTRIBUTE, None)
    if isinstance(existing, Target):
        return existing
    from agent_runner.workvm.service import testruns_for  # noqa: PLC0415

    found = _parts(context)
    runs = testruns_for(context)
    if found is None or runs is None:
        return None
    device, post, client, kem, signing = found
    made = Target(
        device=device,
        runs=runs,
        post=post,
        client=client,
        peer_keys=_peer_keys(context),
        kem=kem,
        signing=signing,
        scratch=runs.workvms.deps.scratch,
        log=_log(context),
        vault_context=context,
    )
    setattr(context, TARGET_ATTRIBUTE, made)
    return made
