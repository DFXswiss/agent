"""The runner's part of the central model relay (ADR-538 sections 3 and 3a; 05-runner.md section 10.2a).

On a platform device whose hub names `relay` in `central.functions` (a valid central executor announced
`central.relay`) the runner carries the hub's order out without any provider credential: it provisions a session's
gateway with the session grant the central executor sealed to the guest's boot key, which it cannot open.

- `applies(env, vm_id)` - the relay form is used for a session on the VM `vm_id`: a platform device, the hub's
  function `relay`, and a guest with the change `ADR-538-P3-relay` (which has a boot key). Otherwise the session
  keeps the direct provisioning of 05-runner.md section 10.1 (devices of an organization until D-538-1, guests
  before P3 until their VM is replaced).
- `placeholder(...)` - what `ordered.provide` returns in place of a credential: the policy fields of the provisioning
  (`access`, `models_allowed`, the platform's provider allow-list and budget) and `relay: None`. Nothing is opened.
- `grant_of(env, session_id, boot_key)` - the hub's grant for the session (`sessions[].relay`) when it is sealed to
  `boot_key`, else None.
- `ready(env, session_id, placeholder, boot_key)` - the relay form with the grant, after the boot key was reported
  (`report_key`) and the hub listed a grant for it, at most `GRANT_WAIT_S`; `NoGrant` otherwise (the start fails
  `model_access_unavailable`).
- `report_key(env, session_id, boot_key)` - the outbox item `relay_key` (once per key and session).
- `answered(env, session_id, answer)` - the guest's answer to a relay provisioning: `opened` is delivered; `stale`
  reports the guest's current boot key and is not delivered (the next grant follows the hub's next list).
- `relayed(context, session_id)` - the session's gateway holds the relay form (its provisioning carries a grant): its
  usage records report nothing to the hub (`model.usage`), the relay does.

Waiting for the grant (`GRANT_WAIT_S`, `POLL_S`) is transport: the time a start waits for the hub's answer (its list
with the grant) and how often it looks at the desired state it already has; when the answer does not come the start
fails with the hub's own code `model_access_unavailable`, nothing is chosen in its place.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.subagents import guest_features

FEATURE = "model.relay"
FUNCTION = "relay"
CHANGE = guest_features.Change("ADR-538-P3-relay")
GRANT_WAIT_S = 90.0
POLL_S = 0.5
ATTRIBUTE = "model_relay"
POLICY = ("access", "models_allowed", "provider_allowlist", "budget")


class NoGrant(Exception):
    """No grant of the hub for the session's current boot key within `GRANT_WAIT_S`."""


@dataclass
class Memory:
    """The boot key last sent to the hub per session (`report_key`: one `relay_key` per key). Not the source of the
    current key - that is `runner.session.boot_key` (`current_key`)."""

    reported: dict[str, str] = field(default_factory=dict)


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if not isinstance(found, Memory):
        found = Memory()
        setattr(context, ATTRIBUTE, found)
    return found


def central(desired: Mapping[str, Any] | None) -> bool:
    """The hub names `relay` among the functions that run centrally now."""
    section = None if desired is None else desired.get("central")
    functions = section.get("functions") if isinstance(section, Mapping) else None
    return isinstance(functions, list) and FUNCTION in functions


async def applies(env: Any, vm_id: str | None) -> bool:
    """The relay form is used for a session on `vm_id` (module docstring)."""
    if getattr(env, "device_kind", None) != "platform" or vm_id is None or not central(getattr(env, "desired", None)):
        return False
    return await guest_features.current_guest(env.db, vm_id, CHANGE)


def relayed(context: Any, session_id: str) -> bool:
    """The session's gateway **holds** the relay form now: the stamp of its last provisioning carries a grant
    (`access.Stamp.grant`). What its usage records say is then the relay's answer as the guest saw it, never a fact
    this device reports about the owner's access (the relay reports what the provider answered, ADR-538 section 3a
    step 7). A gateway that kept its direct credential (`relay_target` answered `KEEP`: no grant listed yet) holds no
    grant, so the provider's answers to it are reported as for every session."""
    from agent_runner.model.access import provisions  # noqa: PLC0415 - the access area imports this module's users

    stamp = None if context is None else provisions(context).stamps.get(session_id)
    return stamp is not None and stamp.grant is not None


