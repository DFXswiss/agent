"""Journal handlers of the session area (`<area>/journal.py:HANDLERS`, ADR-027 section 4; 03-api.md sections 6.1,
7.2 and 10; 05-runner.md sections 5.3-5.5, 6.1, 6.4, 10.4; 04-crypto.md section 5.12).

The journal loop (`sessions/consume.py`) hands every record of a VM's guest journal to the handler of its kind, in
journal order, inside the transaction that also stores the VM's `guest_cursor`; the guest is acknowledged only after
that commit. A record is only acted upon for a session this device runs **on this VM** (the VM is untrusted towards
the host, 00-overview.md section 3 B4: a guest never speaks for another VM's sessions).

- `session.state`: `session_transition` through `records.advance` with the device time (`prompt_accepted` ->
  `working`, with the reason `platform_prompt` when the accepted prompt is one the runner wrote itself - a conflict
  notice of the watch or a continuation, `runner.platform_prompt` -, and `typed_prompt` for a session's turn of text
  typed into its pane, no prompt or instruction the runner delivered (KONZEPT E-52, E-56): the hub counts only the other
  `working` transitions as delivered prompts of a person, so neither a notice nor typed text takes the place of an
  instruction; a repeated state with a new `claude_session_id` only updates the ID, decisions/GST-05.md item 8); the
  accepted prompt of a main session is remembered as its running turn with that reason (`sessions.moving`, the cut of
  ADR-631 section 6); the `stopped` report of a main session released or cut for a move carries `device_short` and,
  after a cut, `cut` and `prompt_event_id` (`Moves.ends`), as the device's own end does; a `resuming` session woken
  for a person's terminal (`resume_reason` `terminal_wake`, KONZEPT E-56), by the Telegram bridge for a text
  (`telegram_wake`, ADR-706) or by `prompts.wake.wake_vm` for a monitor run or a platform prompt (`platform_wake`,
  ADR-1495 section 7; `records.WAKE_REASONS`) whose guest reports `prompt_delivering` -
  its resumed agent is ready - becomes `idle`, the step of a resumed agent that comes back without a prompt (the start
  chain is never entered again from `resuming`), so the window finds its pane and the idle suspension takes it again
  once nobody is on it - also when the window closed before the agent was ready; for a session resumed for a prompt
  the same report is no transition and is noted on its row (`records.AGENT_READY`), so the session can rest when that
  prompt falls away (`prompts.resume.Resumer.rest`);
  `failed` (only with a reason a guest can know, `GUEST_FAILURES`) also writes a `session.status` event
  (`events.fail`); `prompt_refused` writes the audit `session.prompt_refused`; then the observers of
  `session_state.py:OBSERVERS`.
- `session.output`, `session.tool`, `session.hook`, `session.file`: device event of the same kind (wg scope, the
  session's task and session in the header, the record's time when it is a valid contract time), sealed at the first
  push with the current epoch key of the workgroup and the device key (`sync.seal`); size limit of E8 (a tool or
  output record beyond 256 KiB is clipped field by field with a marker, `sessions.clip`). A `session.tool` or
  `session.file` body is reduced first to what may be stored (`agent_guest.contentfree.record_body`, the owner's
  decision of 2026-12-12: no file content, command output or patch - also not from an older guest image whose records
  still carry them; the session goes on) and its event carries the header `ref` `contentfree.MARK`, without which the
  hub refuses the kind (`client_outdated`).
- Text only (E-46): there is no handler for a screen or terminal recording. A `session.terminal` record of an older
  guest image has no handler, so it only moves the cursor - it is never stored, sealed or sent.
- `session.hook` with a PreToolUse `deny`: additionally the audit `hook.denied` with tool name and rule number only
  (never the path).
- `session.tools_ready {tools, at}` (HOT-09): the session's agent listed the platform tools; only measured - the start
  step `tools_ready` of the start budget (`start.Starter.observe_journal`), nothing is stored or sent.
- `session.pr_missing {since, at}` (contracts/changes/DRAFT-PR.md): the session's task made its first change of a
  repository without a pull request its guest knew (`agent_guest.draftpr`); it becomes the outbox audit
  `session.pr_missing {since}` with the session as target - the hub marks the task "no PR" ten minutes later while it
  has no linked pull request that is open or merged (`agent_hub.contexts.outbox`). An older hub rejects that one item
  (`outbox.rejected`); nothing else changes.
- `usage`: handled by the model area (`model/journal.py`, RUN-12).
- `guest.error`: a fact line `runner.journal guest_error` with the code; a record of a session on this VM with a code
  of the closed list (`GUEST_ERROR_CODES`, `contracts/guest/journal/record.json`) also becomes the device event
  `session.error {code}` (sealed and synchronised like the other session events, so the task history shows it;
  ADR-064 section 5; records without a session stay in the log). `credential_missing` of a session on this VM (its
  gateway lost the credential with a restart of the guest's API process) also provisions the session's credential
  again at once (`model.gateways.credential_missing`; KOR-02).
- Facts of a conversation that no longer fits (ADR-064 section 1a): `guest.error context_overflow` (the provider
  refused a request as too long), a `session.hook` of `PreCompact` (a compaction started) or `PostCompact` (it
  finished), a `session.state idle` with a `stop_error` (a failed turn) or without one (a finished turn), a repeated
  state that names a conversation a person began in the terminal (`renewal`; `renewed` for an older guest) - reported
  whatever state the runner has for the session by then, and never a transition -, and a `usage` with
  `context_answered` (the provider accepted the agent's request again, `agent_runner.model.usage`) of a session
  on this VM each also become the outbox audit `session.context_fact {fact, at}` (`CONTEXT_FACTS`; `at` the record's
  time, by which the hub orders them). The runner only carries them: the hub ends and starts
  again a session whose conversation stays too long (`agent_hub.sessions.overflow`, KONZEPT E-71).
  With each overflow of a guest that marks a new conversation (`RENEWALS`) goes a second item of the same time,
  `renewal_watched`: a new conversation would be reported too. When the guest's own `suspended` record of such a
  session is read, `suspension_read` follows: everything the guest wrote of it up to that suspension is read, and the
  facts in it lie before this item in the outbox. The runner itself commits `suspended` earlier, without having read
  the journal. The hub ends a suspended session only with both, because otherwise a new conversation the person has
  begun may still be unread. Neither is sent while the session is `resuming`: then the record is one from before the
  resume, or the guest ended a resume that the runner has not seen come up (`SUSPENSION_READ`).
- The moved-target check (ADR-497, ADR-1316 P9b decision D-5): a `session.state idle` of a main session's normal turn
  end that names `moved_target` - the version of the hub's rule the final text matched in the guest - also becomes the
  outbox audit `session.target_moved {rule, at}` (`target_moved`); the runner only carries it, never the text, and
  the hub decides and answers (`agent_hub.movedtarget`).
- The early-stop check (#2194): a `session.state idle` of a main session's normal turn end that names `early_stop
  {rule, cause}` - the version of the hub's rule the final text matched in the guest and the kind of the early stop -
  also becomes the outbox audit `session.stopped_early {rule, cause, at, turn}` (`stopped_early`); the runner only
  carries it, never the text, and the hub decides and continues the session (`agent_hub.earlystop`). `turn` is the
  number of the turn that ended: every `prompt_accepted` of a main session counts one more turn in the runner's store
  (`records.turn_began`, `runner.session_turn`), and the hub's continuation carries the number back (#2310).
  Such a record that names `early_stop_checked` instead - the version of the rule the guest applied to the final text
  without a finding - becomes the outbox audit `session.turn_checked {rule, scope}` (`turn_checked`, ADR-4681 section
  7; `scope` is the record's `early_stop_scope`, absent from an older guest),
  right after the turn's own `idle` transition, so the hub knows which turn it proves; a turn without either report
  counts as unchecked there. An older hub rejects that one item; nothing else changes.

A record whose body cannot be turned into an item (`JournalRecordInvalid`, a draft refused by the seal checks) is
skipped with a fact line; the cursor moves on, so one bad record never blocks the journal. Not so a `session.state`
record of a session on this VM: a report that cannot be read or applied ends the session `failed` with
`guest_unreachable` (fact line `runner.journal state_unreadable`), never leaves it `working` (HOT-51, ADR-371).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, cast

from psycopg import AsyncConnection

from agent_guest import contentfree
from agent_runner.guestlink.client import JournalRecord
from agent_runner.model import gateways
from agent_runner.sessions import moving, records
from agent_runner.sessions.clip import cap, clip
from agent_runner.sessions.events import fail, reports_restore, session_event
from agent_runner.sessions.moving import move_end, moves_of
from agent_runner.sessions.records import AGENT_READY, WAKE_REASONS, LocalSession
from agent_runner.subagents import guest_features
from agent_runner.sync import outbox as deferred

EVENT_KINDS = ("session.output", "session.tool", "session.hook", "session.file")
CONTEXT_FACT = "session.context_fact"
"""The outbox audit action of the facts of a conversation that no longer fits (module docstring)."""
TARGET_MOVED = "session.target_moved"
"""The outbox audit action of a turn end whose final text matched the hub's moved-target rule (module docstring)."""
STOPPED_EARLY = "session.stopped_early"
"""The outbox audit action of a turn end whose final text matched the hub's early-stop rule (module docstring)."""
TURN_CHECKED = "session.turn_checked"
"""The outbox audit action of a turn end whose final text the guest checked without a finding (module docstring)."""
SCOPES = ("work", "only")
"""What the last instruction of a person asked for, as the guest's contract names it (`early_stop_scope`)."""
EARLY_CAUSES = frozenset({"question", "announced", "open"})
"""The kinds of an early stop the guest's contract names (`contracts/guest/journal/record.json`)."""
OVERFLOW = "overflow"
TURN_FAILED = "turn_failed"
TURN_FINISHED = "turn_finished"
ANSWERED = "answered"
"""The fact of a `usage` record with `context_answered` (`agent_runner.model.usage`)."""
RENEWED = "conversation_renewed"
RENEWAL_WATCHED = "renewal_watched"
"""Goes with every `OVERFLOW` of a guest with `RENEWALS`: a new conversation would be reported too (module
docstring)."""
SUSPENSION_READ = "suspension_read"
"""The guest's `suspended` record of a session was read, so everything it wrote of the session before is as well (module
docstring). Any state but `resuming` was read from the journal behind an earlier suspension, or is the runner's own
commit of this one; a session that is `resuming` may have an earlier suspension still unread."""
RENEWALS = guest_features.Change("CONVERSATION-RENEWED")
"""The guest change that marks the record of a conversation a person began (`conversation_renewed`, `renewal`)."""
RENEWABLE = ("idle", "working")
"""The states of a session, as the runner knows it, in which the record of a guest without `RENEWALS` can name a new
conversation (`renewed`)."""
REPEATED = ("prompt_delivering", "working", "idle")
"""The states such a guest repeats to name another conversation (`agent_guest.transcript.tui_up`, and the thread a
second program opened); one resumed without a prompt still waits at `prompt_delivering` while the runner has it
`idle`."""
CONTEXT_FACTS = {"PreCompact": "compaction_started", "PostCompact": "compaction_finished"}
"""The `session.context_fact` of a `session.hook` record by its event."""
# contracts `time`: YYYY-MM-DDTHH:MM:SS.mmmZ with valid field ranges
_TIME_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
)
_CLAUDE_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TOOL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MODEL_STOPS = {
    "rate_limit": "model_rate_limit",
    "overloaded": "model_overloaded",
    "server_error": "model_server_error",
    "authentication_failed": "model_authentication_failed",
    "billing_error": "model_billing_error",
}
"""The guest's error class of a turn the model provider refused (`stop_error`) → the reason the `idle` transition of
that turn carries to the hub (ADR-4581; the hub's `agent_hub.sessions.derive.MODEL_STOPS` holds the same pairs). A
turn that failed for another class, and a turn that ended normally, carries none."""
STATE_SPECIAL = frozenset({"prompt_accepted", "prompt_refused"})
REFUSED_REASONS = frozenset({"unregistered", "delivery_failed"})
# Failure reasons a guest can know; the others (VM, capacity, device, assignment, model access) belong to the runner
# and the hub, so a guest claiming them is refused (a `capacity_exhausted` would make the hub re-schedule).
GUEST_FAILURES = frozenset(
    {
        "sandbox_failed",
        "agent_start_failed",
        "agent_exited",
        "prompt_refused",
        "delivery_failed",
        "runtime_exceeded",
        "budget_exceeded",
        "credit_exhausted",
        "oom",
        "hook_unavailable",
    }
)
# The codes of the guest journal's `guest.error` record (contracts/guest/journal/record.json, body_guest_error).
GUEST_ERROR_CODES = frozenset(
    {
        "subagent_hook_seen",
        "gateway_route",
        "hook_handler_failed",
        "transcript_unreadable",
        "recorder_failed",
        "scanner_failed",
        "journal_write_failed",
        "pending_expired",
        "pending_unanswered",
        "session_unit_failed",
        "credential_missing",
        "auth_failed",
        "auth_rate_limited",
        "turn_unconfirmed",
        "tools_unavailable",
        "context_overflow",
    }
)
DENY_RULES = range(2, 7)
MAX_COUNT = 2**53 - 1


