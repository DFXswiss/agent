"""The session state machine and the derived task state (02-data-model.md section 2.4.1).

**Session states.** The allowed transitions are one table for hub and runner (`TRANSITIONS`, a copy of
`contracts/enums/session-states.json` `transitions`, which equals `agent_runner.sessions.records.allowed`; HOT-44,
`tests/platform/contracts/test_session_transitions.py` keeps the three equal):

- start-up runs `requested` → `vm_assigning` → `vm_ready` → `sandbox_ready` → `agent_starting` → `prompt_delivering`;
  a runner may skip start-up steps forward (e.g. no `vm_assigning` when the VM of the workgroup is already running),
  never go back into the chain;
- every state that is not final and not `stopping` may move to `working`, `idle`, `suspended`, `resuming`,
  `stopping`, `stopped` or `failed`: the runner reports what happened on its device, also a credit or quota pause of
  a running turn (`working` → `suspended`), a resumed agent that comes back without a prompt (`resuming` → `idle`) or
  a pause while a start was on its way;
- `stopping` only ends (`stopped`, `failed`); `stopped` and `failed` are final: a report after them is a refused
  transition. Reporting the current state again is no transition (`SAME`).

A refused transition leaves the runner's state unknown to the hub; the runner then reports its full current state
(`session_transition` with `resync`, HOT-44), which `resync_step` takes from every state that has not begun to end.

**Task state.** A `closed` task stays closed (only a user leaves it, by a follow-up prompt). Otherwise: any session
`working` that is not interrupted ⇒ `working`; else by the main session (the newest session of depth 0): a live main
session interrupted because its device failed (ADR-087 section 2) ⇒ `scheduling` with the reason `device_failed`;
`requested` without a device ⇒
`scheduling` with the scheduler's reason, every other start-up state and `resuming` ⇒ `starting`, `idle`, `suspended`,
`stopping` and `stopped` ⇒ `idle` (the task waits for the user), `failed` ⇒ `failed` with the session's reason (a
follow-up prompt creates a new main session, so a failed main session is never "retry pending") - except a main
session that only rests (`MainSession.rests`, addendum of 2026-12-14 to ADR-076): it failed `agent_exited` after its
turn had ended, or the hub's watchdog ended it `stalled` in a resume that began after its turn had ended
(`agent_hub.sessions.recovery.resume_stalled`, task 01a29cae of 2026-12-22), and nothing of it is open, so the task
is `idle` like after any ended turn and its next prompt, or a conflict notice of the pull request watch
(`agent_hub.contexts.watch`), starts the new main session.
A due run of the task's monitor starts one as well (`agent_hub.monitorops.placement`, ADR-940 section 3), unless a
person stopped the session or the monitor itself had started it; no other wake-up starts one yet (the addendum lists
the open kinds).
"""

from __future__ import annotations

from dataclasses import dataclass

STARTUP = ("requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering")
WORKING, IDLE, SUSPENDED, RESUMING = "working", "idle", "suspended", "resuming"
STOPPING, STOPPED, FAILED = "stopping", "stopped", "failed"
STATES = (*STARTUP, WORKING, IDLE, SUSPENDED, RESUMING, STOPPING, STOPPED, FAILED)
FINAL = frozenset({STOPPED, FAILED})
ENDING = frozenset({STOPPING, STOPPED, FAILED})
"""States after which a follow-up prompt needs a new main session."""
SAME, ALLOWED, REFUSED = "same", "allowed", "refused"


def _targets(current: str) -> tuple[str, ...]:
    """The states `current` may move to (module docstring), in the order of `STATES`."""
    if current in FINAL:
        return ()
    if current == STOPPING:
        return (STOPPED, FAILED)
    later = STARTUP[STARTUP.index(current) + 1 :] if current in STARTUP else ()
    return tuple(state for state in STATES if state in later or (state not in STARTUP and state != current))


TRANSITIONS: dict[str, tuple[str, ...]] = {state: _targets(state) for state in STATES}
"""The allowed transitions per state (a copy of `contracts/enums/session-states.json` `transitions`, HOT-44)."""

SCHEDULING, STARTING, CLOSED = "scheduling", "starting", "closed"
INTERRUPTED_SQL = (
    "(interrupted_at IS NOT NULL AND (interruption_ended_at IS NULL OR interruption_ended_at < interrupted_at))"
)
"""SQL over a `hub.session` row: it is interrupted now (ADR-087 section 2)."""


def failover_cut_sql(failover_of: str) -> str:
    """SQL: the session whose `failover_of` column is `failover_of` (qualified, e.g. `s.failover_of`) continues a turn
    cut on a device short of room (ADR-631 section 6 step 4): the session it continues answered the release request
    `cutting`. Read wherever `failover_of` is read; the hub's attempts after a refused or failed start keep
    `failover_of` (`agent_hub.sessions.retry`, `agent_hub.sessions.recovery`) and with it the cut."""
    return f"EXISTS (SELECT 1 FROM hub.session cut WHERE cut.id = {failover_of} AND cut.release_outcome = 'cutting')"


