"""The resource limits of a main session's start, and the one main session without a lifetime (ADR-320 section 4,
change of 2026-12-19; 05-runner.md section 4.3).

Owner decision of 2026-12-19: the user's hosted orchestrator is never ended because time passed. Before, every main
session's unit had `RuntimeMaxSec=8h` (`harness.MAIN_LIMITS`): in production the hosted orchestrator's unit ended after
the pairing reload with "Service reached runtime time limit", the hub revoked its agent (`session_ended`), a monitor
started another, unpaired session and Telegram answered `orchestrator_not_connected`.

`limits(env, session_id, depth, vm_id)` is the `limits` of `POST /v1/sessions` of every start of a main session - a new
start (also the start of the hosted orchestrator before its pairing, a start set up again and a failover successor,
`sessions.start`) and a resume on its own or another VM (a pause, a golden switch, a moved session, `prompts.resume`).
The pairing reload in the guest relaunches the agent with the limits of that start (`agent_guest.sessions.reload`), so
it keeps them.

- `runtime_unbounded: true` only when all of these hold: the session is a main session (`depth` 0); the hub marks its
  entry of the device state `orchestrator_kept` (`agent_hub.agents.hosted.kept_on_suspend`: a main session of the
  user's hosted orchestrator task, ADR-320 - the hub's decision, rule E-76; never a user's, model's, task text's or
  profile's choice, and no other orchestrator role); and the guest of its VM has the change `ORCHESTRATOR-LIFETIME`
  (`LIFETIME`; no VM yet: a new VM is cloned from the current golden). The guest then gives the unit
  `RuntimeMaxSec=infinity`.
- `runtime_max_sec` stays the main session's 8 h in every case: it is the guest's turn bound of the piped second
  program (`agent_guest.sessions._run_codex_worker`), which keeps it; no other program has a turn bound of its own.
- Every other main session, every subagent (`subagents.rules.child_limits`), a session the hub lists without the mark
  (also a device state not read yet) and an older guest keep `RuntimeMaxSec` as before. An older guest's contract
  refuses the field, so it never gets it (logged as `lifetime_unsupported`): such a hosted orchestrator still ends after
  8 h until its VM runs a golden with the change (the golden switch moves it, ADR-320 section 4).

- `rest_at_limit: true` when the hub orders it for the main session's entry (`rest_at_limit`, every main session with a
  lifetime, task 01a29fc0) and the guest of its VM has the change `RUNTIME-LIMIT-RESTS` (`RESTS`): when `RuntimeMaxSec`
  ends the unit while the session rests between turns, the guest ends it `suspended`, as after the idle suspend, not
  `failed` `agent_exited`. An older guest's contract refuses the field, so it never gets it (logged as
  `rest_at_limit_unsupported`) and such a session fails as before.

- No pause for elapsed idle time either: the idle suspend (`prompts.deliver.suspend_idle`) leaves a main session the
  hub marks alone (`marked_ids`, read once per pass), also before its pairing; before, only a paired session stayed.

Nothing else changes: a stop, a revocation, the billing, model and golden pauses (the golden switch still pauses the
marked session to move its VM, `prompts.deliver.pause`), the memory, CPU and task bounds and the runtime of children all
stay as they are. `entry` and `kept` are the one read of the hub's entry and its mark (`prompts.resume.listed`,
`prompts.deliver.pause`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.sessions import harness
from agent_runner.subagents import guest_features

LIFETIME = guest_features.Change("ORCHESTRATOR-LIFETIME")
"""The guest change that starts a main session whose limits name `runtime_unbounded` without `RuntimeMaxSec`."""
UNBOUNDED = "runtime_unbounded"
RESTS = guest_features.Change("RUNTIME-LIMIT-RESTS")
"""The guest change that ends a main session whose limits name `rest_at_limit` `suspended` at its unit's
`RuntimeMaxSec` between turns, not `failed` (task 01a29fc0)."""
REST = "rest_at_limit"


def entry(desired: Mapping[str, Any] | None, session_id: str) -> Mapping[str, Any] | None:
    """The raw entry of the session in the device state `desired`, None when it is not listed (also read through
    `prompts.resume.listed`)."""
    if desired is None:
        return None
    for item in desired.get("sessions") or ():
        if isinstance(item, Mapping) and item.get("session_id") == session_id:
            return item
    return None


def kept(found: Mapping[str, Any] | None) -> bool:
    """The hub marks the entry `orchestrator_kept: true` (the hosted orchestrator's main session,
    `agent_hub.sessions.device_state`); an entry without it, of another value or no entry at all is not marked."""
    return found is not None and found.get("orchestrator_kept") is True


def marked(desired: Mapping[str, Any] | None, session_id: str) -> bool:
    """`kept` of the session's entry in `desired`: it runs without a lifetime (`limits`)."""
    return kept(entry(desired, session_id))


def marked_ids(desired: Mapping[str, Any] | None) -> frozenset[str]:
    """The IDs of every session `marked` in `desired`, in one pass over its list (`prompts.deliver.suspend_idle` asks
    for each of its sessions: one scan per session would make the pass quadratic). The same reading as `entry`: an
    item that is no object or names no session is skipped, and only the first entry of a session counts."""
    found: set[str] = set()
    seen: set[str] = set()
    for item in (desired or {}).get("sessions") or ():
        if not isinstance(item, Mapping):
            continue
        session_id = item.get("session_id")
        if not isinstance(session_id, str) or session_id in seen:
            continue
        seen.add(session_id)
        if kept(item):
            found.add(session_id)
    return frozenset(found)


def rests_at_limit(found: Mapping[str, Any] | None) -> bool:
    """The hub orders `rest_at_limit: true` for the entry (`agent_hub.sessions.device_state`, task 01a29fc0)."""
    return found is not None and found.get(REST) is True


async def limits(env: Any, session_id: str, depth: int, vm_id: str | None) -> dict[str, Any]:
    """`limits` of the guest start of a main session (module docstring)."""
    body: dict[str, Any] = dict(harness.MAIN_LIMITS.body())
    if depth != 0:
        return body
    found = entry(env.desired, session_id)
    if rests_at_limit(found):
        if await guest_features.current_guest(env.db, vm_id, RESTS):
            body[REST] = True
        else:
            env.line(f"rest_at_limit_unsupported session_id={session_id} vm_id={vm_id}")
    if not kept(found):
        return body
    if not await guest_features.current_guest(env.db, vm_id, LIFETIME):
        env.line(f"lifetime_unsupported session_id={session_id} vm_id={vm_id}")
        return body
    body[UNBOUNDED] = True
    return body