class JournalRecordInvalid(ValueError):
    """A record that cannot be acted upon (shape or values)."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def _ts(record: JournalRecord, journal: Any) -> str:
    """The record's time for event headers when it is well-formed, else the device time."""
    return record.ts if _TIME_RE.fullmatch(record.ts) else str(journal.env.at())


async def _audit(
    journal: Any,
    conn: AsyncConnection[Any],
    session: LocalSession,
    *,
    action: str,
    result: str,
    detail: dict[str, object],
) -> None:
    body = {
        "action": action,
        "result": result,
        "task_id": session.task_id,
        "session_id": session.id,
        "target_kind": "session",
        "target_id": session.id,
        "detail": detail,
    }
    await journal.env.outbox.enqueue(conn, "audit", body)


async def context_fact(
    journal: Any, conn: AsyncConnection[Any], session: LocalSession, fact: str, record: JournalRecord
) -> None:
    """The outbox audit `session.context_fact {fact, at}` of the session, `at` the time of the guest's record (module
    docstring): the hub orders the facts by it."""
    detail: dict[str, object] = {"fact": fact, "at": _ts(record, journal)}
    await _audit(journal, conn, session, action=CONTEXT_FACT, result="ok", detail=detail)


def renewal(record: JournalRecord) -> str | None:
    """The conversation a person began in the session's terminal, as the guest marks it (`conversation_renewed`,
    `RENEWALS`); None for every other record. The mark alone decides, never the state the runner has for the session:
    that may be ahead of the journal (`suspended` after an idle pause, a golden switch or a credit or quota pause,
    `resuming` after the next wake), and the record repeats a state the guest reported before."""
    _state, _reason, named = _state_fields(record)
    return named if record.body.get("conversation_renewed") is True else None


