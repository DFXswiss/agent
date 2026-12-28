"""The production wiring of placed runs (rule E-92, ADR-1776): the session's side (`source_for`) and the placed side
(`target_for`) from the daemon's own identity, its verified logs, its signed hub client, its device socket's channel
and its test runs.

Both answer None while the device cannot take part: not enrolled, no hub client yet, no work VMs. Both stream over the
daemon's channel on its device socket (`agent_runner.runplace.stream.channel_for`). The keys of a peer come only from
this runner's own verified logs, never from the hub: a platform device certified now in the platform log
(`agent_runner.central.operations.device_keys`), or an own device of an organization that is an active member of that
organization's verified membership log this daemon holds (`agent_runner.orgs.book`).

Whether the hub places this device's test runs is its word in the desired state (`served`, recorded by the reconcile
step `run_placements` from every desired state: the section present or not); `agent_runner.workvm.testrun` reads it.
"""

from __future__ import annotations

from typing import Any

from agent_runner.runplace.source import Keys, Source
from agent_runner.runplace.stream import channel_for
from agent_runner.runplace.target import Target
from agent_runner.workvm.placed_source import Party

TARGET_ATTRIBUTE = "_runplace_target"
SERVED_ATTRIBUTE = "_runplace_served"


def record_served(context: Any, served: bool) -> None:
    """The hub's word of the newest desired state: whether it places this device's test runs (module docstring)."""
    setattr(context, SERVED_ATTRIBUTE, served)


def served(context: Any) -> bool | None:
    """`record_served`'s value; None before the first desired state of this daemon."""
    found = getattr(context, SERVED_ATTRIBUTE, None)
    return found if isinstance(found, bool) else None


def _peer_keys(context: Any) -> Any:
    from agent_runner.central.operations import device_keys  # noqa: PLC0415 - the central area imports the work VMs
    from agent_runner.crypto.encoding import b64u_decode  # noqa: PLC0415
    from agent_runner.orgs.book import book_for  # noqa: PLC0415

    found = device_keys(context)

    def keys(device: str, org: str) -> Keys | None:
        found_keys = found(device)
        if found_keys is not None:
            return Keys(kem=found_keys.kem, sig=found_keys.sig)
        # an own device of the run's organization `org`: its keys are those of its membership in that organization's
        # verified log, never another organization's (a platform device's keys come only from the platform log above)
        log = book_for(context).log(org) if org else None
        member = None if log is None else log.state.member(device)
        if member is not None and member.kind == "device" and member.platform_seq is None:
            return Keys(kem=b64u_decode(member.kem, 32), sig=b64u_decode(member.sig, 32), own=True)
        return None

    return keys


def _parts(context: Any) -> tuple[str, Any, Any, Any] | None:
    from agent_runner.sync.runtime import runtime  # noqa: PLC0415
    from agent_runner.workvm.service import HubLink  # noqa: PLC0415

    sync = runtime(context)
    identity = getattr(context, "identity", None)
    if sync is None or identity is None:
        return None
    keys = identity.keys
    return identity.device.device_id, HubLink(context).post, keys.kem_key(), keys.signing_key()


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
    device, post, kem, signing = found
    return Source(
        device=device,
        post=post,
        client=channel_for(context),
        peer_keys=_peer_keys(context),
        kem=kem,
        signing=signing,
        log=_log(context),
        queue_seconds=float(context.config.workvm_queue_seconds),
    )


def party_for(context: Any) -> Party | None:
    """This device as the source of a placed work VM's calls (ML-18, `agent_runner.workvm.placed_source`), None while
    the device cannot take part (module docstring)."""
    found = _parts(context)
    if found is None:
        return None
    device, _post, _kem, signing = found
    return Party(device=device, client=channel_for(context), peer_keys=_peer_keys(context), signing=signing)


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
    device, post, kem, signing = found
    made = Target(
        device=device,
        runs=runs,
        post=post,
        client=channel_for(context),
        peer_keys=_peer_keys(context),
        kem=kem,
        signing=signing,
        scratch=runs.workvms.deps.scratch,
        log=_log(context),
        vault_context=context,
    )
    setattr(context, TARGET_ATTRIBUTE, made)
    return made