DEVICE_FAILED = "device_failed"
"""The task's reason while its main session is interrupted, and the end reason of a session the hub moved away from a
failed device (ADR-087)."""
CAPACITY_EXHAUSTED = "capacity_exhausted"
"""The end reason of a session a device refused for lack of capacity (KOR-14)."""
MODEL_OUTDATED = "model_outdated"
"""The end reason of a start the hub ended on a device without the task's chosen model (ADR-641 section 2 as amended,
`agent_hub.models.choice.replace_outdated`)."""
RUNNER_NOT_UPDATED = "runner_not_updated"
"""The end reason of a resting session the hub moved off an online device whose runner stayed below the minimum
runner version (`agent_hub.failover.outdated`), and the reason of its successor's first transition: no device
failed."""
NO_AGENT_REASONS = (CAPACITY_EXHAUSTED, MODEL_OUTDATED, DEVICE_FAILED, RUNNER_NOT_UPDATED)
"""End reasons of a session that ran no agent when it ended before it ever worked (`ran_no_agent_sql`): refused for
lack of capacity, ended for the task's model, or moved off a failed or outdated device while it still started."""


def ran_no_agent_sql(session: str) -> str:
    """SQL over a `hub.session` row aliased `session`: it ended before it ever worked (`first_working_at` NULL) with a
    reason of `NO_AGENT_REASONS` - no agent ran in it, so it holds no conversation to resume or continue and no start
    from a checkpoint. The task's next main session passes over it as its previous one (`resume_from` of
    `agent_hub.sessions.device_state`, `agent_hub.contexts.start_failures.refused`)."""
    reasons = ", ".join(f"'{reason}'" for reason in NO_AGENT_REASONS)
    return (
        f"({session}.first_working_at IS NULL AND {session}.state IN ('stopped', 'failed')"
        f" AND COALESCE({session}.state_reason, '') IN ({reasons}))"
    )


def model_outdated_sql(failover_of: str) -> str:
    """SQL: the session whose `failover_of` column is `failover_of` (qualified) continues a start the hub ended
    `model_outdated` (ADR-641 section 2 as amended): no device failure and nothing to hand over - the session row says
    so (`model_outdated`) and the device state lists no failover for it (`agent_hub.failover.device_state`)."""
    return (
        f"EXISTS (SELECT 1 FROM hub.session outdated WHERE outdated.id = {failover_of}"
        f" AND outdated.state = 'failed' AND outdated.state_reason = '{MODEL_OUTDATED}')"
    )


def runner_not_updated_sql(failover_of: str) -> str:
    """SQL: the session whose `failover_of` column is `failover_of` (qualified) continues a resting session the hub
    ended `runner_not_updated` (`agent_hub.failover.outdated`): no device failure and nothing accepted to hand over -
    the session row says so (`runner_not_updated`) and the device state lists no failover for it
    (`agent_hub.failover.device_state`)."""
    return (
        f"EXISTS (SELECT 1 FROM hub.session moved WHERE moved.id = {failover_of}"
        f" AND moved.state = 'stopped' AND moved.state_reason = '{RUNNER_NOT_UPDATED}')"
    )


TASK_STATES = (SCHEDULING, STARTING, WORKING, IDLE, FAILED, CLOSED)
RESTS = "agent_exited"
"""The failure reason of a main session that may only rest (`MainSession.rests`): the guest found its agent gone. The
other one is `stalled` after a resume of a resting session (`agent_hub.sessions.taskstate.RESTING_FAILURES`)."""


def step(current: str, new: str) -> str:
    """`SAME`, `ALLOWED` or `REFUSED` for a reported transition (module docstring)."""
    if new not in STATES:
        return REFUSED
    if new == current:
        return SAME
    return ALLOWED if new in TRANSITIONS.get(current, ()) else REFUSED


def resync_step(current: str, new: str) -> str:
    """`SAME`, `ALLOWED` or `REFUSED` for the runner's full current state (`resync`, HOT-44): taken like a transition,
    and also when the table refuses the step, as long as the session has not begun to end at the hub (`ENDING`: a
    `stopping` the hub set itself must reach the runner, and a final state stays final)."""
    found = step(current, new)
    if found == REFUSED and new in STATES and current in STATES and current not in ENDING:
        return ALLOWED
    return found


@dataclass(frozen=True)
class MainSession:
    """What the task derivation needs of the main session."""

    state: str
    state_reason: str | None
    placed: bool
    interrupted: bool = False
    """Its device failed while it was active (`session.interrupted_at`, ADR-087 section 2)."""
    rests: bool = False
    """It failed after its turn had ended and nothing of it is open (`agent_hub.sessions.recovery.rests`)."""


def task_state(
    *, closed: bool, any_working: bool, main: MainSession | None, scheduling_reason: str | None
) -> tuple[str, str | None]:
    """The derived `(state, state_reason)` of a task (module docstring)."""
    if closed:
        return CLOSED, None
    if any_working:
        return WORKING, None
    if (
        main is None
        or (main.state == "requested" and not main.placed)
        or (main.interrupted and main.state not in FINAL)
    ):
        interrupted = main is not None and main.interrupted
        return SCHEDULING, DEVICE_FAILED if interrupted else scheduling_reason
    if main.state in STARTUP or main.state == RESUMING:
        return STARTING, None
    if main.state == FAILED and not main.rests:
        return FAILED, main.state_reason
    return IDLE, None