def renewed(session: LocalSession, record: JournalRecord) -> bool:
    """`renewal` for the record of a guest without `RENEWALS`, read from the states: the session at work or at rest
    repeats its state and names another conversation than the known one (module docstring). The first conversation of a
    session, the one a resume continues and the one an accepted prompt names are no such report. One the runner reads
    only after it paused the session stays unknown, so the overflow of such a guest carries no `RENEWAL_WATCHED`."""
    named = record.body.get("claude_session_id")
    return (
        named is not None
        and session.claude_session_id not in (None, named)
        and session.state in RENEWABLE
        and record.body.get("state") in REPEATED
    )


async def target_moved(journal: Any, conn: AsyncConnection[Any], session: LocalSession, record: JournalRecord) -> None:
    """The outbox audit `session.target_moved {rule, at}` of a main session whose guest found that the final text of
    the turn matched the hub's moved-target rule (module docstring; ADR-1316 P9b): the rule's version the guest named
    (`moved_target`), `at` the time of its record - never the text. Nothing for a subagent, a failed turn or a record
    without a version; the hub decides whether the session is answered (`agent_hub.movedtarget`)."""
    version = record.body.get("moved_target")
    if session.depth != 0 or record.body.get("stop_error") is not None:
        return
    if type(version) is not int or version < 1:
        return  # the guest's contract names a positive version; the hub checks the rest of the detail
    detail: dict[str, object] = {"rule": version, "at": _ts(record, journal)}
    await _audit(journal, conn, session, action=TARGET_MOVED, result="ok", detail=detail)


