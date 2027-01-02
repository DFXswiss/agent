"""Start of a main session (05-runner.md section 6.1 steps 1-5, 03-api.md sections 6.1 and 7.1, ADR-009, ADR-010).

`Starter.start(desired)` runs the steps for one session the hub scheduled on this device, counted in the daemon's
queue of starts and resumes (`sessions.gate`: no bound, HOT-42):

0. local row `requested` (a session already known locally is never started twice);
1. `vm_assigning`: `VmManager.ensure_vm` in the order of ADR-075 section 4 (the hub's `vm_id_pref`, then the VM
   of the parent session for a subagent or of the `resume_from` session, then a running VM of the workgroup with
   room -> a stopped one with room, or its golden replacement -> pool -> clone); the session row names its VM from
   then on and every later transition carries it;
2. `vm_ready`: guest health assigned to this workgroup; the journal task starts reading the VM;
   before step 4 creates the guest session the hub must have taken this transition (`sync.confirm`, ADR-2928): a
   session the hub ended meanwhile, because it goes on on another device, never starts here;
3. model access and its credential (`model.access`: the owner's subscription or API key, or the platform key);
4. `sandbox_ready`: `POST /v1/sessions` (harness context, model, initial prompt with its sender line, limits; then
   changed by the request amenders of `sessions.extensions`; an older guest that refuses the sender line with
   `400 request_invalid` gets the same request once more without it, logged and reported once per VM,
   `prompts.speaker.unsupported`, ADR-083), then
   `PUT .../credential` (the transition follows both); the answer's `boot_key` - the public key of the guest's boot
   key, absent from a guest of a golden before ADR-538 step P3 - is kept in `runner.session.boot_key`
   (`sessions.bootkey`);
5. `agent_starting`: the guest registers the prompt hash and starts the agent once the credential is there.

`tools_ready` (the agent listed the platform tools, journal `session.tools_ready`, HOT-09), `prompt_delivering` (the
guest moves there only after the tools arrived and the TUI is up) and `working` come from the guest journal
(`sessions/journal.py`). Every transition carries the
device time. Failures end the session `failed` with the reason of `session-failure-reasons.json`:

- VM could not be made ready (clone/start/restart): `vm_start_failed`; the workgroup's VM was set aside after a
  failed restart and no replacement could be made (HOT-34): `vm_set_aside`;
- no room and no idle VM to stop, or no ready golden yet (a device still building it): `capacity_exhausted`;
- guest not reachable, not healthy or not assigned to the workgroup: `guest_unreachable`;
- no model access for the owner's preference on this device (no usable credential of the owner, no platform key or
  an org device for the platform access): `model_access_unavailable`;
- platform access while the organization's daily platform budget is spent: `budget_exceeded`;
- guest refused the sandbox or the credential: `sandbox_failed`, with the `details` of `sessions.failure` (the call,
  the guest's code and status, the fields a `400 request_invalid` names, the checkpoint the request restored) in the
  log line and the chat's `session.status` event; a start that restored a checkpoint marks it (`sessions.events`), so
  the next start of the task goes without it (`contexts.restore`). The request is sent once more without the sender
  line only when the refusal names no field or one of the initial prompt (`without_speaker`);
- the guest cannot run the agent program the session's task is pinned to (`Desired.agent_program`, named in the
  request by `program_fields`; ADR-1027): `combination_unavailable` (`refusal_reason`) - never another program; so for
  a session whose guest change the hub names (`Desired.guest_change`) when the VM made for it lacks that change;
- the organization's skill source could not be used (the amender `skills.org`, ADR-433): `skills_unavailable`;
- guest reports that the agent did not start: `agent_start_failed` (from the journal).

Any other error of a step (store, extension provider) fails the session with `agent_start_failed` - except a store that
gave no connection in time before the guest session was created (`PoolTimeout`, a peak): then steps 1-3 are taken up
again, `STORE_ATTEMPTS` times in all (`start_deferred`, HOT-42). A guest session
that was created before a later step failed is stopped again (best effort). When the session ends while its start
runs (the guest journal reported `failed`, the hub stopped it), the start stops and does not continue
(`reason="ended"`).

Budget measurement (`StartTimer`): the monotonic time of every step from the start of step 1, logged as fact lines
(`runner.session start_step ...`) with the VM path and `over_budget=1` when a step exceeded its budget of 05 section
6.1 (pool 0.1 s, restart and clone 6 s, model choice 0.05 s, sandbox 0.3 s, tools at the agent 2 s after
`agent_starting`, TUI up 2 s after that, prompt accepted 0.5 s after that). The total from step 1 to `working` is
logged with the path.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from psycopg_pool import PoolTimeout

from agent_runner import decisions
from agent_runner.errors import RunnerError
from agent_runner.guestlink.client import GuestClient
from agent_runner.guestlink.errors import (
    GuestError,
    GuestProtocolError,
    GuestRefused,
    GuestUnreachable,
    credential_not_taken,
)
from agent_runner.model import access, ordered, orders, provision, relay, selection, served
from agent_runner.operations import records as operation_records
from agent_runner.prompts import speaker
from agent_runner.queries import refetch
from agent_runner.sessions import bootkey, failure, harness, lifetime, profiles, pull_repos, records
from agent_runner.sessions.desired import Desired, program_fields, vm_choice, vm_program, vm_size_choice
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.events import fail, reports_restore
from agent_runner.sessions.extensions import InitialPrompt
from agent_runner.sessions.stop import stop_guest
from agent_runner.subagents import guest_features
from agent_runner.subagents import limits as subagent_limits
from agent_runner.sync.confirm import CONFIRMED
from agent_runner.vm import records as vm_records
from agent_runner.vm.lifecycle import Bond
from agent_runner.vm.records import VmRow

HEALTH_TIMEOUT_S = 5.0
VM_BUDGET_S = {"running": 0.1, "pool": 0.1, "restart": 6.0, "clone": 6.0}
STEP_BUDGET_S = {"model": 0.05, "sandbox": 0.3}
TOOLS_BUDGET_S = 2.0
TUI_BUDGET_S = 2.0
ACCEPT_BUDGET_S = 0.5
VM_REASONS = frozenset({"vm_start_failed", "capacity_exhausted", "vm_set_aside"})
REFRESH_TIMEOUT_S = 0.5
UNEXPECTED = "agent_start_failed"
STALLED = "stalled"
"""The hub's reason of a start it ended because it did not end in time (`agent_hub.failover.watchdog`)."""
STORE_ATTEMPTS = 3
"""Runs of steps 1-3 when the store gave no connection in time (`PoolTimeout`, a peak; HOT-42) before the start
fails; once the guest session exists a busy store fails the start as before."""
CLAIM_ATTEMPTS = 4
CLAIM_PAUSE_S = 3.0
"""A start whose claim outside the permitted provider families the hub did not answer (`model.access.CLAIM_UNANSWERED`,
ADR-775 section 3) is
taken up `CLAIM_ATTEMPTS` times in all, after pauses growing by `CLAIM_PAUSE_S` (18 s in all, inside its turn of the
start queue: kept short), before it fails `model_access_unavailable`. Counted apart from `STORE_ATTEMPTS`: each
limit holds whatever order the two causes come in."""
MEASURED = ("vm", "vm_ready", "model", "sandbox", "agent_starting", "tools_ready", "prompt_delivering", "working")
JOURNAL_MEASURED = frozenset({"tools_ready", "prompt_delivering", "working"})