def placeholder(kind: str, provisioning: Mapping[str, Any]) -> dict[str, Any]:
    """The policy fields of a provisioning without its upstream and secret, marked `relay: None`."""
    body: dict[str, Any] = {name: provisioning[name] for name in POLICY if name in provisioning}
    body["access"] = kind
    body["relay"] = None
    return body


def _entry(desired: Mapping[str, Any] | None, session_id: str) -> Mapping[str, Any] | None:
    sessions = None if desired is None else desired.get("sessions")
    for item in sessions if isinstance(sessions, list) else []:
        if isinstance(item, Mapping) and item.get("session_id") == session_id:
            return item
    return None


def grant_of(env: Any, session_id: str, boot_key: str | None) -> Mapping[str, Any] | None:
    """The hub's grant of the session sealed to `boot_key` (module docstring)."""
    entry = _entry(env.desired, session_id)
    found = None if entry is None else entry.get("relay")
    if boot_key is None or not isinstance(found, Mapping) or found.get("boot_key") != boot_key:
        return None
    if not isinstance(found.get("grant_id"), str) or not isinstance(found.get("sealed"), str):
        return None
    return found


def form(placeholder_body: Mapping[str, Any], grant: Mapping[str, Any]) -> dict[str, Any]:
    """The relay form of `PUT .../credential` from a placeholder and a grant."""
    body = {name: value for name, value in placeholder_body.items() if name != "relay"}
    body["relay"] = {"grant_id": grant["grant_id"], "sealed": grant["sealed"]}
    return body


async def current_key(env: Any, session_id: str) -> str | None:
    """The boot key the session's guest named last, read now from the session's row (`runner.session.boot_key`,
    `sessions.bootkey`): every start, resume and `stale` answer keeps it there, so it is the one source - also after a
    restart of this daemon."""
    from agent_runner.sessions import records  # noqa: PLC0415 - the session area imports the model area

    async with env.transaction() as conn:
        row = await records.get(conn, session_id)
    return None if row is None else row.boot_key


async def report_key(env: Any, session_id: str, boot_key: str) -> None:
    """The outbox item `relay_key`, once per session and key."""
    kept = memory(env.context)
    if kept.reported.get(session_id) == boot_key:
        return
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "relay_key", {"session_id": session_id, "boot_key": boot_key, "at": env.at()})
    kept.reported[session_id] = boot_key
    env.log(f"runner.model relay_key session_id={session_id}")


async def ready(env: Any, session_id: str, placeholder_body: Mapping[str, Any], boot_key: str | None) -> dict[str, Any]:
    """The relay form for the session's guest (module docstring); without a key of this answer the key the guest
    named last (`current_key`)."""
    boot_key = boot_key or await current_key(env, session_id)
    if boot_key is None:
        raise NoGrant
    await report_key(env, session_id, boot_key)
    started = env.clock()
    while True:
        grant = grant_of(env, session_id, boot_key)
        if grant is not None:
            return form(placeholder_body, grant)
        if env.clock() - started >= GRANT_WAIT_S:
            env.log(f"runner.model relay_no_grant session_id={session_id}")
            raise NoGrant
        await asyncio.sleep(POLL_S)


async def answered(env: Any, session_id: str, answer: Mapping[str, Any] | None) -> bool:
    """Whether the guest took the grant (module docstring). A `stale` answer names the boot key of the guest's
    current start of its control process: it is read as a start answer's is (`sessions.bootkey.reported`), kept with
    the session as a start or resume keeps it (`runner.session.boot_key`, so a restarted daemon renews with it) and
    reported (`relay_key`). An answer that is no object is an older guest's: nothing was opened."""
    from agent_runner.sessions import bootkey, records  # noqa: PLC0415 - the session area imports the model area

    if not isinstance(answer, Mapping):
        answer = {}
    if answer.get("grant") == "opened":
        return True
    env.log(f"runner.model relay_grant_stale session_id={session_id}")
    if answer.get("grant") != "stale":
        return False
    try:
        key = bootkey.reported(answer)
    except bootkey.Unreadable:
        env.log(f"runner.model relay_boot_key_unreadable session_id={session_id}")
        return False
    if key is not None:
        async with env.transaction() as conn:
            await records.update(conn, session_id, boot_key=key)
        await report_key(env, session_id, key)
    return False