async def stopped_early(
    journal: Any, conn: AsyncConnection[Any], session: LocalSession, record: JournalRecord, at: str
) -> None:
    """The outbox audit `session.stopped_early {rule, cause, at, turn}` of a main session whose guest found that the
    final text of the turn ended early (module docstring; #2194): the rule's version and the kind the guest named
    (`early_stop`), `at` the device time of the `idle` transition of that very turn end, enqueued before it in the same
    transaction, which the hub binds the case to, and `turn` the number of the turn that ended
    (`records.turn_of`, #2310), which the hub's continuation carries back - never the text. Nothing for a subagent, a
    failed turn, a turn the store counted none of, or a record without a usable `early_stop`; the hub decides whether
    the session is continued (`agent_hub.earlystop`)."""
    early = record.body.get("early_stop")
    if session.depth != 0 or record.body.get("stop_error") is not None or not isinstance(early, Mapping):
        return
    version, cause = early.get("rule"), early.get("cause")
    if type(version) is not int or version < 1 or cause not in EARLY_CAUSES:
        return  # the guest's contract names a positive version and a known kind; the hub checks the rest
    turn = await records.turn_of(conn, session.id)
    if turn < 1:
        return  # no turn began on this store (a store wiped since): nothing names the turn the hub would answer
    detail: dict[str, object] = {"rule": version, "cause": cause, "at": at, "turn": turn}
    await _audit(journal, conn, session, action=STOPPED_EARLY, result="ok", detail=detail)