SPEAKER_POINTER = "/initial_prompt"


def without_speaker(request: Mapping[str, Any], refused: GuestRefused) -> dict[str, Any] | None:
    """The request again without the sender line of its initial prompt when an older guest refused the field
    (`400 request_invalid`, ADR-083 section 1: the runner sends only a line that passed the contract); else None. A
    refusal that names the failing fields (`GuestRefused.pointers`) and none of them in the initial prompt is no older
    guest: the request failed for another field (a restored checkpoint's note, for example), and sending it once more
    without the line would only repeat that failure behind a misleading `speaker_unsupported`."""
    prompt = request.get("initial_prompt")
    if not isinstance(prompt, Mapping) or "speaker" not in prompt:
        return None
    if not speaker.refused_by_older_guest(refused):
        return None
    if refused.pointers and not any(
        pointer == SPEAKER_POINTER or pointer.startswith(SPEAKER_POINTER + "/") for pointer in refused.pointers
    ):
        return None
    return {**request, "initial_prompt": {key: value for key, value in prompt.items() if key != "speaker"}}


COMBINATION_UNAVAILABLE = "combination_unavailable"


def refusal_reason(error: GuestError) -> str:
    """The session failure reason of a guest that refused `POST /v1/sessions`: `combination_unavailable` when it cannot
    run the session's agent program as it is (ADR-1027: `detail.cause` names why, in the details; nothing else runs
    instead), else `sandbox_failed`."""
    if isinstance(error, GuestRefused) and error.error == COMBINATION_UNAVAILABLE:
        return COMBINATION_UNAVAILABLE
    return "sandbox_failed"


DEFAULT_MODELS = guest_features.Change("CLI-355-default-models")
"""The guest change that takes the first program's two default-model variables on `subscription` and `api_key` access
(decisions/CLI-355.md decision 9); an older guest refuses them, and its golden's program still picks the models the hub
names by itself."""
EARLY_COMPACTION = guest_features.Change("EARLY-COMPACTION")
"""The guest change that takes at how many tokens a session compacts (`model.compact_tokens`, ADR-5798); an older guest
refuses the field."""
DEFAULT_MODEL_ACCESS = frozenset({"subscription", "api_key"})
"""The access kinds whose sessions run the first program's own default models; the platform access sets every model
slot to its chosen model instead (05-runner.md section 10.3)."""
DEFAULT_MODEL_VARIABLES = (
    ("default_models.opus", "ANTHROPIC_DEFAULT_OPUS_MODEL"),
    ("default_models.sonnet", "ANTHROPIC_DEFAULT_SONNET_MODEL"),
)
"""The hub's decision and the first program's variable it fills: a naming of the program's interface, no choice."""


MODEL_GUEST_CHANGES = "model_guest_changes"
"""The hub's decision that names, per model, the guest change a VM's golden must hold for the first program to know
the model (`agent_hub.models.decisions`, decisions/CLI-355.md decision 9, amendment of 2026-12-23)."""


def _first_on_credential(desired: Desired, choice: selection.Choice) -> bool:
    """A session of the first program on `subscription` or `api_key` access: the sessions that take the hub's default
    models and its rule of `MODEL_GUEST_CHANGES`."""
    first = desired.program is None and provision.family_of(desired.agent_program) == provision.CLAUDE
    return first and choice.access in DEFAULT_MODEL_ACCESS


def _hub_value(name: str, what: str) -> Any:
    """The hub's decision `name`; without it the start fails `agent_start_failed` with `decision_missing` in its
    details, never with a value of the device's own (ADR-820 section 4), at the step `model`, which never counts
    against a restored checkpoint (`failure.model_step`)."""
    try:
        return decisions.require(name)
    except decisions.DecisionMissing as missing:
        cause = f"The hub named no {what} (decision_missing {missing.field})."
        details = {"step": failure.MODEL_STEP, "decision_missing": missing.field, "cause": cause}
        raise StartFailed(UNEXPECTED, details) from None


def _unknown_model(model: str, change: str) -> StartFailed:
    """The visible failure of a start whose model the agent program of the VM's golden does not know, with the
    details of `failure.model_details` (each text within the contract's bound)."""
    return StartFailed(UNEXPECTED, failure.model_details(model, change))


