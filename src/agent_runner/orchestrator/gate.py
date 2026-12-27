"""No prompt reaches the hosted orchestrator before its tools are back in its VM (ADR-320 section 4; 05-runner.md
section 17.7).

After a move to another VM the session's agent runs before the hub-ordered restore put the orchestrator's state into the
new VM: a prompt handed over then is answered without the orchestrator's tools. The hub decides the rule, the device
applies it (rule E-76): the entry of the hosted orchestrator's main session names `orchestrator_gate` `{hold_s, since}`
(`agent_hub.agents.hosted.prompt_gate`) while its orchestrator is active (how long prompts are held) or its claim is
lost (`hold_s` 0). Without the field - every other session, a first pairing, an older hub - nothing here holds anything
and nothing is read.

- **Measured here**: whether the VM the session runs on now serves the claimed orchestrator (`Serving.serves`):
  `moves.measure` or `moves.save` read the claim there, or a restore or takeover put it there (`store.confirm`). A
  session whose claim was confirmed in a former VM is no first connection, also when it was never reported. A `claimed`
  the hub or this device still stores from the former VM confirms nothing, so the order of the reports after a move
  never matters.
  A session whose guest has no change `GUEST` is not held: such a guest takes no import while its session waits for its
  first prompt, so holding that prompt would only delay it. Before the first device state of this daemon the rule is not
  known: a handed-over orchestrator not confirmed in its VM waits for it.
- **Held** (`holds`, `passed`): the prompt stays where its sender keeps it - the queue, a pause, an open wake -, in its
  order, and goes out with the next try after the confirmation. `speaker.register` asks `passed` for every prompt, so no
  way to the guest goes past it; the senders that write something ahead of the hand-over ask `holds` first.
- **The bound**: `hold_s` seconds from the first prompt held in the present VM (`held_since`; a resume of a suspended
  session starts it anew). Afterwards, and at once for a lost claim, prompts are handed over with `NOTICE` in the sender
  line, which names since when the tools are missing, so the session says so instead of acting as if it had them, and a
  log line names each such prompt. The restore itself goes on under the hub's own bound.
- **A resume for a held prompt** (`begins`) carries the reason of a wake without a prompt, so the session becomes `idle`
  and its claim is measured and restored while the prompt waits; `waking` says that such a resume is under way.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.orchestrator import store
from agent_runner.sessions import lifetime, records
from agent_runner.subagents import guest_features

FIELD = "orchestrator_gate"
GUEST = guest_features.Change("ORCHESTRATOR-RESTORE-GATE")
"""The guest change that takes the import of an orchestrator while its session waits for its first prompt, and types no
prompt before the relaunched agent listed the orchestrator's tools."""
RESTORING = "orchestrator_restoring"
"""The code of the refusal of a held prompt (`passed`): its sender tries again."""
NOTICE = (
    " The orchestrator's tools are not available in this session since {since}: its connection was not restored after a"
    " move to another virtual machine. Say so in your answer and claim no action you could not take; the page"
    ' "Orchestrator" shows the state of the connection.'
)


@dataclass(frozen=True)
class Rule:
    """The hub's `orchestrator_gate` of a session (module docstring)."""

    hold_s: int
    since: str | None


@dataclass(frozen=True)
class Unserved:
    """A session whose present VM serves no confirmed orchestrator: whether its prompts are held, since when the tools
    are missing (as far as known) and whether the session is on its way back (`resuming`)."""

    held: bool
    since: str | None
    resuming: bool


def rule(desired: Mapping[str, Any] | None, session_id: str) -> Rule | None:
    """The hub's rule for the session; None without one or for a malformed one."""
    found = (lifetime.entry(desired, session_id) or {}).get(FIELD)
    if not isinstance(found, Mapping):
        return None
    hold_s, since = found.get("hold_s"), found.get("since")
    if not isinstance(hold_s, int) or isinstance(hold_s, bool) or hold_s < 0:
        return None
    return Rule(hold_s, since if isinstance(since, str) else None)


async def unserved(env: Any, session_id: str, vm_id: str | None = None, *, anew: bool = False) -> Unserved | None:
    """What the gate says of the session on `vm_id` (its present VM when absent); None: its prompts pass. `anew` starts
    the time of the hold again (`begins`)."""
    found = rule(env.desired, session_id)
    if found is None and env.desired is not None:
        return None
    now = datetime.fromtimestamp(env.wall(), UTC)
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        vm = None if session is None else vm_id or session.vm_id
        if session is None or vm is None:
            return None
        serving = await store.serving(conn, session_id)
        if serving is not None and serving.serves(vm):
            return None
        if not await guest_features.current_guest(conn, vm, GUEST):
            return None
        resuming = session.state == "resuming"
        if found is None:
            # no device state yet: only an orchestrator this device handed over can be missing in its VM
            waits = serving is not None and serving.state == "handed_over"
            return Unserved(True, None, resuming) if waits else None
        if serving is None:
            # a parked orchestrator the hub gave to this new session, not taken over here yet (`moves.adopt`)
            since = session.ready_at or session.created_at
        else:
            since = await store.held_since(conn, session_id, vm, now, anew=anew)
    held = (now - since).total_seconds() < found.hold_s
    if held and since == now:
        env.line(f"orchestrator_gate held session_id={session_id} vm_id={vm} hold_s={found.hold_s}")
    return Unserved(held, found.since or records.time_text(since.timestamp()), resuming)


async def holds(env: Any, session_id: str, vm_id: str | None = None) -> bool:
    """Whether no prompt may be handed to the session now (module docstring)."""
    found = await unserved(env, session_id, vm_id)
    return found is not None and found.held


async def waking(env: Any, session_id: str) -> bool:
    """Whether the session is on its way back without the prompt it was resumed for, which the gate holds (`begins`)."""
    found = await unserved(env, session_id)
    return found is not None and found.held and found.resuming


async def begins(env: Any, session: records.LocalSession, vm_id: str) -> bool:
    """Whether the resume of `session` on `vm_id` brings a session whose prompts the gate holds: the resume then goes
    without a prompt (module docstring). The time of the hold starts anew for a suspended session."""
    found = await unserved(env, session.id, vm_id, anew=session.state == "suspended")
    return found is not None and found.held


async def passed(env: Any, session_id: str, vm_id: str, prompt_id: str, line: str | None, *, limit: int) -> str | None:
    """The sender line a prompt goes to the guest with: `line` itself, or with `NOTICE` once the hold ended without the
    tools (while the whole line fits `limit` characters). `RunnerError` `RESTORING` while the prompt is held."""
    found = await unserved(env, session_id, vm_id)
    if found is None:
        return line
    if found.held:
        raise RunnerError(RESTORING)
    env.line(f"orchestrator_gate without_tools session_id={session_id} prompt_id={prompt_id} since={found.since}")
    noted = None if line is None else line + NOTICE.format(since=found.since)
    return line if noted is None or len(noted) > limit else noted