async def turn_checked(journal: Any, conn: AsyncConnection[Any], session: LocalSession, record: JournalRecord) -> None:
    """The outbox audit `session.turn_checked {rule, scope}` of a main session whose guest applied the hub's early-stop
    rule to the final text of the turn and found nothing (module docstring; ADR-4681 section 7), enqueued after the
    `idle` transition of that turn end in the same transaction. Nothing for a subagent, a failed turn, a record that
    names an early stop, or one without a usable version: that turn stays unchecked."""
    version = record.body.get("early_stop_checked")
    if session.depth != 0 or record.body.get("stop_error") is not None or record.body.get("early_stop") is not None:
        return
    if type(version) is not int or version < 1:
        return  # an older guest, or a value out of its contract; the hub checks that it wrote the version
    detail: dict[str, object] = {"rule": version}
    scope = record.body.get("early_stop_scope")
    if scope in SCOPES:  # an older guest names none: the turn is checked, but settles no earlier early stop
        detail["scope"] = scope
    await _audit(journal, conn, session, action=TURN_CHECKED, result="ok", detail=detail)


# -- session.state ---------------------------------------------------------------------------------------------------


_MAIN_EXIT_RE = re.compile(r"^[a-z]{1,16} [0-9]{1,3}(/(n/a|[A-Z][A-Z0-9_+]{0,31}))?$")
_UNIT_RESULT_RE = re.compile(r"^[a-z-]{1,32}$")


def end_details(found: object) -> dict[str, object] | None:
    """The `details` of a guest's `failed` record - how its agent ended (`contracts/guest/journal/record.json`,
    `agent_guest.sessions.SessionManager._end_details`) - as the `details` of the session's `session.status` event, so
    the failure explains itself; None when the record has none. Only the known keys of their form go on; a value of
    another form is left out, and the failure itself is carried on in any case (it is never refused for its
    details)."""
    if not isinstance(found, Mapping):
        return None
    details: dict[str, object] = {}
    status, seconds = found.get("exit_status"), found.get("run_seconds")
    if type(status) is int and -255 <= status <= 255:
        details["exit_status"] = status
    if type(seconds) is int and 0 <= seconds <= MAX_COUNT:
        details["run_seconds"] = seconds
    for key, pattern in (("main_exit", _MAIN_EXIT_RE), ("unit_result", _UNIT_RESULT_RE)):
        value = found.get(key)
        if isinstance(value, str) and pattern.fullmatch(value):
            details[key] = value
    if type(found.get("runtime_limit")) is bool:
        details["runtime_limit"] = found["runtime_limit"]
    return details or None


def _state_fields(record: JournalRecord) -> tuple[str, str | None, str | None]:
    """`(state, reason, claude_session_id)` of a `session.state` record, checked (`JournalRecordInvalid`)."""
    body = record.body
    state, reason, claude_id = body.get("state"), body.get("reason"), body.get("claude_session_id")
    if not isinstance(state, str) or (state not in records.STATES and state not in STATE_SPECIAL):
        raise JournalRecordInvalid(record.kind)
    if claude_id is not None and (not isinstance(claude_id, str) or not _CLAUDE_ID_RE.fullmatch(claude_id)):
        raise JournalRecordInvalid(record.kind)
    if state == "prompt_refused":
        valid = reason in REFUSED_REASONS and isinstance(body.get("prompt_id"), str)
    elif state == "failed":
        valid = reason in GUEST_FAILURES
    else:
        valid = reason is None or (isinstance(reason, str) and _CODE_RE.fullmatch(reason) is not None)
    if not valid:
        raise JournalRecordInvalid(record.kind)
    return state, cast(str | None, reason), claude_id