async def known_model(env: Any, desired: Desired, choice: selection.Choice, vm_id: str | None) -> selection.Choice:
    """`choice` as the guest of `vm_id` may run it (decisions/CLI-355.md decision 9, amendment of 2026-12-23): for a
    session of the first program on `subscription` or `api_key` access, the hub names per model the guest change the
    VM's golden must hold for the program to know the model (`MODEL_GUEST_CHANGES`); the runner applies that rule to
    the VM it starts or resumes on, which only the runner knows. A model the guest knows, and every model the rule
    names no change for, stays as it is. A model the guest does not know is never passed to it by ID: a required model
    (`Desired.model_required` - a person's choice, a `subagent.request` model, a binding, ADR-641 section 2, ADR-791)
    fails the start visibly (`agent_start_failed`, details `model_guest_change`), never replaced. A role model or the
    executor model (ADR-1012 section 4) is such a binding here: the hub binds a session with its first order that names
    an access for a runner that announces `model.access_order`, as this one does. Only a model that still arrives as an
    unbound preference is left out - the session starts without `--model`, as `selection.choose_model` leaves out a
    preferred model the catalog lacks - logged `model_guest_unsupported`; a hub of this change sends this runner none,
    so the branch is a guard. Without the hub's rule such a start fails (`decision_missing model_guest_changes`).
    Called after the access is resolved and before the session record names its model, by every start, start set up
    again and resume."""
    if not _first_on_credential(desired, choice):
        return choice
    needed: Mapping[str, str] = _hub_value(MODEL_GUEST_CHANGES, "guest changes of the models")
    model = choice.model_id
    change = None if model is None else needed.get(model)
    if model is None or change is None or await guest_features.holds_change(env.db, vm_id, change):
        return choice
    if desired.model_required:
        raise _unknown_model(model, change)
    env.line(f"model_guest_unsupported session_id={desired.session_id} vm_id={vm_id} model_id={model} change={change}")
    return replace(choice, model_id=None)


async def model_body(env: Any, desired: Desired, choice: selection.Choice, vm_id: str | None) -> dict[str, Any]:
    """`model` of the guest start or resume of `desired` on the VM `vm_id`: the access, model and model environment of
    `choice` (`known_model` applied first), and for a session of the first program on `subscription` or `api_key`
    access the models the hub decided for the program's own Opus and Sonnet choice (`decisions.default_models`,
    decisions/CLI-355.md decision 9), passed unchanged - for every such session, a chosen model by ID or none. The
    device holds no model of its own for them: without the hub's values, or without its rule of `MODEL_GUEST_CHANGES`,
    the start fails `agent_start_failed` with `decision_missing` in its details, never with a default, whatever the
    guest of the VM - the decisions are required first. Only then a guest without the change `CLI-355-default-models`
    (`DEFAULT_MODELS`, a VM of an older golden) gets none and is logged `default_models_unsupported`: its contract
    refuses them, and its program is the older pin, which picks its own default. A guest that takes them gets them only
    when it knows both models by the hub's rule; a default model it does not know fails the start visibly (the two
    variables count only together, decision 9).

    `compact_tokens` is the hub's decision at how many tokens the session compacts (`Desired.compact_tokens`, ADR-5798),
    passed unchanged for every program and access. A guest without the change `EARLY-COMPACTION` gets none and is logged
    `early_compaction_unsupported`: its session starts as before and compacts when the window of its model is full."""
    body: dict[str, Any] = {"access": choice.access, "model_id": choice.model_id, "env": dict(choice.env)}
    if desired.compact_tokens is not None:
        if await guest_features.current_guest(env.db, vm_id, EARLY_COMPACTION):
            body["compact_tokens"] = desired.compact_tokens
        else:
            env.line(f"early_compaction_unsupported session_id={desired.session_id} vm_id={vm_id}")
    if not _first_on_credential(desired, choice):
        return body
    # the hub's decisions first, for every guest: without them the start fails visibly, also on a VM of an older golden
    values: dict[str, Any] = {}
    for name, variable in DEFAULT_MODEL_VARIABLES:
        values[variable] = _hub_value(name, "default models of the agent program")
    needed: Mapping[str, str] = _hub_value(MODEL_GUEST_CHANGES, "guest changes of the models")
    if not await guest_features.current_guest(env.db, vm_id, DEFAULT_MODELS):
        env.line(f"default_models_unsupported session_id={desired.session_id} vm_id={vm_id}")
        return body
    for model in values.values():
        change = needed.get(model)
        if change is not None and not await guest_features.holds_change(env.db, vm_id, change):
            raise _unknown_model(model, change)
    body["env"].update(values)
    return body


class Ended(Exception):
    """The session ended (`failed`, `stopping`, `stopped`) while its start was running."""


