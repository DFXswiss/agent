"""Prompt delivery to the sessions of this device (05-runner.md sections 2.2 step 6, 6.2, 6.3; 03-api.md sections
4.6.3, 6.1 and 7.1; 02-data-model.md section 4 `prompt_delivery`; ADR-016, ADR-025).

`Deliverer` (one per daemon, `deliverer_for(context)`) owns every prompt from the hub's routing to the guest:

- **Routing** (`apply_desired`, `hinted`, `route_one`): the hub names the session of each prompt in `pending_prompts`
  of `GET /v1/device/state` (reconcile step 60) and in the `prompt` hint. Each routing is checked against the stored,
  verified prompt event (`verify.check_route`) and recorded as a `prompt_delivery` row (`queue.route`). A prompt the
  device has not pulled yet is fetched by its own key (`inbox.pull.Inbox.fetch`, the inbox's checks and consumer),
  whatever events of other sessions lie before it and while a pull runs: at or below the position this device began its
  scope at (ADR-538 section 6a: it loaded no history) as exactly that event, above the scope's cursor together with the
  earlier prompts of its task the pull has not reached either, in their order, so a prompt never overtakes one of its
  task. Only one that a fetch did not bring triggers an inbox pull;
  when the scope's cursor passed its `scope_seq` and it is still missing, the inbox
  refused it, and so is the routing (`prompt_unverified`). A fetch that fails (the hub, a check that waits) refuses
  nothing: it is said (`route_fetch_failed`) and the routing comes again. The hub's `delivered_prompt_event_ids`
  are adopted first (`queue.adopt_delivered`): after a store wipe they are never delivered again. A routing that
  cannot take effect yet is never silent (a session waiting in `prompt_delivering` for it must have a reason in the
  log): `route_elsewhere` (the row stays with another session - `holder`, `holder_state`, `row_state`) and
  `route_waiting` (the event is not pulled yet: its scope's `cursor` is below `seq`), each once per prompt, session
  and daemon; the routing comes again with every reconcile (30 s) and takes effect as soon as it can.
- **Order** (`advance`): per session one lock and strictly the `scope_seq` order of the open rows; the next prompt
  waits until the previous one is accepted or ended (`refused`/`failed`). A head prompt waits up to `HOLD_S` for an
  earlier stored prompt of its task that is not routed yet (a lost hint), so it is not overtaken. A routed prompt
  older than one the task already handed to a guest is stale and refused (`prompt_stale`); a prompt of a final row
  is never delivered again - except the interrupted instruction of a lost session, routed to its successor named in
  the device state's `failovers` (ADR-087 section 3.4, `queue.route`), and the instruction of a turn cut for a move,
  routed to the next session of an entry with `cut`, on this device or another (ADR-631 section 6 step 4) -; a write
  never reopens a final row (the
  journal may end a row at any time). While the hub's priority-1 order "fix merge conflicts" (ADR-1088 section 6,
  `github.autofix`) is handed to a session's guest and not accepted, no prompt of a person that was not handed yet is
  handed to that session (`PRIORITY_OPEN`): the fix goes first, the person's prompt follows its turn.
- **Rounds** (`run_once`, `loop`): every wake-up and every `PERIOD_S` the loop gives each session with an open row a
  delivery task of its own (`running`, at most one per session) and waits for them at most `PERIOD_S`; the idle
  suspension leaves a session whose lock another holder has. A slow session - a resume that starts a VM or restores a
  checkpoint (up to `guestlink.client.RESTORE_CREATE_TIMEOUT_S`), a lock a wake, a monitor run or the conflict watch
  holds - therefore holds back only its own prompts. Before (2026-12-15) the round waited for every session's
  `advance` and the next round began only after the slowest: prompts to idle sessions of other tasks on the same
  device waited almost five minutes and looked lost (`task prompt` answered, `diagnose` said `task_running`).
- **Queue of the hub** (ADR-083 section 3, `prompt_queue` of the device state, `hub_queue.py`): `via_agent` (also
  from the `prompt` hint) is kept with the routed rows in the routing's transaction (`queue.mark_via_agent`); every
  event of `withdrawn` is withdrawn (`withdraw`): a row still `pending` becomes `withdrawn`, a prompt without a row
  is remembered so that its routing ends `withdrawn` at once, a row `registered` or later is delivered. Each
  withdrawal is reported once as outbox audit `session.prompt_withdrawn` (target the event), in the one ordered
  outbox before the acceptance of any later prompt.
- **Sender line** (ADR-083 section 1, `speaker.py`): every prompt handed to a guest carries the line of its verified
  author (`speaker`, also the first prompt of a start). An older guest refuses the unknown field with
  `400 request_invalid` (the line passed the contract, so nothing else can be meant): the same registration is sent
  once more without it, logged and reported once per VM (`speaker.register`).
- **Hand-over by session state**:
  * `idle`, `prompt_delivering` (a start without initial prompt): write-ahead `registered`, decrypt into memory,
    `POST /v1/sessions/{id}/prompts` (hash registered first, the guest then types it), `typed`;
  * `working` (a main session in a turn, `WORKING`): the same hand-over at once. A turn can last hours (the agent
    waits for test runs and subagents), and an instruction that waited for its end never arrived, also not a stop
    (observed 2026-12-02). The guest holds the prompt until the turn ends (`agent_guest.delivery`: a `working`
    session is waited for) and meanwhile tells the agent in every tool answer that an instruction waits, so it ends
    its turn (`agent_guest.waiting`); an interrupt ends the turn at once and the guest types the prompt without a
    round trip through the runner. Only the head goes over: the next prompt still waits for its acceptance, and a
    prompt held by the guest can no longer be withdrawn (`withdraw`). Only a guest that knows this gets it
    (`guest_features.INSTRUCTION_WAITING`); an older one gets the prompt when the turn ends, as before. A row the
    guest held when its session was suspended (a credit or model pause, a device restart) goes back to `registered`
    and is handed over again in whatever state the resumed session is - also `working` on the pause's own
    continuation (`typed` and `suspended`). A `typed` row of a `resuming` session is the one its resume has just
    handed over and is not handed over again at once (a resume and a second hand-over would say it twice); such a
    session stays `resuming` until the guest accepts the prompt, so a row still `typed` after `TYPED_RETRY_S` is
    resumed and handed over again with the same prompt ID, which the guest takes only once;
  * `suspended`, `resuming`: `resume.Resumer` (`--resume`), then as above;
  * the start states before `prompt_delivering`: wait (woken by the next `session.state`);
  * `stopping`, `stopped`, `failed`: nothing; the rows move with the hub's next routing to a new session;
  * in every state, a hosted orchestrator's session whose tools are not back in its present VM: the row waits
    (`orchestrator_held`, `orchestrator.gate`), within the time the hub sets.

  The initial prompt of a start goes on the agent's command line (`first.py`, channel `start`); it is never sent
  again while the start runs. A prompt with attachments (ADR-109) never goes on the command line: the session starts
  without it and the delivery hands it over like a follow-up.
- **Attachments** (`attachments.py`): before a prompt that names files is registered, its files are downloaded from
  the hub, checked against the verified references, decrypted and imported into `attachments/<event id>/` of the
  workspace; the typed text names their paths. A hub that cannot be reached backs off like a guest; a file that is
  missing or does not verify refuses the prompt (`prompt_unreadable`).
- **Results** (`session_state.py`): `prompt_accepted` -> `accepted`; `prompt_refused` `delivery_failed` -> `failed`
  plus a `session.status` event with the event ID (a session that never accepted its first prompt fails
  `delivery_failed`).
- **Retries without a second delivery**: a guest that cannot be reached leaves the row `registered`; it is sent
  again with the same `prompt_id` after a backoff (1 s doubling to 30 s per session). The guest's registry is keyed by
  `prompt_id` and accepts each registration once, its queue takes a `prompt_id` once, and an accepted one answers
  `state_conflict`; so a repeat never types or accepts a prompt twice. A row `typed` whose session is ready again
  without a result after `TYPED_RETRY_S` (the guest's in-memory queue was lost with a restart of its control
  process) is sent again the same way.
- **Resumed for nothing** (`rest_resuming`): a session resumed for a prompt stays `resuming` until the guest accepts
  it. When that prompt falls away - refused, withdrawn or routed elsewhere - the session is `idle` once its agent is
  ready, or `suspended` again when no request went to a guest, `resume.REST_S` later (`resume.Resumer.rest`).
- **Idle -> suspend** (`suspend_idle`): a main session `idle` (or `prompt_delivering` without an open prompt: it
  started without a prompt and waits in its terminal, KONZEPT E-56; one woken for a terminal is `idle` once ready,
  `sessions.journal`) for `decisions.idle.session_s` gets the
  guest control action `suspend` (unit stopped, directories and transcript kept) and becomes `suspended`. Idle times
  are kept in memory; after a daemon restart a session counts as idle from the first time it is seen. `pause` does
  the same at once for the idle sessions of a VM that moves to the newest golden (HOT-38, `prompts/vm_retire.py`).
  Neither touches a session a person's terminal is attached to (`terminal.attached`, KONZEPT E-56).
- **One model per session** (ADR-791, replacing the switch of ADR-641 section 3): a session runs the model it is bound
  to until it ends. A changed or cleared task model, like a changed personal default, never suspends or switches a
  running session; it applies to the task's next main session.
- **Wake for a terminal** (`wake_session`): a person opens the window of a suspended main session
  (`terminal.attach`): it is resumed without a prompt, as for a prompt but with nothing to deliver; the person's
  terminal attaches once its pane is there.
- **Files into the window** (`place_files`): files a person dragged or pasted into the window of a session, a main
  session's or a subagent's (a `terminal.attach` follow-up, ADR-544) are fetched, checked and opened like the files of
  a prompt and imported into `attachments/window-<follow-up id>/` of the workspace; the window types their paths into
  the pane.
- **Controls** (`control`, from the hint `session.control`): `interrupt` -> guest `interrupt` (`Escape`); `stop` ->
  the session area's stop. The stop of a child session (`depth` > 0) is not carried out from the hint, which says only
  that it stops: a reconcile run begins at once (`stop_child`), and its step of the subagents stops the child as the
  device state lists it - at once, or, for an end the hub orders with `end_keeps_jobs`, once no job runs that the end
  would end (`subagents.turns.Turns.end_ordered`, ADR-088 amendment PR-5819). Nothing else of the runner reaches a
  pane (ADR-016); a person's terminal does (E-56). The
  hint may be lost (2026-12-03), so neither depends on it: a stop the hub accepted lists the session `stopping`, which
  the session area's reconcile stops, and an interrupt that has not taken effect is named in the device state
  (`interrupt_at`, `interrupts`) and carried out once.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import re
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from psycopg import AsyncConnection

from agent_guest.sandbox import unit
from agent_runner.billing import pause
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.inbox.pull import FetchFailed, Inbox, inbox_for, load_cursors
from agent_runner.orchestrator import gate, moves
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.orgs import audit
from agent_runner.orgs.keys import load_scope_key
from agent_runner.prompts import attachments, hub_queue, queue, speaker
from agent_runner.prompts.attachments import AttachmentFetcher
from agent_runner.prompts.resume import RESUMED, Resumer, listed, vm_running
from agent_runner.prompts.verify import STALE, Opened, PromptRefused, check_route, open_prompt
from agent_runner.reconcile import wire
from agent_runner.sessions import lifetime, records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.extensions import InitialPrompt
from agent_runner.sessions.failover import failover_of
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.stop import stop_guest
from agent_runner.subagents import guest_features
from agent_runner.sync.hints import MAX_SKEW_S
from agent_runner.terminal import attached

ATTRIBUTE = "prompt_deliverer"
PERIOD_S = 5.0
TYPED_RETRY_S = 150.0
"""Longer than the guest's wait for a ready TUI (120 s) plus its acceptance window (10 s)."""
PRIORITY_OPEN = (
    "SELECT EXISTS (SELECT 1 FROM runner.platform_prompt WHERE session_id = %s AND priority IS NOT NULL"
    " AND accepted_at IS NULL AND hold_until > now())"
)
"""A priority-1 platform prompt of the session waits for its agent (`Deliverer._behind_fix`): a person's prompt not
handed yet waits behind it, until the end of the hold the hub set on its order (`hold_until`, from the order's
`hold_s`, `github.autofix`; the device sets no time of its own, E-76). A prompt the guest did not type by then
(withdrawn, refused) holds nobody's prompt longer; one the guest holds for a working session keeps its place ahead of
later prompts in the guest's own queue (`first`)."""
HOLD_S = 60.0
"""How long a prompt waits for an earlier prompt of its task that is stored but not routed yet (a lost hint; the next
reconcile, every 30 s, routes it) before it is delivered anyway."""
BACKOFF_MIN_S = 1.0
BACKOFF_MAX_S = 30.0
REFRESH_TIMEOUT_S = 2.0
NOTED_MAX = 10_000
"""Routings the daemon remembers having said (`Deliverer._note`), like the inbox's memory of handled events."""
UNVERIFIED = "prompt_unverified"
GUEST_REFUSED = "prompt_guest_refused"
SENDABLE = frozenset({"idle", "prompt_delivering"})
WORKING = "working"
"""A main session in a turn: its next prompt is handed to the guest at once, which holds it until the turn ends and
tells the agent in its tool answers that an instruction waits (module docstring)."""
RESUMABLE = frozenset({"suspended", "resuming"})
SUSPENDABLE = frozenset({"idle", "prompt_delivering"})
"""States of a main session without an open prompt that `suspend_idle` suspends after the idle time (module
docstring)."""
WAITING_TERMINAL = guest_features.Change("ADR-544")
"""The guest change that suspends a session waiting in its terminal (`prompt_delivering`); an older guest refuses it."""
ENDED = frozenset({"stopping", "stopped", "failed"})
CONTROL_ACTIONS = frozenset({"interrupt", "stop"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


@dataclass(frozen=True)
class Routing:
    """One entry of `pending_prompts` (03-api.md section 6.1)."""

    task_id: str
    session_id: str
    scope_id: str
    scope_seq: int
    event_id: str


def parse_pending(desired: Mapping[str, Any]) -> list[Routing]:
    found = []
    for item in wire.array(desired.get("pending_prompts", []), "pending_prompts"):
        data = wire.obj(item, "pending_prompts")
        if set(data) != {"task_id", "session_id", "scope_id", "scope_seq", "event_id"}:
            raise wire.ResponseInvalid("pending_prompts")
        found.append(
            Routing(
                task_id=wire.uuid_text(data["task_id"], "pending_prompts"),
                session_id=wire.uuid_text(data["session_id"], "pending_prompts"),
                scope_id=wire.uuid_text(data["scope_id"], "pending_prompts"),
                scope_seq=wire.seq(data["scope_seq"], "pending_prompts", 1),
                event_id=wire.uuid_text(data["event_id"], "pending_prompts"),
            )
        )
    return sorted(found, key=lambda item: (item.session_id, item.scope_seq))


def parse_interrupts(desired: Mapping[str, Any]) -> dict[str, float]:
    """`interrupt_at` of the desired sessions as Unix seconds by session ID (an older hub sends none); a malformed one
    fails the step like any malformed field of the device state."""
    found: dict[str, float] = {}
    for item in wire.array(desired.get("sessions", []), "sessions"):
        data = wire.obj(item, "sessions")
        at = data.get("interrupt_at")
        if at is None:
            continue
        if not isinstance(at, str) or not _TIME_RE.fullmatch(at):
            raise wire.ResponseInvalid("sessions")
        try:
            moment = datetime.strptime(at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
        except ValueError:  # the form of a time, but no time (month 13, hour 25)
            raise wire.ResponseInvalid("sessions") from None
        found[wire.uuid_text(data.get("session_id"), "sessions")] = moment.timestamp()
    return found


def parse_delivered(desired: Mapping[str, Any]) -> dict[str, list[str]]:
    data = wire.obj(desired.get("delivered_prompt_event_ids", {}), "delivered_prompt_event_ids")
    return {
        wire.uuid_text(session_id, "delivered_prompt_event_ids"): [
            wire.uuid_text(event_id, "delivered_prompt_event_ids")
            for event_id in wire.array(event_ids, "delivered_prompt_event_ids")
        ]
        for session_id, event_ids in data.items()
    }


class Deliverer:
    def __init__(
        self,
        env: SessionEnv,
        *,
        idle_seconds: float | Callable[[], float],
        stop: Callable[[str], object] | None = None,
        stop_child: Callable[[], object] | None = None,
        attachments: AttachmentFetcher | None = None,
    ) -> None:
        self.env = env
        self._idle_seconds = idle_seconds
        self.stop = stop
        """Schedules the stop of a session (the session area's `schedule_stop`) for the control hint `stop`."""
        self.stop_child = stop_child
        """Begins the reconcile run that stops a child session as the device state lists it (module docstring,
        Controls); None (a test without an engine): a child is stopped like a main session."""
        self.attachments = attachments
        """Fetches the files a prompt names (ADR-109); None (a test without a hub): such a prompt waits (backoff)."""
        self.resumer = Resumer(env)
        self.trigger = asyncio.Event()
        self.locks: dict[str, asyncio.Lock] = {}
        self.wanted: dict[str, int] = {}
        """Sessions a prompt waits for the lock of (`wanting`: `advance`, the Telegram bridge's resume), with the number
        of waiting calls: every reader of `wanted` gives way to them (review of HOT-43; the holders of the lock: the
        conflict watch's notice `watch._hand`, the obligation's instruction `obligations.notify`, a ping's wake
        `pings.wake`, and the mode drivers; the hand-over of the hub's fix order `autofix.deliver` holds it on purpose
        without giving way, autofix.py:19; the moved-target check no longer runs here, the hub runs it since ADR-1316
        P9b, `agent_hub.movedtarget`)."""
        self.idle_since: dict[str, float] = {}
        self.not_before: dict[str, float] = {}
        self.delays: dict[str, float] = {}
        self.stops: set[str] = set()
        self.refused: set[tuple[str, str]] = set()
        self.noted: set[tuple[str, str, str]] = set()
        """`(kind, event, session)` of the routings said once: `elsewhere` and `missing` (`_note`)."""
        self.interrupted: dict[str, float] = {}
        """Per session the device time of the last interrupt this daemon carried out (`control`, `interrupts`)."""
        self.running: dict[str, asyncio.Task[None]] = {}
        """Per session the delivery task of the loop (`run_once`, module docstring "Rounds"): at most one per session,
        and one that is slow holds back no other session."""

    # -- small helpers -------------------------------------------------------------------------------------------

    def wake(self) -> None:
        self.trigger.set()

    def lock(self, session_id: str) -> asyncio.Lock:
        return self.locks.setdefault(session_id, asyncio.Lock())

    def line(self, text: str) -> None:
        self.env.log(f"runner.prompts {text}")

    def backoff(self, session_id: str) -> None:
        """The session's next resume or hand-over waits (`not_before`), twice as long as the last time; also after a
        resume of the Telegram bridge that answered `retry` (`telegram.inbound`)."""
        delay = self.delays.get(session_id, BACKOFF_MIN_S / 2) * 2
        delay = min(max(delay, BACKOFF_MIN_S), BACKOFF_MAX_S)
        self.delays[session_id] = delay
        self.not_before[session_id] = self.env.clock() + delay

    def backing_off(self, session_id: str) -> bool:
        """The session waits for its backoff (`backoff`): nothing resumes it or hands it a prompt yet."""
        return self.env.clock() < self.not_before.get(session_id, 0.0)

    def _settled(self, session_id: str) -> None:
        self.delays.pop(session_id, None)
        self.not_before.pop(session_id, None)

    async def reject(self, conn: AsyncConnection[Any], code: str, event_id: str, session_id: str) -> None:
        """Audit a refused prompt once per (event, session) and daemon."""
        if (event_id, session_id) in self.refused:
            return
        self.refused.add((event_id, session_id))
        await audit.reject(
            self.env.context,
            cast(Any, self.env.outbox),
            conn,
            source="event",
            code=code,
            target_kind="event",
            target_id=event_id,
        )

    async def _refuse(
        self, conn: AsyncConnection[Any], session: LocalSession, event_id: str, code: str, expected: Sequence[str]
    ) -> None:
        """Refuse the session's row (from a state of `expected`) and audit it - only while the row is still this
        session's: one the hub routed to another session meanwhile is that session's to deliver (`queue.set_state`)."""
        if await queue.set_state(conn, event_id, "refused", expected=expected, session_id=session.id):
            await self.reject(conn, code, event_id, session.id)

    # -- observations (journal) ----------------------------------------------------------------------------------

    def observe(self, session_id: str, state: str) -> None:
        """A session's state from the journal: idle times and a wake-up for the next prompt."""
        if state == "idle":
            self.idle_since[session_id] = self.env.clock()
        else:
            self.idle_since.pop(session_id, None)
        self.wake()

    def stop_later(self, session_id: str) -> None:
        """The guest session of a session that failed in a journal transaction is stopped by the loop."""
        self.stops.add(session_id)
        self.wake()

    # -- routing -------------------------------------------------------------------------------------------------

    async def route_one(self, conn: AsyncConnection[Any], routing: Routing) -> str:
        """Record one routing: the row state, `missing` (event not stored), `unknown_session` or `refused`.

        A prompt whose delivery is final needs no stored event: after the retention removed it (decisions KOR-03) a
        routing of it again answers the final state, never `missing`."""
        prompt = await queue.event(conn, routing.event_id)
        if prompt is None:
            known = await queue.delivery(conn, routing.event_id)
            return known.state if known is not None and known.state in queue.FINAL else "missing"
        session = await records.get(conn, routing.session_id)
        if session is None:
            # not started on this device (yet): the start asks for its first prompt itself
            return "unknown_session"
        try:
            check_route(
                prompt, session, task_id=routing.task_id, scope_id=routing.scope_id, scope_seq=routing.scope_seq
            )
        except PromptRefused as refused:
            await self.reject(conn, refused.code, routing.event_id, routing.session_id)
            return "refused"
        failover = failover_of(self.env.desired, routing.session_id)
        found = await queue.route(
            conn, prompt, routing.session_id, failover_from=None if failover is None else failover.from_session
        )
        if found == "elsewhere":
            await self._elsewhere(conn, routing)
        return found

    def _note(self, kind: str, routing: Routing) -> bool:
        """True the first time this daemon notes `kind` for the routing's prompt and session (one log line each). The
        memory is bounded (`NOTED_MAX`, then it starts over: a routing still waiting is said once more)."""
        key = (kind, routing.event_id, routing.session_id)
        if key in self.noted:
            return False
        if len(self.noted) >= NOTED_MAX:
            self.noted.clear()
        self.noted.add(key)
        return True

    async def _elsewhere(self, conn: AsyncConnection[Any], routing: Routing) -> None:
        """The hub routes a prompt to a session while its row stays with another one: said once (module docstring,
        "Routing") with the holder, the holder's state here and the row's state. The routing comes again with every
        reconcile and moves the row as soon as `queue.route` allows it."""
        if not self._note("elsewhere", routing):
            return
        row = await queue.delivery(conn, routing.event_id)
        assert row is not None  # `queue.route` wrote or kept it in this transaction
        holder = await records.get(conn, row.session_id)
        self.line(
            f"route_elsewhere session_id={routing.session_id} event_id={routing.event_id} holder={row.session_id}"
            f" holder_state={'unknown' if holder is None else holder.state} row_state={row.state}"
        )

    async def _route_all(self, routings: list[Routing], via_agent: frozenset[str]) -> list[Routing]:
        missing = []
        async with self.env.transaction() as conn:
            for routing in routings:
                if await self.route_one(conn, routing) == "missing":
                    missing.append(routing)
            if via_agent:
                await queue.mark_via_agent(conn, via_agent)
        return missing

    async def refresh(self) -> None:
        """One inbox pull, bounded (a prompt routed before it was pulled)."""
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.env.refresh_profiles(), REFRESH_TIMEOUT_S)

    @staticmethod
    def _ahead(inbox: Inbox, task_id: str, scope_id: str, *, cursor: int, seq: int) -> Coroutine[Any, Any, int]:
        """The prompts of the task above the scope's cursor up to `seq`, in their order (module docstring)."""
        return inbox.fetch(scope_id, ("prompt",), task=task_id, after=cursor, upto=seq, ahead=True)

    async def _fetch(self, missing: list[Routing]) -> set[str]:
        """Fetch each missing prompt by its own key (module docstring); the event IDs whose fetch failed, each said
        (`route_fetch_failed`). Bounded like the pull of `refresh` (`REFRESH_TIMEOUT_S`): a hub that does not answer
        never holds up the reconcile step; the routing comes again."""
        inbox = inbox_for(self.env.context) if self.env.context is not None else None
        failed: set[str] = set()
        if inbox is None:
            return failed
        async with self.env.transaction() as conn:
            cursors = await load_cursors(conn, sorted({routing.scope_id for routing in missing}))
        for routing in sorted(missing, key=lambda found: (found.scope_id, found.scope_seq)):
            scope_id, seq, cursor = routing.scope_id, routing.scope_seq, cursors[routing.scope_id]
            if seq > cursor:
                fetch = self._ahead(inbox, routing.task_id, scope_id, cursor=cursor, seq=seq)
            else:
                fetch = inbox.fetch(scope_id, ("prompt",), after=seq - 1, upto=seq, limit=1)
            try:
                await asyncio.wait_for(fetch, REFRESH_TIMEOUT_S)
            except (FetchFailed, TimeoutError) as exc:
                failed.add(routing.event_id)
                self.line(
                    f"route_fetch_failed session_id={routing.session_id} event_id={routing.event_id}"
                    f" scope={routing.scope_id} seq={routing.scope_seq} error={str(exc) or type(exc).__name__}"
                )
        return failed

    async def _unverified(self, missing: list[Routing], failed: set[str] | frozenset[str] = frozenset()) -> None:
        """Routings of events the inbox passed without storing (refused or unreadable): refused, audited. One the inbox
        has not reached yet (its scope waits, for example for a key: `runner.inbox key_waiting`), or whose fetch failed
        (`failed`, said by `_fetch`), is routed again with the next reconcile."""
        async with self.env.transaction() as conn:
            cursors = await load_cursors(conn, sorted({routing.scope_id for routing in missing}))
            for routing in missing:
                if cursors[routing.scope_id] >= routing.scope_seq:
                    if routing.event_id not in failed:
                        await self.reject(conn, UNVERIFIED, routing.event_id, routing.session_id)
                elif self._note("missing", routing):
                    self.line(
                        f"route_waiting session_id={routing.session_id} event_id={routing.event_id}"
                        f" scope={routing.scope_id} seq={routing.scope_seq} cursor={cursors[routing.scope_id]}"
                    )

    async def route(self, routings: list[Routing], via_agent: frozenset[str] = frozenset()) -> None:
        missing = await self._route_all(routings, via_agent)
        failed: set[str] = set()
        if missing:  # by their own keys first: this waits for no event of another session
            failed = await self._fetch(missing)
            missing = await self._route_all(missing, via_agent)
        if missing:  # the pull may begin the scope or bring its key
            await self.refresh()
            missing = await self._route_all(missing, via_agent)
        if missing:
            failed = await self._fetch(missing)
            missing = await self._route_all(missing, via_agent)
        if missing:
            await self._unverified(missing, failed)

    async def apply_desired(self, desired: Mapping[str, Any]) -> None:
        """Reconcile step 60: the delivered list, then the routings of `pending_prompts` (with `via_agent`), then the
        withdrawals of `prompt_queue`; wakes the delivery."""
        delivered = parse_delivered(desired)
        routings = parse_pending(desired)
        via_agent, withdrawn = hub_queue.parse(desired)
        interrupts = parse_interrupts(desired)
        async with self.env.transaction() as conn:
            adopted = await queue.adopt_delivered(conn, delivered)
        if adopted:
            self.line(f"delivered_adopted count={adopted}")
        await self.route(routings, via_agent)
        if withdrawn:
            await self.withdraw(withdrawn)
        await self.interrupts(interrupts)
        self.wake()

    async def interrupts(self, wanted: Mapping[str, float]) -> None:
        """The interrupts of the device state (`interrupt_at` of a desired session: one the hub accepted that has not
        taken effect, `agent_hub.sessions.controls`), carried out also when their hint `session.control` never
        arrived. Each is carried out once and never against a later turn: not when this daemon interrupted the session
        at or after that time already (by the hint), not when the guest accepted a prompt since (a new turn - after a
        restart of the daemon, too: `queue.last_accepted`; a prompt only handed over and held for the running turn
        does not count), both within the clock skew the runner accepts (`sync.hints.MAX_SKEW_S`: a turn a person
        interrupts within that time of its start is not interrupted again here, and `session show` names it), and only
        while the session works here - one that is idle here already ended its turn, and its report is on its way to
        the hub. One that failed is tried again with the next reconcile."""
        for session_id in [known for known in self.interrupted if known not in wanted]:
            del self.interrupted[session_id]  # nothing to carry out any more: forgotten
        for session_id, asked in sorted(wanted.items()):
            since = asked - MAX_SKEW_S
            if self.interrupted.get(session_id, float("-inf")) >= since:
                continue
            async with self.env.transaction() as conn:
                session = await records.get(conn, session_id)
                accepted = await queue.last_accepted(conn, session_id)
            if session is None or session.state != WORKING:
                continue
            if accepted is not None and accepted.timestamp() >= since:
                continue
            if await self.control(session_id, "interrupt"):
                self.line(f"interrupt_taken session_id={session_id} at={records.time_text(asked)}")

    async def withdraw(self, event_ids: frozenset[str]) -> None:
        """Withdraw the prompts of `prompt_queue.withdrawn` (module docstring); each one reported once."""
        async with self.env.transaction() as conn:
            for event_id in sorted(event_ids):
                done = await queue.withdraw(conn, event_id)
                if done is False:
                    continue
                if isinstance(done, queue.Delivery):
                    task_id, session_id = done.task_id, done.session_id
                else:
                    stored = await queue.event(conn, event_id)
                    task_id, session_id = (None if stored is None else stored.task_id), None
                item: dict[str, Any] = {
                    "action": "session.prompt_withdrawn",
                    "result": "ok",
                    **_known(task_id=task_id, session_id=session_id),
                    "target_kind": "event",
                    "target_id": event_id,
                    "detail": {},
                }
                await self.env.outbox.enqueue(conn, "audit", item)
                self.line(f"withdrawn event_id={event_id} routed={int(session_id is not None)}")

    async def hinted(self, session_id: str, scope_id: str, scope_seq: int, *, via_agent: bool = False) -> None:
        """The `prompt` hint: fetch the event at `(scope_id, scope_seq)` with the earlier prompts of the session's task
        (module docstring), or pull when that did not bring it, then route it to the session (`via_agent`: the hub
        received it from its author's agent)."""
        async with self.env.transaction() as conn:
            prompt = await queue.event_at(conn, scope_id, scope_seq)
            session = await records.get(conn, session_id)
            cursor = (await load_cursors(conn, [scope_id]))[scope_id]
        inbox = inbox_for(self.env.context) if self.env.context is not None else None
        if prompt is None and session is not None and inbox is not None and scope_seq > cursor:
            with contextlib.suppress(FetchFailed, TimeoutError):  # the pull below tries it, then every reconcile
                fetch = self._ahead(inbox, session.task_id, scope_id, cursor=cursor, seq=scope_seq)
                await asyncio.wait_for(fetch, REFRESH_TIMEOUT_S)
            async with self.env.transaction() as conn:
                prompt = await queue.event_at(conn, scope_id, scope_seq)
        if prompt is None:
            await self.refresh()
            async with self.env.transaction() as conn:
                prompt = await queue.event_at(conn, scope_id, scope_seq)
        if prompt is None:
            self.line(f"hint_event_missing scope={scope_id} seq={scope_seq}")
            return
        routing = Routing(prompt.task_id, session_id, scope_id, scope_seq, prompt.event_id)
        await self.route([routing], frozenset({prompt.event_id}) if via_agent else frozenset())
        self.wake()

    # -- first prompt of a start ---------------------------------------------------------------------------------

    async def first_prompt(self, session: LocalSession) -> InitialPrompt | None:
        """The head prompt routed to a new main session with its sender line, handed over with the start (channel
        `start`)."""
        if session.depth != 0:
            return None
        desired = self.env.desired
        if desired is not None:
            with contextlib.suppress(ValueError):
                await self.apply_desired(
                    {
                        **desired,
                        "pending_prompts": [
                            routing.__dict__ for routing in parse_pending(desired) if routing.session_id == session.id
                        ],
                    }
                )
        async with self.lock(session.id):
            while True:
                async with self.env.transaction() as conn:
                    rows = await queue.open_rows(conn, session.id)
                    head = rows[0] if rows else None
                    if head is None or head.state != "pending":
                        return None
                    try:
                        opened = await self._checked_prompt(conn, session, head)
                    except PromptRefused:
                        continue
                    if opened.attachments:
                        # the files must be in the workspace before the agent reads the prompt: the session starts
                        # without it and the delivery imports them and types it (ADR-109 section 5)
                        self.line(f"first_prompt_deferred session_id={session.id} event_id={head.event_id}")
                        return None
                    text = opened.text
                    if not await queue.set_state(
                        conn,
                        head.event_id,
                        "registered",
                        expected=("pending",),
                        channel="start",
                        attempt=True,
                        session_id=session.id,
                    ):
                        # withdrawn meanwhile (a concurrent reconcile): never handed over
                        continue
                    line = await speaker.for_prompt(
                        conn,
                        self.env.storage_key,
                        head.event_id,
                        text,
                        via_agent=head.via_agent,
                        channel=opened.channel,
                    )
                self.line(f"first_prompt session_id={session.id} event_id={head.event_id}")
                return InitialPrompt(prompt_id=head.event_id, text=text, speaker=line)

    async def _checked_prompt(self, conn: AsyncConnection[Any], session: LocalSession, head: queue.Delivery) -> Opened:
        """Stale check and the opened prompt of a pending head; a refusal is recorded (`refused`, audit)."""
        try:
            if head.task_id is None or head.scope_seq is None:
                raise PromptRefused(STALE)
            if await queue.handed_after(conn, head.task_id, head.scope_seq):
                raise PromptRefused(STALE)
            prompt = await queue.event(conn, head.event_id)
            assert prompt is not None
            return await open_prompt(conn, self.env.storage_key, prompt)
        except PromptRefused as refused:
            await self._refuse(conn, session, head.event_id, refused.code, queue.OPEN)
            self.line(f"refused session_id={session.id} event_id={head.event_id} code={refused.code}")
            raise

    # -- delivery ------------------------------------------------------------------------------------------------

    async def advance(self, session_id: str) -> None:
        """Hand the session's next prompt to the guest when its state allows it (see the module docstring)."""
        if self.backing_off(session_id):
            return
        async with self.wanting(session_id):
            while True:
                async with self.env.transaction() as conn:
                    session = await records.get(conn, session_id)
                    rows = await queue.open_rows(conn, session_id)
                if session is None or session.depth != 0 or not rows or session.state in ENDED:
                    return
                if rows[0].state == "pending" and await self._behind_fix(session_id, rows[0].event_id):
                    return
                if not await self._head(session, rows[0]):
                    return

    async def _behind_fix(self, session_id: str, event_id: str) -> bool:
        """A priority-1 platform prompt of the session (the hub's order "fix merge conflicts", ADR-1088 section 6) was
        handed to its guest and not accepted yet, within the hold the hub set (`PRIORITY_OPEN`): a person's prompt not
        handed yet waits, so the fix goes first; the session's next state wakes the delivery again (`observe`). Said
        once per prompt (`_note`)."""
        async with self.env.transaction() as conn:
            cur = await conn.execute(PRIORITY_OPEN, (session_id,))
            found = await cur.fetchone()
        if not (found and found[0]):
            return False
        if self._note("priority", Routing("", session_id, "", 0, event_id)):
            self.line(f"priority_held session_id={session_id} event_id={event_id}")
        return True

    @contextlib.asynccontextmanager
    async def wanting(self, session_id: str) -> AsyncIterator[None]:
        """Hold the session's lock for a prompt that waits for it (`advance`, the Telegram bridge's resume,
        `telegram.inbound`): while waiting it counts in `wanted`, so a holder of the lock (the conflict watch's notice
        `watch._hand`, the obligation's instruction `obligations.notify`) stops at its next safe point; counted, so a
        second waiter keeps the session wanted after the first took the lock."""
        lock = self.lock(session_id)
        self.wanted[session_id] = self.wanted.get(session_id, 0) + 1
        try:
            await lock.acquire()
        finally:
            self.wanted[session_id] -= 1
            if self.wanted[session_id] <= 0:
                del self.wanted[session_id]
        try:
            yield
        finally:
            lock.release()

    async def _head(self, session: LocalSession, head: queue.Delivery) -> bool:
        """Act on the head row; True when the next row may be looked at at once (this one was refused)."""
        state = session.state
        if head.state != "pending":
            in_start = state in records.START_CHAIN
            ready = state in SENDABLE and not (in_start and head.channel == "start")
            due = (head.state == "registered" and head.channel == "prompt") or (
                head.age >= TYPED_RETRY_S and self._ready_for(session) >= TYPED_RETRY_S
            )
            if ready and due:
                await self._send_ready(session, head)
            elif state == WORKING and head.state == "registered" and head.channel == "prompt":
                if await self._holds_while_working(session):
                    await self._send(session, head)
            elif (
                state in RESUMABLE
                and head.channel == "prompt"
                and (
                    head.state == "registered"
                    or (head.state == "typed" and (state == "suspended" or head.age >= TYPED_RETRY_S))
                )
            ):
                # a fresh `typed` row of a `resuming` session is the one this delivery (or the resume of a pause) has
                # just handed over: the guest holds it until its agent is ready, and resuming and sending it again at
                # once would say it twice (2026-12-22, release suites of staging 5067207e). A session resumed for a
                # prompt stays `resuming` until the guest accepts it (it never becomes ready for the rule above), so
                # a row still `typed` after `TYPED_RETRY_S` is taken as lost by the guest: resumed and handed over
                # again with the same prompt ID, which the guest takes only once
                if head.state == "typed":
                    # the guest held it for a working session and let it go with the suspension (a credit or model
                    # pause, a device restart): to be handed over again, whoever resumes the session and whatever
                    # state it is in then - also `working` on the pause's own continuation
                    async with self.env.transaction() as conn:
                        await queue.set_state(
                            conn, head.event_id, "registered", expected=("typed",), session_id=session.id
                        )
                await self._resume_then_send(session, head)
            return False
        if state in SENDABLE or state in RESUMABLE or (state == WORKING and await self._holds_while_working(session)):
            async with self.env.transaction() as conn:
                held = (
                    head.task_id is not None
                    and head.scope_seq is not None
                    and head.age < HOLD_S
                    and await queue.earlier_unrouted(conn, head.task_id, head.scope_seq)
                )
            if held:
                self.line(f"held session_id={session.id} event_id={head.event_id}")
                return False
            async with self.env.transaction() as conn:
                try:
                    opened = await self._checked_prompt(conn, session, head)
                except PromptRefused:
                    return True
            if state in SENDABLE:
                await self._send_ready(session, head, opened)
            elif state == WORKING:
                await self._send(session, head, opened)
            else:
                await self._resume_then_send(session, head, opened)
        return False

    async def _send_ready(self, session: LocalSession, head: queue.Delivery, opened: Opened | None = None) -> None:
        """Hand the prompt to a session ready for it, on the model it is bound to: a session never changes its model
        (ADR-791; a changed or cleared task model applies to the task's next main session). The caller holds the
        session's lock (`advance`)."""
        await self._send(session, head, opened)

    async def _holds_while_working(self, session: LocalSession) -> bool:
        """The guest of the session's VM holds a prompt for a working session, tells the agent and keeps it through a
        pause (`guest_features.INSTRUCTION_WAITING`); an older guest gets the prompt when the turn ends, as before."""
        async with self.env.transaction() as conn:
            return await guest_features.current_guest(conn, session.vm_id, guest_features.INSTRUCTION_WAITING)

    def _ready_for(self, session: LocalSession) -> float:
        """Seconds the session has been ready for a prompt: for `idle` since the journal reported it (counted from now
        when not seen yet, as for the idle suspension), so a prompt the guest held through a long turn is not sent
        again the moment that turn ends; for `prompt_delivering` the time is not known here and does not hold back."""
        if session.state != "idle":
            return TYPED_RETRY_S
        return self.env.clock() - self.idle_since.setdefault(session.id, self.env.clock())

    async def _resume_then_send(
        self, session: LocalSession, head: queue.Delivery, opened: Opened | None = None
    ) -> None:
        if pause.deferred(self.env, session):
            # the organization's credit is used up, or the hub's order waits: the prompt waits until it is back (KOR-31,
            # ADR-062 section 6); never silent - said once per prompt, and the end of a model wait wakes the delivery
            # (`model.fallback.release_wake`)
            if self._note("deferred", Routing("", session.id, "", 0, head.event_id)):
                self.line(f"resume_held session_id={session.id} event_id={head.event_id}")
            return
        if await self.resumer.waking(session):
            return  # on its way back without this prompt, which waits for the orchestrator's tools
        outcome = await self.resumer.resume(session)
        if outcome != RESUMED:
            # `retry`: backoff; `ended`: stopped meanwhile; a failure reason: the session failed
            if outcome == "retry":
                self.backoff(session.id)
            return
        async with self.env.transaction() as conn:
            resumed = await records.get(conn, session.id)
        assert resumed is not None
        await self._send(resumed, head, opened)

    async def _send(self, session: LocalSession, head: queue.Delivery, opened: Opened | None = None) -> None:
        """Write-ahead `registered`, the prompt's files into the workspace, `POST /v1/sessions/{id}/prompts`, then
        `typed` (see the module docstring)."""
        env = self.env
        if pause.deferred(env, session):
            # the organization's credit is used up: the prompt waits until it is back (KOR-31, ADR-062 section 6)
            return
        if await gate.holds(env, session.id):
            # a hosted orchestrator whose tools are not back in its VM: the row stays as it is and the next round asks
            # again, with no backoff, so the prompt goes out as soon as they are
            if self._note("restoring", Routing("", session.id, "", 0, head.event_id)):
                self.line(f"orchestrator_held session_id={session.id} event_id={head.event_id}")
            return
        async with env.transaction() as conn:
            if opened is None:
                prompt = await queue.event(conn, head.event_id)
                try:
                    if prompt is None:
                        raise PromptRefused(UNVERIFIED)
                    opened = await open_prompt(conn, env.storage_key, prompt)
                except PromptRefused as refused:
                    await self._refuse(conn, session, head.event_id, refused.code, queue.OPEN)
                    return
            # the journal may have ended the row (accepted, failed) since it was read: never reopen a final row; and a
            # row the hub routed to another session meanwhile (a long resume of this one) is no longer this one's
            handed = await queue.set_state(
                conn,
                head.event_id,
                "registered",
                expected=queue.OPEN,
                channel="prompt",
                attempt=True,
                session_id=session.id,
            )
            line = await speaker.for_prompt(
                conn, env.storage_key, head.event_id, opened.text, via_agent=head.via_agent, channel=opened.channel
            )
        if not handed:
            # the row ended meanwhile (accepted, refused, withdrawn): never silent, the log names it
            self.line(f"not_handed session_id={session.id} event_id={head.event_id}")
            return
        row = await vm_running(env, session)
        if row is None:
            self.line(f"vm_not_running session_id={session.id}")
            self.backoff(session.id)
            return
        if not await self._hand_over(session, head, row, opened, line):
            return
        async with env.transaction() as conn:
            await queue.set_state(conn, head.event_id, "typed", expected=("registered",), session_id=session.id)
            await records.update(conn, session.id, last_prompt_at=datetime.fromtimestamp(env.wall(), UTC))
        self._settled(session.id)
        self.line(f"sent session_id={session.id} event_id={head.event_id}")

    async def _hand_over(
        self, session: LocalSession, head: queue.Delivery, row: Any, opened: Opened, line: str | None
    ) -> bool:
        """The prompt's files into the workspace, then `POST /v1/sessions/{id}/prompts`; True when the guest took it.
        A file that is missing or does not verify refuses the prompt, the guest's refusal is `_guest_refused`, an
        unreachable hub or guest backs off."""
        env = self.env
        text = attachments.with_note(opened.text, head.event_id, opened.attachments)
        try:
            files = await self._files(session, opened)
            async with await env.client(row) as guest:
                if files:
                    await self._import(guest, session, head, files)
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session.id, prompt_id=head.event_id, text=text, line=line
                )
        except PromptRefused as refused:
            # an attachment the hub does not hold complete or that does not verify or open (ADR-109 section 5)
            async with env.transaction() as conn:
                await self._refuse(conn, session, head.event_id, refused.code, ("registered",))
            self.line(f"refused session_id={session.id} event_id={head.event_id} code={refused.code}")
            return False
        except GuestRefused as exc:
            await self._guest_refused(session, head, exc.error)
            return False
        except (GuestError, RunnerError) as exc:
            self.line(f"send_retry session_id={session.id} event_id={head.event_id} code={exc.code}")
            self.backoff(session.id)
            return False
        return True

    async def _files(self, session: LocalSession, opened: Opened) -> list[tuple[Mapping[str, Any], bytes]]:
        """The checked and opened files of a prompt (none for a prompt of text only; `attachments.py`)."""
        if not opened.attachments:
            return []
        return await self._opened(session, opened.attachments)

    async def _opened(
        self, session: LocalSession, refs: Sequence[Mapping[str, Any]]
    ) -> list[tuple[Mapping[str, Any], bytes]]:
        """The files of `refs`, fetched, checked and opened with the keys of the session's workgroup."""
        if self.attachments is None:
            raise RunnerError(attachments.UNAVAILABLE)
        epochs = sorted({cast(int, ref["epoch"]) for ref in refs})
        async with self.env.transaction() as conn:
            keys = {
                epoch: await load_scope_key(conn, self.env.storage_key, "wg", session.wg_id, epoch) for epoch in epochs
            }
        return await self.attachments.files(refs, keys)

    async def _import(
        self, guest: Any, session: LocalSession, head: queue.Delivery, files: list[tuple[Mapping[str, Any], bytes]]
    ) -> None:
        """The files into `attachments/<event id>/` of the session's workspace (the guest's import, `replace`)."""
        await self._import_into(guest, session.id, attachments.directory(head.event_id), files)
        self.line(f"attachments_imported session_id={session.id} event_id={head.event_id} files={len(files)}")

    async def _import_into(
        self, guest: Any, session_id: str, directory: str, files: list[tuple[Mapping[str, Any], bytes]]
    ) -> None:
        """The files into `directory` of the session's workspace (the guest's import, `replace`); the tar (up to ten
        files of 32 MiB) is written in a worker thread, so the loop goes on with the other sessions and terminals."""
        with await asyncio.to_thread(attachments.archive, files) as tar:
            size = os.fstat(tar.fileno()).st_size
            await guest.import_files(session_id, directory, attachments.stream(tar), replace=True, size=size)

    async def place_files(self, session_id: str, directory: str, refs: Sequence[Mapping[str, Any]]) -> list[str]:
        """Files a person dragged or pasted into the window of a session, a main session's or a subagent's
        (`terminal.attach` follow-up, ADR-544 section "Files into the window"): fetched, checked and opened like the
        files of a prompt, imported into `directory` of the session's workspace; their paths in the session's sandbox,
        in the order of `refs`.
        `PromptRefused` for a file that is not complete at the hub or does not verify, `RunnerError` (also
        `vm_not_running`) or `GuestError` while the hub, the VM or its guest cannot be reached."""
        async with self.env.transaction() as conn:
            session = await records.get(conn, session_id)
        if session is None:
            raise RunnerError("vm_not_running")
        files = await self._opened(session, refs)
        row = await vm_running(self.env, session)
        if row is None:
            raise RunnerError("vm_not_running")
        async with await self.env.client(row) as guest:
            await self._import_into(guest, session.id, directory, files)
        self.line(f"window_files_imported session_id={session.id} files={len(files)}")
        work = f"{unit.session_dir(session.id)}/work/{directory}"
        names = [attachments.workspace_name(number, str(ref["name"])) for number, (ref, _data) in enumerate(files, 1)]
        return [f"{work}/{name}" for name in names]

    async def _guest_refused(self, session: LocalSession, head: queue.Delivery, error: str | None) -> None:
        """The guest refused the registration: `state_conflict` (accepted before, or its session ended - the journal
        tells) leaves the prompt with the guest; `not_found` makes it routable again; anything else refuses it. Only
        while the row is still this session's (`queue.set_state`, `session_id`)."""
        env = self.env
        sid, event_id = session.id, head.event_id
        async with env.transaction() as conn:
            if error == "state_conflict":
                await queue.set_state(conn, event_id, "typed", expected=("registered",), session_id=sid)
            elif error == "not_found":
                await queue.set_state(conn, event_id, "pending", expected=("registered",), session_id=sid)
                self.backoff(sid)
            else:
                await self._refuse(conn, session, event_id, GUEST_REFUSED, ("registered",))
        self.line(f"guest_refused session_id={session.id} event_id={head.event_id} error={error}")

    # -- idle -> suspend -----------------------------------------------------------------------------------------

    async def rest_resuming(self) -> None:
        """The main sessions that are `resuming` with no open prompt - the one they were resumed for was refused,
        withdrawn or routed elsewhere - leave that state (`Resumer.rest`). A session whose lock is held is left for a
        later round: its holder resumes it or hands it something over."""
        async with self.env.transaction() as conn:
            found = [
                session for session in await records.listed(conn) if session.depth == 0 and session.state == "resuming"
            ]
            waited = set(await queue.sessions_with_open_rows(conn)) if found else set()
        await self.resumer.rest(
            [session for session in found if session.id not in waited and not self.lock(session.id).locked()]
        )

    @property
    def idle_seconds(self) -> float:
        """An idle main session is suspended after this. The daemon reads the hub's `idle.session_s` at each use: the
        hub names a shorter time while other sessions wait for room (ADR-820)."""
        return self._idle_seconds() if callable(self._idle_seconds) else self._idle_seconds

    async def suspend_idle(self) -> None:
        env = self.env
        now = env.clock()
        # the hub's marks read once per pass, outside the transaction (`lifetime.marked_ids`)
        hosted = lifetime.marked_ids(env.desired)
        async with env.transaction() as conn:
            local = [session for session in await records.listed(conn) if session.depth == 0]
            busy = set(await queue.sessions_with_open_rows(conn))
            # the main orchestrator's session stays: a suspend would end its keys in the VM (05-runner.md section 17.6)
            busy |= await orchestrator_store.session_ids(conn)
            # the hosted orchestrator's main session the hub marks stays as well, also before its pairing: elapsed idle
            # time never pauses it (`sessions.lifetime`, ADR-320 section 4, owner decision of 2026-12-19)
            busy |= {session.id for session in local if session.id in hosted}
            # a session waiting in its terminal is suspended only by a guest that takes it (an older one refuses)
            busy |= {
                session.id
                for session in local
                if session.state == "prompt_delivering"
                and not await guest_features.current_guest(conn, session.vm_id, WAITING_TERMINAL)
            }
        # a person's terminal is or was on its pane (KONZEPT E-56): nobody suspends it, and its idle time restarts
        on_pane = attached.touched(attached.DELIVERY)
        # the attach counts the release decision reads (`prompts.release`) go with their main session
        attached.forget(attached.counted() - {session.id for session in local})
        idle = {session.id: session for session in local if session.state in SUSPENDABLE}
        for session_id in [known for known in self.idle_since if known not in idle]:
            del self.idle_since[session_id]
        for session_id, session in idle.items():
            if session_id in on_pane:
                self.idle_since[session_id] = now  # the idle time counts from when the last terminal left
                continue
            since = self.idle_since.setdefault(session_id, now)
            if session_id in busy or now - since < self.idle_seconds:
                continue
            if self.lock(session_id).locked():
                # another holder works on the session (a delivery, a wake, the conflict watch's notice, the
                # moved-target check's answer, the obligation's instruction): the next round decides, the suspension
                # never waits for the lock (module docstring, "Rounds")
                continue
            await self._suspend(session)

    async def _suspend(self, session: LocalSession) -> bool:
        """`_suspend_held` under the session's lock."""
        async with self.lock(session.id):
            return await self._suspend_held(session)

    async def _suspend_held(self, session: LocalSession) -> bool:
        """The guest action `suspend` for a main session without a turn; True when it is `suspended` now. The caller
        holds the session's lock (the lock is not reentrant: `advance` holds it while it acts on a head)."""
        env = self.env
        async with env.transaction() as conn:
            current = await records.get(conn, session.id)
        if current is None or current.state not in SUSPENDABLE:
            return False
        row = await vm_running(env, current)
        if row is None:
            return False  # its VM does not run: the guest was not reached
        try:
            async with await env.client(row) as guest:
                await guest.control(session.id, "suspend")
        except GuestRefused as exc:
            # the guest's session is not idle (a turn started meanwhile): count again from now
            self.idle_since[session.id] = env.clock()
            self.line(f"suspend_refused session_id={session.id} error={exc.error}")
            return False
        except (GuestError, RunnerError) as exc:
            # the guest was not reached: nothing was decided, the idle rule's next round tries again
            self.line(f"suspend_retry session_id={session.id} code={exc.code}")
            return False
        async with env.transaction() as conn:
            await records.advance(conn, env.outbox, session.id, "suspended", at=env.at())
        self.idle_since.pop(session.id, None)
        self.line(f"suspended session_id={session.id}")
        return True

    async def wake_session(self, session_id: str) -> str | None:
        """Resume a suspended main session for a person's terminal without a prompt (module docstring, "Wake for a
        terminal"), under the session's lock like a delivery; the resume's outcome, None when there is nothing to wake
        (not a main session, not suspended, or the organization's credit is used up: it stays paused). A wake that must
        be tried again puts the session back to `suspended` only when this process moved it to `resuming` and no
        request went to a guest since, by any attempt (`Resumer.wake`, the same for a subagent)."""
        async with self.lock(session_id):
            async with self.env.transaction() as conn:
                session = await records.get(conn, session_id)
            if session is None or session.depth != 0 or session.state not in RESUMABLE:
                return None
            if pause.deferred(self.env, session):
                return None
            # its resumed agent is reported `idle` once ready (`sessions.journal`: a person's terminal is connecting)
            outcome = await self.resumer.wake(session)
            self.line(f"woken session_id={session_id} outcome={outcome}")
            return outcome

    async def pause(self, session_ids: Sequence[str]) -> dict[str, bool]:
        """Pause idle main sessions now, before their VM moves to the newest golden (`prompts/vm_retire.py`, HOT-38):
        the same suspend as after `decisions.idle.session_s`, with the same exceptions (a session with an open prompt,
        the main orchestrator's session, a session a person's terminal is attached to) - except an orchestrator session
        the hub marks `orchestrator_kept` (a hosted orchestrator's main session, whose orchestrator a suspend keeps:
        `agent_hub.agents.hosted.keeps_on_suspend`) and whose orchestrator state this device keeps
        (`orchestrator.moves.vouches`, the physical precondition of the move): it is paused too, the golden switch
        moves the vouched session, and its new guest takes the same orchestrator (ADR-320 section 4). Without this its
        VM never moved after a runner release (production 2026-12-10: `vm.golden_paused sessions=0 idle=1` every
        minute, the old guest without the route `orchestrator/telegram`, every Telegram text `held` and then not
        delivered). Any other orchestrator session stays: its suspend would revoke its orchestrator. True for a session
        that is `suspended` afterwards."""
        env = self.env
        async with env.transaction() as conn:
            orchestrators = await orchestrator_store.session_ids(conn)
            kept = {sid for sid in orchestrators & set(session_ids) if lifetime.kept(listed(env, sid))}
            movable = await moves.vouches(conn, sorted(kept))
            busy = set(await queue.sessions_with_open_rows(conn)) | (orchestrators - movable)
        busy |= attached.sessions()
        found: dict[str, bool] = {}
        for session_id in session_ids:
            async with env.transaction() as conn:
                session = await records.get(conn, session_id)
            if session is not None and session.depth == 0 and session.state == "idle" and session_id not in busy:
                await self._suspend(session)
                async with env.transaction() as conn:
                    session = await records.get(conn, session_id)
            found[session_id] = session is not None and session.depth == 0 and session.state == "suspended"
        return found

    # -- controls ------------------------------------------------------------------------------------------------

    async def control(self, session_id: str, action: str) -> bool:
        """The hint `session.control`: True when the action was carried out (or scheduled, for `stop`)."""
        env = self.env
        if action not in CONTROL_ACTIONS or not _UUID_RE.fullmatch(session_id):
            self.line("control_invalid")
            return False
        async with env.transaction() as conn:
            session = await records.get(conn, session_id)
        row = None if session is None or session.state in records.FINAL else await vm_running(env, session)
        if action == "stop" and session is not None and session.state not in records.FINAL and self.stop is not None:
            if session.depth > 0 and self.stop_child is not None:
                self.stop_child()
                self.line(f"control session_id={session_id} action=stop by=reconcile")
                return True
            self.stop(session_id)
            self.line(f"control session_id={session_id} action=stop")
            return True
        if action == "stop" or row is None:
            self.line(f"control_ignored session_id={session_id} action={action}")
            return False
        try:
            async with await env.client(row) as guest:
                await guest.control(session_id, "interrupt")
        except (GuestError, RunnerError) as exc:
            self.line(f"control_failed session_id={session_id} action={action} code={exc.code}")
            return False
        self.line(f"control session_id={session_id} action={action}")
        self.interrupted[session_id] = env.wall()
        # the turn ended: a waiting prompt goes over now, not with the next round
        self._settled(session_id)
        self.wake()
        return True

    # -- loop ----------------------------------------------------------------------------------------------------

    async def run_once(self) -> None:
        """One round (module docstring, "Rounds"): every session with an open row gets a delivery task of its own unless
        one still runs for it; the round waits for them at most `PERIOD_S`, then stops the sessions to stop and runs the
        idle suspension."""
        async with self.env.transaction() as conn:
            sessions = await queue.sessions_with_open_rows(conn)
        self._reap()
        for session_id in sessions:
            if session_id not in self.running:
                self.running[session_id] = asyncio.create_task(self._deliver(session_id))
        if self.running:
            await asyncio.wait(list(self.running.values()), timeout=PERIOD_S)
        self._reap()
        for session_id in sorted(self.stops):
            self.stops.discard(session_id)
            await stop_guest(self.env, session_id)
        await self.rest_resuming()
        await self.suspend_idle()

    async def _deliver(self, session_id: str) -> None:
        """The delivery task of one session (`run_once`): `advance`; a failure is logged and the next round tries
        again, it never ends the task of another session."""
        try:
            await self.advance(session_id)
        except Exception as exc:
            self.line(f"advance_failed session_id={session_id} error={type(exc).__name__}")

    def _reap(self) -> None:
        """Forget the delivery tasks that ended (`_deliver` never raises; a cancelled one is gone too)."""
        for session_id in [known for known, task in self.running.items() if task.done()]:
            del self.running[session_id]

    async def stop_running(self) -> None:
        """Cancel the delivery tasks that still run and wait for their end (the loop ends with the daemon)."""
        tasks = list(self.running.values())
        self.running.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def wait(self, seconds: float, stopping: asyncio.Event, sleep: Callable[[float], Any]) -> None:
        waiters = {
            asyncio.ensure_future(self.trigger.wait()),
            asyncio.ensure_future(stopping.wait()),
            asyncio.ensure_future(sleep(seconds)),
        }
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def loop(self, stopping: asyncio.Event, sleep: Callable[[float], Any]) -> None:
        """Deliver on every wake-up and every `PERIOD_S` until `stopping`; a failed round is logged and repeated. At the
        end the delivery tasks that still run are cancelled (`stop_running`)."""
        try:
            while not stopping.is_set():
                self.trigger.clear()
                try:
                    await self.run_once()
                except Exception as exc:
                    self.line(f"round_failed error={type(exc).__name__}")
                await self.wait(PERIOD_S, stopping, sleep)
        finally:
            await self.stop_running()


def _known(**fields: str | None) -> dict[str, str]:
    """The fields of an audit item that are known (`task_id`, `session_id` are optional there)."""
    return {name: value for name, value in fields.items() if value is not None}


def existing(context: Any) -> Deliverer | None:
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, Deliverer) else None


def install(context: Any, deliverer: Deliverer) -> Deliverer:
    setattr(context, ATTRIBUTE, deliverer)
    return deliverer


def deliverer_for(context: Any) -> Deliverer | None:
    """The deliverer of this daemon over the session area's collaborators; None while the device is not enrolled."""
    found = existing(context)
    if found is not None:
        return found
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points

    service = service_for(context)
    if service is None:
        return None
    built = Deliverer(
        service.env,
        idle_seconds=lambda: float(context.config.session_idle_seconds),
        stop=service.schedule_stop,
        stop_child=functools.partial(_reconcile_now, context),
        attachments=AttachmentFetcher(attachments.hub_of(context)),
    )
    return install(context, built)


def _reconcile_now(context: Any) -> None:
    """Begin a reconcile run at once, also while the rest of the run before it goes on (`Engine.request_start`)."""
    from agent_runner.reconcile.engine import engine_for  # noqa: PLC0415 - the engine imports the steps of every area

    engine = engine_for(context)
    if engine is not None:
        engine.request_start()