async def session_state(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    """A guest's report on a session of this VM is never discarded (HOT-51, ADR-371 section 2): a report that cannot
    be read or applied ends the session `failed` with `UNREADABLE` (the hub starts it again by its rules) - a session
    whose guest said something the runner did not understand must never stay `working`."""
    session = await journal.session(conn, record)
    if session is None:
        return
    kept = deferred.mark(conn)
    try:
        async with conn.transaction():
            # transitions carry the device time (05-runner.md section 6.1), never the guest's clock; the early stop of
            # the turn names the same time, so the hub binds it to exactly this turn's end (#2194)
            at = str(journal.env.at())
            began = renewal(record)
            if began is not None:
                # an ID update only: the repeated state is no turn's end and never takes a paused session back
                await records.update(conn, session.id, claude_session_id=began)
                await context_fact(journal, conn, session, RENEWED, record)
            else:
                await _state_reported(journal, conn, session, record, at)
    except ValueError as exc:
        deferred.forget(conn, kept)  # the outbox items of the refused report go with its savepoint
        journal.env.log(
            f"runner.journal state_unreadable vm_id={journal.vm.id} session_id={session.id} seq={record.seq}"
            f" error={type(exc).__name__}"
        )
        await fail(conn, journal.env.outbox, session.id, UNREADABLE, at=str(journal.env.at()))
    updated = await records.get(conn, session.id)
    assert updated is not None
    for observer in journal.observers:
        await observer.handle(journal, conn, updated, record.body)


async def _state_reported(
    journal: Any, conn: AsyncConnection[Any], session: LocalSession, record: JournalRecord, at: str
) -> None:
    """Every `session.state` record but a marked new conversation (`renewal`): its transition, and the facts of a
    turn's end."""
    await _apply_state(journal, conn, session, record, at)
    if record.body.get("state") == "idle" and session.state != "idle":  # a turn's end, not an ID update
        ended = TURN_FINISHED if record.body.get("stop_error") is None else TURN_FAILED
        await context_fact(journal, conn, session, ended, record)
        await target_moved(journal, conn, session, record)
        await stopped_early(journal, conn, session, record, at)
        await turn_checked(journal, conn, session, record)
    elif record.body.get("state") == "suspended":
        if await _vouches(conn, session):  # behind the transition, when this record makes it
            await context_fact(journal, conn, session, SUSPENSION_READ, record)
    elif renewed(session, record) and not await guest_features.current_guest(conn, session.vm_id, RENEWALS):
        await context_fact(journal, conn, session, RENEWED, record)


async def _vouches(conn: AsyncConnection[Any], session: LocalSession) -> bool:
    """Whether the runner may send `RENEWAL_WATCHED` and `SUSPENSION_READ` for the session as it was before the record:
    its guest marks new conversations, and the record is not one a resume has overtaken."""
    return session.state != "resuming" and await guest_features.current_guest(conn, session.vm_id, RENEWALS)


PLATFORM_TURN = "platform_prompt"
"""The reason of a `working` transition that a prompt of the platform started (a conflict notice of the watch, a
continuation): the hub counts only the other `working` transitions as delivered prompts of a person
(`agent_hub.sessions.prompts`)."""


TYPED_TURN = "typed_prompt"
"""The reason of a `working` transition of a session that text typed straight into its pane started (KONZEPT E-52;
the person's window of E-56, since 2026-12-04 also on a subagent's pane): no prompt of the hub's queue (nor an
instruction of a subagent's parent) was delivered with it, so the hub does not count it either - else the next prompt
a person sends through the platform would count as delivered and never reach the session."""


async def platform_prompt(conn: AsyncConnection[Any], session_id: str, prompt_id: object) -> bool:
    """Whether the accepted prompt is one the runner wrote itself for this session (`runner.platform_prompt`, every
    such prompt is stored there before it is handed to the guest: `credentials.acting.continuation`)."""
    if not isinstance(prompt_id, str) or not _UUID_RE.fullmatch(prompt_id):
        return False
    cur = await conn.execute(
        "SELECT 1 FROM runner.platform_prompt WHERE prompt_id = %s::uuid AND session_id = %s::uuid",
        (prompt_id, session_id),
    )
    return await cur.fetchone() is not None


DELIVERED_SQL = "SELECT 1 FROM runner.prompt_delivery WHERE event_id = %s::uuid AND session_id = %s::uuid"
"""A prompt of the hub's queue the runner handed to a main session (`runner.prompt_delivery`, the first one too)."""
INSTRUCTED_SQL = (
    "SELECT 1 FROM runner.subagent_instruction WHERE operation_id = %s::uuid AND child_session_id = %s::uuid"
    " UNION ALL SELECT 1 FROM runner.operation WHERE id = %s::uuid AND child_session_id = %s::uuid"
)
"""An instruction of a subagent's parent (`runner.subagent_instruction`; the `subagent.request` that started a child
from before the instructions, its prompt ID is the operation's ID)."""


async def turn_reason(conn: AsyncConnection[Any], session: LocalSession, prompt_id: object) -> str | None:
    """The reason of the `working` transition of an accepted prompt: `PLATFORM_TURN` for a prompt the runner wrote,
    `TYPED_TURN` for a turn of no prompt the runner delivered - for a main session none of the hub's queue
    (`DELIVERED_SQL`), for a subagent none of its parent's instructions (`INSTRUCTED_SQL`): text a person typed into its
    pane (E-56, change of 2026-12-04) -, else None: a delivered prompt of a person or an instruction of the parent."""
    if await platform_prompt(conn, session.id, prompt_id):
        return PLATFORM_TURN
    delivered = isinstance(prompt_id, str) and _UUID_RE.fullmatch(prompt_id) is not None
    if delivered:
        if session.depth == 0:
            cur = await conn.execute(DELIVERED_SQL, (prompt_id, session.id))
        else:
            cur = await conn.execute(INSTRUCTED_SQL, (prompt_id, session.id, prompt_id, session.id))
        delivered = await cur.fetchone() is not None
    return None if delivered else TYPED_TURN


async def _turn_began(
    journal: Any, conn: AsyncConnection[Any], session: LocalSession, prompt_id: object, kind: str | None
) -> None:
    """The new turn of a main session for a cut (`sessions.moving`, ADR-631 section 6): its prompt, how it began and
    the store time of this transaction - the time an operation journaled after it in the same page is stamped with as
    well, so none of them is taken for an earlier one."""
    cur = await conn.execute("SELECT extract(epoch FROM now())::float8")
    row = await cur.fetchone()
    assert row is not None
    moves_of(journal.env.context).turn_began(session.id, session.task_id, prompt_id, kind, float(row[0]))


TURN_ENDS = frozenset({"idle", "suspended", "stopping", "stopped", "failed"})
"""States a main session's turn ends with: its turn is forgotten (`sessions.moving.Moves.turns`), so a turn that
ended is never taken for the running one of a cut."""
MOVED_END = moving.MOVED_END
"""The reason of the `stopped` transition of a main session released or cut for a move (ADR-631 sections 3 and 6),
also when the guest's report of the end comes before the device's own (`sessions.moving.move_end`)."""


UNREADABLE = "guest_unreachable"
"""The failure reason of a session whose guest report could not be read or applied: the guest did not answer in a
form the runner understands (`15-prerequisites.md`)."""


def _resumed_ready(session: LocalSession, fields: dict[str, object]) -> str:
    """The target of the ready report (`prompt_delivering`) of a `resuming` session's agent. `idle` for one woken for a
    person's terminal (E-56), a Telegram text (ADR-706), a monitor run or a platform prompt (`wake_vm`, ADR-1495 section
    7): no prompt of the runner's queue follows. Else no transition, the acceptance of its prompt is awaited; the note
    in `fields` lets the session rest when that prompt falls away (`prompts.resume.Resumer.rest`)."""
    if session.resume_reason in WAKE_REASONS:
        return "idle"
    fields["resume_reason"] = AGENT_READY
    return "prompt_delivering"


def _ended_by(target: str, reason: str | None, record: JournalRecord) -> str | None:
    """The reason of the transition to `target`: for an `idle` without one, the class of a turn the model provider
    refused (`MODEL_STOPS`, ADR-4581), so the hub names the stop on the session and on its task; the runner only
    carries the guest's error class."""
    if target == "idle" and reason is None:
        return MODEL_STOPS.get(str(record.body.get("stop_error")))
    return reason


async def _apply_state(
    journal: Any, conn: AsyncConnection[Any], session: LocalSession, record: JournalRecord, at: str
) -> None:
    state, reason, claude_id = _state_fields(record)
    fields: dict[str, object] = {}
    if claude_id is not None and claude_id != session.claude_session_id:
        fields["claude_session_id"] = claude_id
    if state == "prompt_refused":
        detail: dict[str, object] = {"reason": reason}
        await _audit(journal, conn, session, action="session.prompt_refused", result="rejected", detail=detail)
        if fields:
            await records.update(conn, session.id, **fields)
    else:
        target = "working" if state == "prompt_accepted" else state
        if target == "prompt_delivering" and session.state == "resuming":
            target = _resumed_ready(session, fields)
        if state == "prompt_accepted":
            # the hub never counts a turn of the platform's own prompt or of typed text as a delivered prompt
            kind = await turn_reason(conn, session, record.body.get("prompt_id"))
            reason = kind or reason
            if session.depth == 0:
                await _turn_began(journal, conn, session, record.body.get("prompt_id"), kind)
                # every accepted prompt is a new turn, also typed text and a platform prompt (#2310)
                await records.turn_began(conn, session.id)
        elif session.depth == 0 and target in TURN_ENDS:
            # the turn ended: it is never cut (ADR-631 section 6), only the next one that begins
            moves_of(journal.env.context).turns.pop(session.id, None)
        reason = _ended_by(target, reason, record)
        outbox = journal.env.outbox
        if target == "failed":
            assert reason is not None
            report = reports_restore(journal.env)
            details = end_details(record.body.get("details"))
            moved = await fail(
                conn, outbox, session.id, reason, at=at, fields=fields, details=details, report_restore=report
            )
        else:
            extra = None
            ending = await move_end(conn, journal.env.context, session.id) if target == "stopped" else None
            if ending is not None:
                # a session released or cut for a move ends with `device_short` (and the cut), whoever reports it first
                reason, extra = MOVED_END, ending
            moved = await records.advance(
                conn, outbox, session.id, target, at=at, reason=reason, fields=fields, extra=extra
            )
        if moved is not None:
            journal.reached(session.id, target)


# -- device events ---------------------------------------------------------------------------------------------------


def _hook_denied(body: Mapping[str, Any]) -> dict[str, object] | None:
    """The `hook.denied` detail of a PreToolUse deny (tool and rule only), else None."""
    tool, rule = body.get("tool"), body.get("rule")
    if body.get("event") != "PreToolUse" or body.get("decision") != "deny":
        return None
    if not isinstance(tool, str) or not _TOOL_RE.fullmatch(tool) or type(rule) is not int or rule not in DENY_RULES:
        return None
    return {"tool": tool, "rule": rule}


def event_handler(kind: str) -> Callable[[Any, AsyncConnection[Any], JournalRecord], Any]:
    async def handle(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
        session = await journal.session(conn, record)
        if session is None:
            return
        body = clip(kind, cap(kind, contentfree.record_body(kind, record.body)))
        ref = contentfree.MARK if kind in contentfree.KINDS else ""
        await session_event(conn, journal.env.outbox, session, kind=kind, body=body, ts=_ts(record, journal), ref=ref)
        if kind == "session.hook":
            detail = _hook_denied(record.body)
            if detail is not None:
                await _audit(journal, conn, session, action="hook.denied", result="denied", detail=detail)
            fact = CONTEXT_FACTS.get(str(record.body.get("event")))
            if fact is not None:
                await context_fact(journal, conn, session, fact, record)

    return handle


# -- tools at the agent ---------------------------------------------------------------------------------------------


async def tools_ready(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    session = await journal.session(conn, record)
    if session is None:
        return
    tools = record.body.get("tools")
    if set(record.body) != {"tools", "at"} or type(tools) is not int or not 0 <= tools <= MAX_COUNT:
        raise JournalRecordInvalid(record.kind)
    journal.reached(session.id, "tools_ready")


# -- the draft pull request before the code ------------------------------------------------------------------------


async def pr_missing(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    """`session.pr_missing {since, at}`: the audit `session.pr_missing {since}` of the session (module docstring)."""
    session = await journal.session(conn, record)
    if session is None:
        return
    since = record.body.get("since")
    if set(record.body) != {"since", "at"} or not isinstance(since, str) or not _TIME_RE.fullmatch(since):
        raise JournalRecordInvalid(record.kind)
    await _audit(journal, conn, session, action="session.pr_missing", result="ok", detail={"since": since})


# -- guest errors ----------------------------------------------------------------------------------------------------


async def guest_error(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    code = record.body.get("code")
    shown = code if isinstance(code, str) and _CODE_RE.fullmatch(code) else "unknown"
    journal.env.log(f"runner.journal guest_error vm_id={journal.vm.id} code={shown} seq={record.seq}")
    if code not in GUEST_ERROR_CODES or record.session_id is None:
        return
    session = await journal.session(conn, record)
    if session is None:
        return
    body = {"code": cast(str, code)}
    await session_event(conn, journal.env.outbox, session, kind="session.error", body=body, ts=_ts(record, journal))
    if code == "context_overflow":
        await context_fact(journal, conn, session, OVERFLOW, record)
        if await _vouches(conn, session):
            await context_fact(journal, conn, session, RENEWAL_WATCHED, record)
    if code == "credential_missing":
        gateways.credential_missing(journal.env, session)


HANDLERS: dict[str, Callable[..., Any]] = {
    "session.state": session_state,
    **{kind: event_handler(kind) for kind in EVENT_KINDS},
    "session.tools_ready": tools_ready,
    "session.pr_missing": pr_missing,
    "guest.error": guest_error,
}