class StartFailed(Exception):
    """A start step failed with `reason` (a session failure reason); `details` say why (`sessions.failure`)."""

    def __init__(self, reason: str, details: Mapping[str, object] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


def boot_key(answer: Mapping[str, Any]) -> str | None:
    """The boot key the guest named in its session start answer, None for a guest without one (ADR-538 section 4:
    its session keeps the former path). An answer whose key cannot be read is not the documented answer: the start
    fails as for every other answer of that kind, `sandbox_failed` with the details of `guest_protocol`."""
    try:
        return bootkey.reported(answer)
    except bootkey.Unreadable:
        details = failure.guest_details("create_session", GuestProtocolError("sessions"))
        raise StartFailed("sandbox_failed", details) from None


class OrderPending(Exception):
    """The runner's own check refused the session's access order and the hub's next one has not come yet
    (`model.ordered.Pending`): nothing was provisioned. Only a caller that must not wait gets it (`Starter._model`
    with `wait` false: a resume, which runs inside reconcile steps) and tries again with its next run."""


def _final(exc: StartFailed) -> StartFailed:
    """The failure a start reports: a claim the hub never answered (`access.CLAIM_UNANSWERED`) is no reason of the
    contract - the session had no access (`access.UNAVAILABLE`)."""
    return StartFailed(access.UNAVAILABLE) if exc.reason == access.CLAIM_UNANSWERED else exc


FINAL_REASONS = frozenset({"skills_unavailable"})
"""Start failures a start set up again on another VM cannot help (`Starter.restart` raises them): the organization's
skill source needs an admin or the owner (ADR-433 section 5), and the hub does not retry it (ADR-371)."""


@dataclass
class StartTimer:
    """Monotonic marks of one session start (seconds since step 1 began)."""

    started: float
    path: str | None = None
    marks: dict[str, float] = field(default_factory=dict)

    def mark(self, name: str, now: float) -> float:
        elapsed = now - self.started
        self.marks.setdefault(name, elapsed)
        return self.marks[name]

    def step(self, name: str) -> float | None:
        """Duration of a step (its mark minus the previous one)."""
        if name not in self.marks:
            return None
        previous = [self.marks[n] for n in MEASURED[: MEASURED.index(name)] if n in self.marks]
        return self.marks[name] - (previous[-1] if previous else 0.0)

    def over_budget(self, name: str) -> bool:
        duration = self.step(name)
        budget = {
            "vm": VM_BUDGET_S.get(self.path or "", 0.0),
            "model": STEP_BUDGET_S["model"],
            "sandbox": STEP_BUDGET_S["sandbox"],
            "tools_ready": TOOLS_BUDGET_S,
            "prompt_delivering": TUI_BUDGET_S,
            "working": ACCEPT_BUDGET_S,
        }.get(name)
        return duration is not None and budget is not None and duration > budget


@dataclass(frozen=True)
class StartReport:
    session_id: str
    started: bool
    reason: str | None = None
    path: str | None = None
    timer: StartTimer | None = None


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


class Starter:
    def __init__(self, env: SessionEnv) -> None:
        self.env = env
        self.timers: dict[str, StartTimer] = {}

    # -- measurements --------------------------------------------------------------------------------------------

    def observe(self, session_id: str, state: str) -> None:
        """A state reached (start steps here, `prompt_delivering`/`working` from the journal): log the mark."""
        timer = self.timers.get(session_id)
        if timer is None:
            return
        if state in records.FINAL or state == "stopping":
            del self.timers[session_id]
            return
        if state not in MEASURED or state in timer.marks:
            return
        elapsed = timer.mark(state, self.env.clock())
        over = " over_budget=1" if timer.over_budget(state) else ""
        self.env.line(f"start_step session_id={session_id} step={state} path={timer.path} ms={_ms(elapsed)}{over}")
        if state == "working":
            self.env.line(f"started session_id={session_id} path={timer.path} total_ms={_ms(elapsed)}")
            del self.timers[session_id]

    def observe_journal(self, session_id: str, state: str) -> None:
        """A transition from the guest journal: only the steps after `agent_starting` are measured there (the guest
        may report `sandbox_ready`/`agent_starting` before the start's own marks), and an end drops the timer."""
        if state in JOURNAL_MEASURED or state in records.FINAL or state == "stopping":
            self.observe(session_id, state)

    # -- steps ---------------------------------------------------------------------------------------------------

    async def _advance(
        self, session_id: str, state: str, *, reason: str | None = None, fields: Mapping[str, object] | None = None
    ) -> records.LocalSession | None:
        async with self.env.transaction() as conn:
            moved = await records.advance(
                conn, self.env.outbox, session_id, state, at=self.env.at(), reason=reason, fields=fields
            )
        return moved

    async def _step(self, session_id: str, state: str, *, fields: Mapping[str, object] | None = None) -> None:
        """Advance to `state`; `Ended` when the session ended meanwhile (the guest journal or a stop ended it). A
        state that the journal already reported (or passed) is fine."""
        if await self._advance(session_id, state, fields=fields) is not None:
            return
        async with self.env.transaction() as conn:
            current = await records.get(conn, session_id)
        if current is None or current.state in records.FINAL or current.state == "stopping":
            raise Ended

    async def _fail(self, session_id: str, reason: str, details: Mapping[str, object] | None = None) -> None:
        self.timers.pop(session_id, None)
        self.env.line(f"start_failed session_id={session_id} reason={reason}{failure.log_text(details)}")
        try:
            async with self.env.transaction() as conn:
                await fail(
                    conn,
                    self.env.outbox,
                    session_id,
                    reason,
                    at=self.env.at(),
                    details=details,
                    report_restore=reports_restore(self.env),
                )
        except Exception as exc:
            # store unavailable: the session stays in its start state; the next daemon run ends it (device_shutdown)
            self.env.line(f"start_fail_unrecorded session_id={session_id} error={type(exc).__name__}")

    async def start(self, desired: Desired) -> StartReport:
        """Start the session when its turn in the daemon's queue of starts and resumes came (`sessions.gate`)."""
        async with self.env.turn("start", desired.session_id):
            try:
                return await self._start(desired)
            finally:
                if self.env.confirm is not None:
                    self.env.confirm.drop(desired.session_id)

    async def _start(self, desired: Desired) -> StartReport:
        env = self.env
        sid = desired.session_id
        # the task's key before the first transaction that writes its events (`taskseal`, ADR-776 section 2a)
        await operation_records.task_key(desired.task_id)
        async with env.transaction() as conn:
            created = await records.insert(
                conn,
                session_id=sid,
                task_id=desired.task_id,
                org_id=desired.org_id,
                wg_id=desired.wg_id,
                parent_id=desired.parent_session_id,
                depth=desired.depth,
                owner_id=desired.owner_id,
                created_at=datetime.fromtimestamp(env.wall(), UTC),
            )
        if not created:
            return StartReport(session_id=sid, started=False, reason="known")
        if env.confirm is not None:
            env.confirm.begin(sid)
        return await self._run(desired)

    async def take_up(self, session: records.LocalSession, desired: Desired) -> StartReport:
        """Go on with a start the stop of the daemon cut off before its agent was starting (PR 3021; a subagent whose
        request the pipeline takes up again, `subagents.controller`). Before `vm_ready` no guest knows the session: the
        steps run as at a first start. From `vm_ready` on the guest of its VM may hold a half-made session, which it
        never makes a second time: the start is set up again on another VM (`restart`), once the hub took its `vm_ready`
        as at a first start (`_confirmed`)."""
        async with self.env.turn("start", session.id):
            try:
                return await self._take_up(session, desired)
            finally:
                if self.env.confirm is not None:
                    self.env.confirm.drop(session.id)

    async def _take_up(self, session: records.LocalSession, desired: Desired) -> StartReport:
        sid = session.id
        await operation_records.task_key(desired.task_id)
        self.env.line(f"start_taken_up session_id={sid} state={session.state}")
        if self.env.confirm is not None:
            self.env.confirm.begin(sid)
        if session.vm_id is None or session.state in ("requested", "vm_assigning"):
            return await self._run(desired)
        timer = self.timers[sid] = StartTimer(started=self.env.clock())
        try:
            if self.env.confirm is not None:
                self.env.confirm.ask(sid)
            await self._confirmed(sid)
            if not await self.restart(session, desired):
                raise StartFailed("device_shutdown")
            await self._step(sid, "sandbox_ready")
            await self._step(sid, "agent_starting")
        except Ended:
            self.timers.pop(sid, None)
            await self._stop_guest(sid)
            return StartReport(session_id=sid, started=False, reason="ended", timer=timer)
        except Exception as exc:
            return await self._failed(sid, exc, timer, guest_made=True)
        return StartReport(session_id=sid, started=True, timer=timer)

    async def _run(self, desired: Desired) -> StartReport:
        """The steps of a recorded session, taken up again after a busy store or an unanswered claim."""
        env, sid = self.env, desired.session_id
        timer = StartTimer(started=env.clock())
        self.timers[sid] = timer
        guest_made = [False]
        attempt = claims = 0
        while True:
            attempt += 1
            try:
                await self._steps(desired, timer, guest_made)
            except PoolTimeout as exc:
                if guest_made[0] or attempt - claims >= STORE_ATTEMPTS:
                    return await self._failed(sid, exc, timer, guest_made[0])
                # the store gave no connection in time (a peak): the steps so far stand, they are taken up again
                env.line(f"start_deferred session_id={sid} attempt={attempt} reason=store_busy")
                continue
            except StartFailed as exc:
                if await self._claim_again(sid, exc, claims + 1):
                    claims += 1
                    continue
                return await self._failed(sid, _final(exc), timer, guest_made[0])
            except Ended:
                self.timers.pop(sid, None)
                if guest_made[0]:
                    await self._stop_guest(sid)
                self.env.line(f"start_ended session_id={sid}")
                return StartReport(session_id=sid, started=False, reason="ended", path=timer.path, timer=timer)
            except Exception as exc:
                return await self._failed(sid, exc, timer, guest_made[0])
            return StartReport(session_id=sid, started=True, path=timer.path, timer=timer)

    async def _steps(self, desired: Desired, timer: StartTimer, guest_made: list[bool]) -> None:
        """Steps 1-5 (module docstring); `guest_made[0]` turns True before the guest session is created. Steps 1-3
        may run again after a busy store (`STORE_ATTEMPTS`): a state already reached and a VM already booked stand."""
        env = self.env
        sid = desired.session_id
        await self._step(sid, "vm_assigning")
        row = await self._ensure_vm(desired, timer)
        async with await self._client(row) as guest:
            await self._check_guest(guest, desired)
            if env.confirm is not None:
                env.confirm.expect(sid)
            await self._step(sid, "vm_ready", fields={"vm_id": row.id})
            self.observe(sid, "vm_ready")
            env.watch(row)
            # the proposal the resolution makes lives only for this attempt (`access.attempt`), also when a step
            # fails, the steps run again or the start is cancelled before the delivery
            with access.attempt(env.context, sid):
                choice, credential = await self._model(desired)
                # the model as the guest of this VM may run it (the hub's rule, decisions/CLI-355.md decision 9)
                choice = await known_model(env, desired, choice, row.id)
                await self._set(sid, model_access=choice.access, model_id=choice.model_id)
                self.observe(sid, "model")
                request = await self._request(desired, choice)
                await self._confirmed(sid)
                guest_made[0] = True
                reported = await self._create(guest, request, row.id)
                await self._provision(guest, sid, credential, reported, vm_id=row.id)
            # 05 section 6.1 step 4: the sandbox is ready once the session exists and holds its credential
            await self._step(sid, "sandbox_ready")
            self.observe(sid, "sandbox")
            await self._step(sid, "agent_starting")
            self.observe(sid, "agent_starting")
            await env.vms.touch(row.id)

    async def _confirmed(self, sid: str) -> None:
        """Wait until the hub took the session's `vm_ready` (`sync.confirm`, ADR-2928). When the hub had ended the
        session - it goes on on another device - the start ends here, before anything of it ran, and its place in
        the VM is free: `failed` with the hub's reason `stalled` when the hub failed it, else `stopped`. No event is
        written: the hub ended the session, and what follows it is the hub's."""
        outcome = CONFIRMED if self.env.confirm is None else await self.env.confirm.outcome(sid)
        if outcome == CONFIRMED:
            return
        self.env.line(f"start_withdrawn session_id={sid} state={outcome}")
        if outcome == "failed":
            await self._advance(sid, "failed", reason=STALLED, fields={"failure_reason": STALLED})
        else:
            await self._advance(sid, "stopped")
        raise Ended

    async def restart(self, session: records.LocalSession, desired: Desired) -> bool:
        """Set the start of `session` up again on another VM (HOT-42): its agent made no progress on its VM. The
        session stays `agent_starting` (the hub's start states only go forward); a VM of the workgroup other than the
        old one is booked for it (`avoid`) - from then on the journal of the old VM no longer speaks for it -, the
        guest session on the old VM is stopped, and steps 2-4 run on the new VM - the access resolved anew is stored
        before the guest session is created, as at a first start; the next transition from the journal names the new VM
        and that access. A new subagent is set up again the same way: it has its own empty workspace and may run on
        another VM than its parent (ADR-364 addendum 1; its request is completed by the subagent area as at its start).
        False (logged `start_restart_failed`) when that is not possible: a session of a test workgroup (its VM is its
        task's own), no other VM, or a failed step. A step that fails for a reason a new attempt cannot help
        (`FINAL_REASONS`: the organization's skill source, ADR-433 section 5; and every failure decided at the step
        `model`, `failure.model_step`: a required model the new VM's golden does not know, or a decision of the hub the
        model needs that it did not name, `decision_missing`) raises its `StartFailed`, so the caller ends the session
        with that reason and its details instead of a retry; so does a claim of an access outside the permitted provider
        families the hub did not answer (`access.CLAIM_UNANSWERED`, ADR-775 section 3), as `model_access_unavailable`
        (`_final`)."""
        env = self.env
        sid, old = session.id, session.vm_id
        if old is None or desired.vm_dedicated or await self._dedicated(old):
            env.line(f"start_restart_failed session_id={sid} code=not_movable")
            return False
        others = [row.id for row in await vm_records.of_workgroup(env.db, desired.wg_id) if row.id != old]
        try:
            row = await env.vms.ensure_vm(
                desired.org_id,
                desired.wg_id,
                session_id=sid,
                avoid=[old, *await self._lacking(desired, others)],
                task_id=desired.task_id,
                **vm_size_choice(desired),
                **vm_program(desired),
            )
        except RunnerError as exc:
            env.line(f"start_restart_failed session_id={sid} code={exc.code}")
            return False
        await stop_guest(env, sid, old)
        # the boot key the guest of the old VM reported is not the one of the guest this start goes to (ADR-538
        # section 3): none is known until the new guest's answer names one, also when this attempt fails before it
        await self._set(sid, boot_key=None)
        try:
            with access.attempt(env.context, sid):  # the proposal lives only for this attempt, as in `_steps`
                await self._restarted(row, desired)
        except StartFailed as exc:
            env.line(f"start_restart_failed session_id={sid} code={exc.reason}")
            if exc.reason == access.CLAIM_UNANSWERED:
                raise _final(exc) from exc
            if exc.reason in FINAL_REASONS or failure.model_step(exc.details):
                raise
            return False
        except RunnerError as exc:
            # a request amender refused (e.g. a child the subagent area no longer knows: `subagent_not_requested`)
            env.line(f"start_restart_failed session_id={sid} code={exc.code}")
            return False
        env.line(f"start_restarted session_id={sid} from_vm={old} vm_id={row.id}")
        return True

    async def _restarted(self, row: VmRow, desired: Desired) -> None:
        """Steps 2-4 of `restart` on the new VM `row`, inside the attempt that owns their proposal."""
        env = self.env
        sid = desired.session_id
        await self._holds_change(desired, row.id)
        async with await self._client(row) as guest:
            await self._check_guest(guest, desired)
            env.watch(row)
            choice, credential = await self._model(desired)
            choice = await known_model(env, desired, choice, row.id)  # for the guest of the new VM
            # the access is resolved anew (and claimed, ADR-775 section 3): stored before the guest session exists, as
            # a first start does, so the next transition names the access the session runs on
            await self._set(sid, model_access=choice.access, model_id=choice.model_id)
            reported = await self._create(guest, await self._request(desired, choice, vm_id=row.id), row.id)
            await self._provision(guest, sid, credential, reported, vm_id=row.id)

    async def _claim_again(self, sid: str, exc: StartFailed, attempt: int) -> bool:
        """The hub did not answer the claim of a start outside the permitted provider families
        (`access.CLAIM_UNANSWERED`, ADR-775 section
        3) on the claim's `attempt` and attempts are left: nothing was created yet (the claim comes before the guest
        session), so the steps are taken up again after a pause (`CLAIM_PAUSE_S`)."""
        if exc.reason != access.CLAIM_UNANSWERED or attempt >= CLAIM_ATTEMPTS:
            return False
        self.env.line(f"start_deferred session_id={sid} attempt={attempt} reason=claim_unanswered")
        await asyncio.sleep(CLAIM_PAUSE_S * attempt)
        return True

    async def _failed(self, sid: str, exc: Exception, timer: StartTimer, guest_made: bool) -> StartReport:
        reason = exc.reason if isinstance(exc, StartFailed) else UNEXPECTED
        details = exc.details if isinstance(exc, StartFailed) else None
        if not isinstance(exc, StartFailed):
            self.env.line(f"start_error session_id={sid} error={type(exc).__name__}")
        if guest_made:
            await self._stop_guest(sid)
        await self._fail(sid, reason, details)
        return StartReport(session_id=sid, started=False, reason=reason, path=timer.path, timer=timer)

    async def _set(self, session_id: str, **fields: object) -> None:
        async with self.env.transaction() as conn:
            await records.update(conn, session_id, **fields)

    async def _client(self, row: VmRow) -> GuestClient:
        try:
            return await self.env.client(row)
        except RunnerError:
            # token file or instance directory gone: the VM cannot be reached
            raise StartFailed("guest_unreachable") from None

    async def _dedicated(self, vm_id: str) -> bool:
        """The VM was made for one task of a test workgroup (ADR-112): its sessions never move to a shared VM - also a
        child the hub does not list yet, whose `Desired` names no `vm_dedicated` (review of ADR-364 addendum 1)."""
        row = await vm_records.get(self.env.db, vm_id)
        return row is not None and row.dedicated_task_id is not None

    async def _origin_vm(self, desired: Desired) -> str | None:
        """The VM of the session this one continues: the parent of a subagent, else the `resume_from` session."""
        origin = desired.parent_session_id or desired.resume_from
        if origin is None:
            return None
        async with self.env.transaction() as conn:
            found = await records.get(conn, origin)
        return None if found is None else found.vm_id

    async def _ensure_vm(self, desired: Desired, timer: StartTimer) -> VmRow:
        """The VM of the session (module docstring, step 1). When the hub names a guest change the session needs
        (`Desired.guest_change`: the terminal of the second program for a window), the workgroup's VMs whose guest
        lacks it are left out, and a VM made from a golden without it fails the start visibly
        (`combination_unavailable`): a session that cannot be used never starts."""
        env = self.env
        before = {row.id: row.state for row in await vm_records.of_workgroup(env.db, desired.wg_id)}
        avoid = await self._lacking(desired, before)
        pool = {row.id for row in await vm_records.live(env.db, "pool")}
        prefer = [vm for vm in (desired.vm_id_pref, await self._origin_vm(desired)) if vm is not None]
        try:
            row = await env.vms.ensure_vm(
                desired.org_id,
                desired.wg_id,
                session_id=desired.session_id,
                prefer=prefer,
                avoid=avoid,
                bond=Bond(desired.session_id, desired.task_id, desired.depth),
                task_id=desired.task_id,
                **vm_choice(desired),
            )
        except RunnerError as exc:
            reason = exc.code if exc.code in VM_REASONS else "vm_start_failed"
            raise StartFailed(reason, failure.vm_details(reason, exc.name)) from None
        except PoolTimeout:
            raise  # a busy store: the start takes the steps up again (`STORE_ATTEMPTS`)
        except Exception as exc:
            env.line(f"vm_error session_id={desired.session_id} error={type(exc).__name__}")
            raise StartFailed("vm_start_failed") from None
        # steps taken up again after a busy store keep the path the first run found (review of HOT-42: its VM is
        # booked and running by then, which would read as `running`)
        if timer.path is None and row.id in before:
            timer.path = "running" if before[row.id] == "running" else "restart"
        elif timer.path is None:
            timer.path = "pool" if row.id in pool else "clone"
        self.observe(desired.session_id, "vm")
        await self._holds_change(desired, row.id)
        return row

    async def _lacking(self, desired: Desired, vms: Iterable[str]) -> list[str]:
        """The VMs among `vms` whose guest lacks the guest change the hub named for the session; none without one."""
        change = desired.guest_change
        if change is None:
            return []
        return [vm for vm in vms if not await guest_features.holds_change(self.env.db, vm, change)]

    async def _holds_change(self, desired: Desired, vm_id: str) -> None:
        """`StartFailed` when the guest of `vm_id` lacks the guest change the hub named for the session."""
        change = desired.guest_change
        if change is not None and not await guest_features.holds_change(self.env.db, vm_id, change):
            raise StartFailed(COMBINATION_UNAVAILABLE, failure.change_details(change))

    async def _check_guest(self, guest: GuestClient, desired: Desired) -> None:
        try:
            health = await guest.health(timeout=HEALTH_TIMEOUT_S)
        except GuestError:
            raise StartFailed("guest_unreachable") from None
        if health.state != "assigned" or health.wg_id != desired.wg_id or health.org_id != desired.org_id:
            raise StartFailed("guest_unreachable")

    async def _model(self, desired: Desired, *, wait: bool = True) -> tuple[selection.Choice, dict[str, Any]]:
        """Access kind, model and credential of the session: what its access order names (`model.ordered`, ADR-818
        section 5); without an order the start fails (`access_order_missing`). An order the runner's own check
        refused is followed by the hub's next one: a start takes the time for it here, in the session's own task
        (`wait`, `ordered.resolve`) - also a start the start guard sets up again (`restart`), which runs in a
        background task of the session (`startguard.reconcile`: `service.schedule`), outside the reconcile engine. Only
        a resume, which runs inside reconcile steps (`prompts.resume`: `model_fallback`, `billing`, the delivery of a
        prompt), never waits (`wait` false, `ordered.attempt`): `OrderPending` tells it to come back with its next
        run."""
        try:
            resolved = await (ordered.resolve if wait else ordered.attempt)(self.env, desired)
        except access.ClaimUnanswered:
            raise StartFailed(access.CLAIM_UNANSWERED) from None  # tried again (`_start`, `prompts.resume`)
        except access.AccessRefused as exc:
            raise StartFailed(exc.reason) from None
        except ordered.Pending:
            raise OrderPending from None
        return resolved.choice, resolved.credential

    async def _context(self, desired: Desired, vm_id: str | None) -> str:
        """The context block for the guest of `vm_id`, the VM the request goes to: short lines for a guest with the
        change HARNESS-CORE, the former ones for an older guest."""
        env = self.env
        async with env.transaction() as conn:
            names = await self._names(conn, desired)
        if names.task is None or names.org is None:
            # the task.meta of a new task may still be on its way: one pull, never a wait
            with contextlib.suppress(Exception):
                await asyncio.wait_for(env.refresh_profiles(), REFRESH_TIMEOUT_S)
            async with env.transaction() as conn:
                names = await self._names(conn, desired)
        if names.task is None:
            names = await self._wiped_title(desired, names)
        log = env.book.log(desired.org_id)
        state = None if log is None else log.state
        return harness.session_context(
            names=names,
            state=state,
            org_id=desired.org_id,
            wg_id=desired.wg_id,
            task_id=desired.task_id,
            owner_id=desired.owner_id,
            limits=subagent_limits.values(subagent_limits.of(env.desired)),
            github=await harness.github_login(env.context, desired.owner_id),
            short=await guest_features.current_guest(env.db, vm_id, guest_features.HARNESS_CORE),
        )

    async def _wiped_title(self, desired: Desired, names: profiles.Names) -> profiles.Names:
        """A task this device wiped (ADR-776) and reopened: while the device keeps no `task.meta` of it since, the
        title the hub sends again, only into memory (`queries.refetch.latest_name`, which asks nothing for a task
        without a mark); one bounded try, never a failed start."""
        async with self.env.transaction() as conn:
            if await profiles.kept(conn, refetch.TITLE, desired.org_id, desired.task_id, scope_id=desired.wg_id):
                return names
        found = None
        with contextlib.suppress(Exception):
            found = await asyncio.wait_for(
                refetch.latest_name(
                    self.env.context,
                    org_id=desired.org_id,
                    wg_id=desired.wg_id,
                    task_id=desired.task_id,
                    kind=refetch.TITLE,
                ),
                REFRESH_TIMEOUT_S,
            )
        return names if found is None else replace(names, task=found)

    async def _names(self, conn: Any, desired: Desired) -> profiles.Names:
        return await profiles.names(
            conn,
            self.env.storage_key,
            org_id=desired.org_id,
            wg_id=desired.wg_id,
            task_id=desired.task_id,
            owner_id=desired.owner_id,
        )

    async def _request(self, desired: Desired, choice: selection.Choice, *, vm_id: str | None = None) -> dict[str, Any]:
        """The guest request of the start; `vm_id` names the VM it goes to when the record still names another one (a
        start set up again, `restart`), so the request amenders see the target VM, as on a resume that moved."""
        env = self.env
        async with env.transaction() as conn:
            session = await records.get(conn, desired.session_id)
        assert session is not None
        if vm_id is not None:
            session = replace(session, vm_id=vm_id)
        prompt: InitialPrompt | None = await env.first_prompt(env.context, session)
        request: dict[str, Any] = {
            "session_id": desired.session_id,
            "task_id": desired.task_id,
            "parent_session_id": desired.parent_session_id,
            "depth": desired.depth,
            "harness": {"context_markdown": await self._context(desired, session.vm_id)},
            # the first program's default models the hub decided (decisions/CLI-355.md decision 9)
            "model": await model_body(env, desired, choice, session.vm_id),
            # the hosted orchestrator's main session runs without a lifetime (`lifetime`, ADR-320 section 4); a child's
            # limits replace these (`subagents.controller`)
            "limits": await lifetime.limits(env, desired.session_id, desired.depth, session.vm_id),
            **program_fields(desired),
            # the task's open pull requests the hub knows, so a new VM's guest knows them (`pull_repos`)
            **await pull_repos.fields(env, desired.session_id, desired.depth, session.vm_id),
        }
        if prompt is not None:
            request["initial_prompt"] = prompt.body()
        for amender in env.amenders:
            await amender.amend(env.context, session, request)
        return request

    async def _create(self, guest: GuestClient, request: Mapping[str, Any], vm_id: str) -> str | None:
        """Create the guest session; keep the boot key its answer names in `runner.session.boot_key` (`boot_key`,
        `sessions.bootkey`, ADR-538 section 3) and return it for the relay form's grant (`_provision`), or None."""
        try:
            try:
                answer = await guest.create_session(request)
            except GuestRefused as refused:
                older = without_speaker(request, refused)
                if older is None:
                    raise
                await speaker.unsupported(self.env, vm_id, f"session_id={request['session_id']} channel=start")
                answer = await guest.create_session(older)
        except GuestUnreachable:
            raise StartFailed("guest_unreachable") from None
        except GuestError as error:
            details = failure.guest_details("create_session", error, restore=failure.restored_object(request))
            raise StartFailed(refusal_reason(error), details) from None
        if answer.get("state") != "sandbox_ready":
            raise StartFailed("sandbox_failed")
        reported = boot_key(answer)
        await self._set(str(request["session_id"]), boot_key=reported)
        return reported

    async def _provision(
        self,
        guest: GuestClient,
        session_id: str,
        credential: Mapping[str, Any],
        reported: str | None = None,
        *,
        vm_id: str,
    ) -> None:
        """Put the session's credential to its guest on `vm_id`, with the subscription record it was opened from for
        the usage of its requests (`model.served.marked`); the relay form (ADR-538 section 3a, `model.relay`) waits for
        the hub's grant for the boot key the guest `reported` (`sessions.bootkey`) first and fails the start
        `model_access_unavailable` without one.

        The stamp `model.ordered._resolved` proposed (`access.Provisions.proposed`) is taken here: without one nothing
        is sent and the start fails `model_access_unavailable` (no delivery without a holder to write ahead). It is
        published as installed (`Provisions.stamps`) only once the guest confirmed the delivery and its holder was
        kept; every other exit - a refusal, a lost answer, a failed record, a cancellation - leaves no stamp, so a
        renewal, a purge or a reprovisioning decides on the holder the session's row keeps (`access.held`), which the
        write-ahead made true for every outcome."""
        found = access.provisions(self.env.context)
        stamp = found.proposed.pop(session_id, None)
        found.stamps.pop(session_id, None)
        if stamp is None:
            raise StartFailed(access.UNAVAILABLE)
        holder = access.holder_of(stamp)
        try:
            if "relay" in credential:
                try:
                    credential = await relay.ready(self.env, session_id, credential, reported)
                except relay.NoGrant:
                    raise StartFailed(access.UNAVAILABLE) from None
            credential = await served.marked(self.env, session_id, vm_id, stamp, credential)
            # the write-ahead of every delivery (`access.before_delivery`, as `model.gateways._deliver`): the holder and
            # access kind the session's row keeps are true whatever the outcome - also when the guest takes it and the
            # daemon stops before its record, or the record fails; a renewal without a stamp compares with them
            # (`model.gateways._same_holder_kept`)
            before = await access.before_delivery(self.env, session_id, holder, stamp.access)
            try:
                answer = await guest.put_credential(session_id, credential)
            except GuestUnreachable:
                raise StartFailed("guest_unreachable") from None
            except GuestError as error:
                if credential_not_taken(error):
                    await access.after_refusal(self.env, session_id, before, holder, stamp.access)
                raise StartFailed("sandbox_failed", failure.guest_details("credential", error)) from None
            if "relay" in credential and not await relay.answered(self.env, session_id, answer):
                # the guest's control process started again between the answer and the provisioning: a new key, a new
                # grant
                raise StartFailed(access.UNAVAILABLE)
            await access.keep_held(self.env, session_id, holder, stamp.access)
        except BaseException:
            found.stamps.pop(session_id, None)  # nothing confirmed is installed: the row's holder decides
            raise
        found.stamps[session_id] = stamp
        orders.provisioned(self.env.context, session_id, stamp.operator, self.env.wall())

    async def _stop_guest(self, session_id: str) -> None:
        with contextlib.suppress(Exception):
            await stop_guest(self.env, session_id)
