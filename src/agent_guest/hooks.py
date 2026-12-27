"""Claude Code HTTP hooks of the API process: ``POST /hooks/<Event>`` for the 18 events (05-runner.md section 5.2).

Every request:

1. ``Authorization: Bearer <session token>`` -> ``session.resolve`` over ``api.sock`` (constant-time in the control
   process, bound to the UID of the connecting process, ``peer.py``); a missing, unknown or foreign token answers
   ``401 unauthorized``, and after too many failed checks of that UID ``429 rate_limited`` (``authguard.py``).
2. Fault switch (``fault.py``): with ``AGENT_GUEST_FAULT_HOOKS`` ``500`` or ``open`` in a TEST_MODE golden
   (``test_mode`` true in the golden's ``install.json``) the hook is journaled with ``decision: "none"`` and answered
   ``500``; ``500`` keeps the fail-closed reaction of step 6, ``open`` suppresses it (attack suite: the OS layer alone
   must hold). Elsewhere the switch has no effect.
3. The body (at most ``HOOK_MAX_BODY`` bytes, strict JSON, ``contracts/mcp/hooks/<Event>.request.json``) is read. A
   body that cannot be read fails closed (decision 36 of CTR-02): PreToolUse ``deny`` ``input_invalid`` (rule 4),
   UserPromptSubmit ``block``, every other event ``{}``; it never answers with an error.
4. The decision (03-api.md section 8.2):

   - ``PreToolUse``: ``hook.pre_tool_use`` (policy as root, journal) -> allow / deny with the fixed reason; for
     ``AskUserQuestion`` the op also carries the ``question`` built from the tool input (rule 1a: the control process
     requests ``human.question`` for a main session)
   - ``UserPromptSubmit``: ``prompt.check`` (registry, journal, ``prompt_accepted`` / ``prompt_refused``) -> ``{}`` or
     the block; an accepted prompt whose registration carries a sender line (ADR-083 section 1) answers it as
     ``hookSpecificOutput.additionalContext`` - part of the decision, not an addon: it comes first, addon texts
     follow after a blank line (``mcp/objects.json#/$defs/speaker_context``), and an addon text that would break the
     answer is dropped without touching the line
   - every other event: journal ``session.hook {event, tool?, decision: "none"}`` and answer ``{}``;
     ``SubagentStart`` also ``guest.error subagent_hook_seen``; ``PostToolUse`` for ``Write``/``Edit`` also
     ``session.tool`` (``hook.post_tool_use``) and the file hint ``file_changed(session, path)``. ``Stop`` and
     ``StopFailure`` are only journaled here; the state change belongs to the addons of GST-06 and RUN-11.

5. Hook addons (``hook_addons/<name>.py:ADDON``, a ``HookAddon``, ADR-027 section 4) run in module order for the
   events they list, after the decision, with a ``HookCall``. For PreToolUse, PostToolUse and an accepted
   UserPromptSubmit (``call.decorate``) a returned text becomes ``hookSpecificOutput.additionalContext`` (several
   texts joined by a blank line); for every other event (``Stop`` included) and for a blocked prompt the answer stays
   exactly as decided, and an addon must not consume anything it could not deliver. An addon that raises, returns
   text where it cannot be attached, or makes the answer violate its response schema is skipped (its text dropped),
   counted and journaled as ``guest.error hook_handler_failed``; the decision itself never changes.
6. Fail closed (ADR-064 section 2, ADR-371 stage 2): a decision hook (``DECISION_EVENTS``: ``UserPromptSubmit``,
   ``PreToolUse``, ``Stop``, ``StopFailure``) is decided in a worker thread and answered within ``DECISION_SECONDS``
   (below the server's ``HANDLER_TIMEOUT``): the decided answer
   (with the addon texts that are ready), else the closed answer - ``PreToolUse`` ``deny``, ``UserPromptSubmit``
   ``block``, ``{}`` for ``Stop``/``StopFailure``; the router answers the same closed answer when even its own
   ``HANDLER_TIMEOUT`` passed (``Route.on_timeout``). The decision ops carry ``answer_by``
   (``ANSWER_MARGIN_SECONDS`` before the deadline): a decision the control process takes after it is the closed one
   (no prompt accepted, no question asked, the deny journaled), and once the closed answer left, no decision op is sent
   at all (``prompt.check`` with ``prompt`` null: the refusal). A decision that still comes later is counted
   (``guest.error hook_handler_failed``); it ends the session only when the guest's state contradicts what Claude Code
   got (a prompt accepted that Claude Code saw blocked). The control calls of a turn's end are tried again
   (``TURN_RETRY_SECONDS``, about half a minute; its answer is ``{}`` anyway) - the session lookup and the idle
   addon's ``session.turn_ended`` (idempotent) also after a call that was sent but not answered in time, the record
   ``session.hook`` only when it never reached the control process; a record that still fails is only counted. So a
   control process busy for a while (large file transfers of several sessions) does not lose the turn's end and does
   not end the session. The workers are bounded like the server's handlers (``WORKERS``): when all are busy a
   ``PreToolUse`` or ``UserPromptSubmit`` is answered closed at once. An addon of a decorated answer does not run once
   Claude Code has its answer (it would consume what it cannot deliver; a text that was ready too late is counted and
   lost).
   Reported to the control process (``session.hook_failed``), which ends the session with ``hook_unavailable``: the
   fault switch ``500``; a failing decision of ``UserPromptSubmit`` - except a refusal and a check that never reached
   the control process (``apisock.NOT_SENT``: it accepted nothing, Claude Code has its ``block``) -, or of
   ``Stop``/``StopFailure`` after its attempts (a ``PreToolUse`` gets its ``deny``, the tool never runs); a failing
   addon of ``Stop``/``StopFailure`` after its attempts (it ends the turn); an answer that still left
   ``HOOK_TIMEOUT_SECONDS`` or longer after the request (this process itself was held up and Claude Code went on
   without it; reported as soon as the session is known). The other events only journal ``guest.error``.

If the control process cannot be reached or an op fails, PreToolUse and UserPromptSubmit still fail closed (deny
``input_invalid`` / block, nothing journaled); ``Stop``/``StopFailure`` answer ``{}``; every other event answers
``503`` (Claude Code then continues: layer 1 and the OS sandbox still hold, 05 section 5.5). ``STATS`` counts errors,
injected faults, denies and blocks of this process (``agent_runner_session_hook_errors_total`` is derived by the
runner from the ``guest.error hook_handler_failed`` records).
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from email.message import Message
from functools import partial
from typing import Any, Literal, cast

from agent_guest import capacity, contentfree, peer, registry
from agent_guest.apisock import NOT_SENT, SENT, ApiClient, ApiSockError, AuthLimited
from agent_guest.config import GuestConfig
from agent_guest.fault import fault_mode, guard_suppressed
from agent_guest.policy import (
    ASK_TOOL,
    BLOCK_REASON,
    PATH_KEYS,
    PATTERN_KEYS,
    TOOL_NAME_RE,
    WRITE_TOOLS,
    deny_reason,
    question_text,
)
from agent_guest.routing import (
    CHUNK,
    BodyReader,
    HttpError,
    Request,
    Response,
    Route,
    json_response,
    parse_json,
    rate_limited,
)
from agent_guest.sandbox.settings import HOOK_TIMEOUT_SECONDS
from agent_guest.server import HANDLER_TIMEOUT, ApiContext

EVENTS: tuple[str, ...] = (
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionRequest",
    "PermissionDenied",
    "Notification",
    "Stop",
    "StopFailure",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PostCompact",
    "ConfigChange",
    "InstructionsLoaded",
    "CwdChanged",
)
DECORATED_EVENTS = frozenset({"PreToolUse", "PostToolUse", "UserPromptSubmit"})
HOOK_MAX_BODY = 16 * 1024 * 1024
DRAIN_MAX_BODY = 64 * 1024 * 1024
ROUTE_MAX_BODY = 10**16 - 1
MAX_POLICY_INPUT = 1024 * 1024
MAX_COUNT = 9007199254740991
FAULT_STATUS = 500
FAULT_REASON = "fault injected"
BODY_INVALID_REASON = "hook body invalid"
_TOOL_USE_ID_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


@dataclass(frozen=True)
class HookCall:
    """What an addon sees: the event, the session, the parsed body (``None`` if unreadable) and the decision."""

    event: str
    session_id: str
    body: Mapping[str, Any] | None
    decision: str
    decorate: bool
    told: list[Callable[[], object]] = field(default_factory=list, compare=False)
    """What an addon wants called once the answer with its text goes to Claude Code (``_told``); never called when the
    text cannot reach it."""


AddonHandler = Callable[[ApiContext, HookCall], str | None]


@dataclass(frozen=True)
class HookAddon:
    """``hook_addons/<name>.py:ADDON``: the events it wants and the function returning an optional context text."""

    events: frozenset[str]
    handle: AddonHandler


class HookStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = {"errors": 0, "faults": 0, "denies": 0, "blocks": 0, "unauthorized": 0}

    def count(self, name: str) -> None:
        with self._lock:
            self._counts[name] += 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


STATS = HookStats()


def load_addons(package: str = registry.HOOK_ADDONS) -> list[tuple[str, HookAddon]]:
    """The discovered addons in module order; anything but a ``HookAddon`` for known events refuses the start."""
    found: list[tuple[str, HookAddon]] = []
    for name, addon in registry.hook_addons(package).items():
        if not isinstance(addon, HookAddon) or not addon.events or not addon.events <= set(EVENTS):
            raise registry.RegistryError("registry_invalid", f"{package}.{name}.ADDON")
        found.append((name, addon))
    return found


def fault_active(config: GuestConfig) -> bool:
    """The hooks answer 500 (``fault.fault_mode``: ``500`` or ``open`` in a TEST_MODE golden)."""
    return fault_mode(config) is not None


def bearer(headers: Message) -> str | None:
    values = headers.get_all("Authorization") or []
    if len(values) != 1:
        return None
    scheme, _, token = values[0].partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def file_changed(control: ApiClient, session_id: str, path: str) -> None:
    """Hint for the workspace scanner (GST-05) that ``path`` of the session was written."""
    control.call("file.changed", {"session_id": session_id, "path": path})


def _note(context: ApiContext, kind: str, body: dict[str, Any], session_id: str) -> None:
    """Journal a record whose loss must not change the answer (errors, faults)."""
    with contextlib.suppress(ApiSockError):
        context.control.append(kind, body, session_id)


def _failure(context: ApiContext, session_id: str) -> None:
    STATS.count("errors")
    _note(context, "guest.error", {"code": "hook_handler_failed"}, session_id)


def _hook_failed(context: ApiContext, session_id: str, event: str) -> None:
    """A decision hook failed (ADR-064 section 2): the control process ends the session (``hook_unavailable``). Not
    for the other events, and not with the fault switch ``open``; an unreachable control process changes nothing."""
    if event not in DECISION_EVENTS or guard_suppressed(context.config):
        return
    with contextlib.suppress(ApiSockError):
        context.control.call("session.hook_failed", {"session_id": session_id, "event": event})


def _read_body(context: ApiContext, event: str, request: Request) -> dict[str, Any] | None:
    stream = cast(BodyReader, request.stream)
    if stream.remaining > HOOK_MAX_BODY:
        # Read and drop a moderately large body so that the client still receives the closed answer.
        while 0 < stream.remaining <= DRAIN_MAX_BODY:
            stream.read(CHUNK)
        return None
    try:
        # never behind the parse gate of model requests: the decision is due within the hook timeout (HOT-55)
        value = parse_json(stream.read(), gated=False)
        # Lone surrogates parse but are no text: such a body cannot be checked (and could not cross api.sock).
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except ValueError:
        return None
    if not isinstance(value, dict) or context.schemas.errors(f"mcp/hooks/{event}.request.json", value):
        return None
    return value


def closed_answer(event: str) -> dict[str, Any] | None:
    """The fail-closed answer of PreToolUse and UserPromptSubmit (``None`` for events without a decision)."""
    if event == "PreToolUse":
        output = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": deny_reason("input_invalid"),
        }
        return {"hookSpecificOutput": output}
    if event == "UserPromptSubmit":
        return {"decision": "block", "reason": BLOCK_REASON}
    return None


def _tool(body: Mapping[str, Any] | None) -> str | None:
    name = body.get("tool_name") if body is not None else None
    return name if isinstance(name, str) and TOOL_NAME_RE.fullmatch(name) else None


def _pre_tool_use(
    context: ApiContext, session_id: str, body: dict[str, Any] | None, box: _Answer
) -> tuple[dict[str, Any], str]:
    decision: dict[str, Any]
    reduced: dict[str, Any] = {}
    if body is not None:
        tool_input = body["tool_input"]
        reduced = {key: tool_input[key] for key in (*PATH_KEYS, *PATTERN_KEYS.values()) if key in tool_input}
    closed = box.closed_sent()
    if body is None or closed or len(json.dumps(reduced)) > MAX_POLICY_INPUT:
        # an unreadable call, or one Claude Code already got the closed `deny` for (HOT-51 stage 2): no decision is
        # asked for any more (no question is created for it); the journal records the deny Claude Code got
        record: dict[str, Any] = {"event": "PreToolUse", "decision": "deny", "rule": 4}
        tool = _tool(body)
        if tool is not None:
            record["tool"] = tool
        record["reason"] = deny_reason("input_invalid")
        if closed:
            _note(context, "session.hook", record, session_id)
        else:
            context.control.append("session.hook", record, session_id)
        decision = {"decision": "deny", "reason": record["reason"]}
    else:
        args: dict[str, Any] = {"session_id": session_id, "tool_name": body["tool_name"], "tool_input": reduced}
        question = question_text(body["tool_input"]) if body["tool_name"] == ASK_TOOL else ""
        if question:
            args["question"] = question
        args["answer_by"] = box.answer_by
        decision = context.control.call("hook.pre_tool_use", args)
    output: dict[str, Any] = {"hookEventName": "PreToolUse", "permissionDecision": decision["decision"]}
    if decision["decision"] == "deny":
        STATS.count("denies")
        output["permissionDecisionReason"] = decision["reason"]
    return {"hookSpecificOutput": output}, decision["decision"]


def _user_prompt_submit(
    context: ApiContext, session_id: str, body: dict[str, Any] | None, box: _Answer
) -> tuple[dict[str, Any], str]:
    prompt = body["prompt"] if body is not None else None
    args: dict[str, Any] = {"session_id": session_id, "prompt": prompt, "answer_by": box.answer_by}
    if box.closed_sent():
        # Claude Code already saw the closed `block` (HOT-51 stage 2): the check is the refusal (`prompt` null), so
        # the registered prompt stays unused; a check that is still under way refuses after `answer_by` by itself
        args["prompt"] = None
        box.refused = True
    answer = context.control.call("prompt.check", args)
    if answer["accepted"]:
        speaker = answer.get("speaker")
        if not isinstance(speaker, str):
            return {}, "allow"
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": speaker}}, "allow"
    STATS.count("blocks")
    return {"decision": "block", "reason": BLOCK_REASON}, "block"


def _written(context: ApiContext, session_id: str, workspace: str, body: dict[str, Any]) -> None:
    """PostToolUse of Write/Edit: ``session.tool`` and the file hint (05 section 5.5). The record carries the facts of
    the call only (``contentfree.tool_record``): the path and line counts, never the written text."""
    tool_input = body["tool_input"]
    file_path = tool_input.get("file_path")
    tool_use_id = body.get("tool_use_id")
    if isinstance(tool_use_id, str) and len(tool_use_id) <= 128 and set(tool_use_id) <= _TOOL_USE_ID_CHARS:
        duration = body.get("duration_ms")
        response = body.get("tool_response", "")
        # Counted as the transcript counts the same call (contentfree.response_lines), never on its JSON text.
        record = contentfree.tool_record(
            tool_use_id,
            body["tool_name"],
            tool_input,
            contentfree.result_text(response),
            is_error=False,
            duration_ms=duration if type(duration) is int and 0 <= duration <= MAX_COUNT else 0,
            result_lines=contentfree.response_lines(response),
        )
        context.control.call("hook.post_tool_use", {"session_id": session_id, "body": record})
    if isinstance(file_path, str) and file_path and "\x00" not in file_path:
        absolute = file_path if file_path.startswith("/") else f"{workspace}/{file_path}"
        file_changed(context.control, session_id, absolute)


def _other(
    context: ApiContext, event: str, session: Mapping[str, Any], body: dict[str, Any] | None
) -> tuple[dict[str, Any], str]:
    record: dict[str, Any] = {"event": event, "decision": "none"}
    tool = _tool(body)
    if tool is not None:
        record["tool"] = tool
    if body is None:
        record["reason"] = BODY_INVALID_REASON
    context.control.append("session.hook", record, session["id"])
    if event == "SubagentStart":
        context.control.append("guest.error", {"code": "subagent_hook_seen"}, session["id"])
    if event == "PostToolUse" and body is not None and body["tool_name"] in WRITE_TOOLS:
        _written(context, session["id"], session["workspace"], body)
    return {}, "none"


def _decide(
    context: ApiContext,
    event: str,
    session: Mapping[str, Any],
    body: dict[str, Any] | None,
    box: _Answer | None = None,
) -> tuple[dict[str, Any], str]:
    if event == "PreToolUse":
        assert box is not None  # `handle` gives every decision hook its answer
        return _pre_tool_use(context, session["id"], body, box)
    if event == "UserPromptSubmit":
        assert box is not None  # `handle` gives every decision hook its answer
        return _user_prompt_submit(context, session["id"], body, box)
    if event in TURN_EVENTS:
        try:
            return _again(event, lambda: _other(context, event, session, body))
        except ApiSockError:
            # only the record of the turn's end failed (the control process is overloaded, e.g. by large file
            # transfers): counted, and the turn is still ended by its addon - the session goes on (HOT-51 stage 2)
            _failure(context, session["id"])
            return {}, "none"
    return _other(context, event, session, body)


TURN_RETRY_SECONDS = (1.0, 2.0, 4.0, 8.0, 16.0)
"""The waits before the next attempt of a control call of a turn's end (HOT-51 stage 2): its answer to Claude Code is
always `{}` and has left, so the call is tried again instead of ending the session - over about half a minute plus
the calls' own time, long enough for a control process busy with large file transfers."""
SLEEP: Callable[[float], None] = time.sleep
TURN_RETRY_BUDGET_SECONDS = sum(TURN_RETRY_SECONDS)
"""No further wait of `_again` after an attempt that found the control process away (`apisock.NOT_SENT`) once its
attempts and waits took this long: each such attempt may itself wait up to `apisock.RECONNECT_SECONDS` before anything
is sent, so the waits would otherwise stack to about 90 s of a hook worker; with the bound a turn's end gives up within
about a minute. Attempts that fail at once keep every wait of `TURN_RETRY_SECONDS`, and so does a control process that
is there but slow (`apisock.SENT`, the busy control process of HOT-51 stage 2: up to about two minutes)."""


def _again[T](event: str, call: Callable[[], T], *, repeatable: bool = False) -> T:
    """`call`, for a turn's end (`TURN_EVENTS`) again after each wait of `TURN_RETRY_SECONDS` while the control
    process cannot be reached (`ApiSockError` `unavailable`), no further wait after an attempt that found it away
    (`NOT_SENT`) once attempts and waits took `TURN_RETRY_BUDGET_SECONDS` (then one last attempt); other events once.
    A call that was sent but not answered in time (`apisock.SENT`) is repeated only when it is `repeatable`
    (idempotent: the session lookup, the turn's end `session.turn_ended`); else a repeat could write its record twice.
    This repeats after a failed call, after Claude Code already has the turn's `{}`; the wait of `ApiClient.call`
    (`apisock.RECONNECT_SECONDS`) comes before the send, within each attempt."""
    if event not in TURN_EVENTS:
        return call()
    started = MONOTONIC()
    for wait in TURN_RETRY_SECONDS:
        try:
            return call()
        except ApiSockError as error:
            if error.code != "unavailable" or (SENT in error.detail and not repeatable):
                raise
            away = NOT_SENT in error.detail
        if away and MONOTONIC() - started >= TURN_RETRY_BUDGET_SECONDS:
            break
        SLEEP(wait)
    return call()


DECISION_EVENTS = frozenset({"UserPromptSubmit", "PreToolUse", "Stop", "StopFailure"})
"""The hooks whose failure leaves Claude Code without a decision (or the turn without its end): a failure ends the
session (ADR-064 section 2)."""
TURN_EVENTS = frozenset({"Stop", "StopFailure"})
"""The hooks whose addon (``hook_addons/idle.py``) ends the turn: a failing addon is a failure of the hook."""
MONOTONIC: Callable[[], float] = time.monotonic
LATE_MARGIN_SECONDS = 1.0
"""An answer this close to Claude Code's hook timeout may arrive after it gave up (transport, its own clock): late."""


def _decorate(
    context: ApiContext,
    call: HookCall,
    answer: dict[str, Any],
    addons: Sequence[tuple[str, HookAddon]],
    due: Callable[[], bool] = lambda: True,
) -> dict[str, Any]:
    """The answer with the addons' texts; `due` False: Claude Code already has its answer, so no further addon of a
    decorated answer runs (it would consume what it cannot deliver) and a text that came too late is counted."""
    texts: list[str] = []
    for name, addon in addons:
        if call.event not in addon.events:
            continue
        if call.decorate and not due():
            break
        try:
            # the addons of a turn's end (`hook_addons/idle.py`: `session.turn_ended`) are idempotent
            text = _again(call.event, partial(addon.handle, context, call), repeatable=True)
        except Exception:
            sys.stderr.write(f"agent-guest-api: hook addon {name} failed\n")
            traceback.print_exc(file=sys.stderr)
            _failure(context, call.session_id)
            if call.event in TURN_EVENTS:
                _hook_failed(context, call.session_id, call.event)
            continue
        if text is None:
            continue
        if not call.decorate or not isinstance(text, str):
            _failure(context, call.session_id)
            continue
        texts.append(text)
    if not texts:
        return answer
    if not due():
        _failure(context, call.session_id)  # Claude Code already has its answer: the text cannot reach it
        call.told.clear()
        return answer
    output = dict(answer.get("hookSpecificOutput", {"hookEventName": call.event}))
    decided = output.get("additionalContext")
    output["additionalContext"] = "\n\n".join([decided, *texts] if isinstance(decided, str) else texts)
    decorated = {**answer, "hookSpecificOutput": output}
    if context.schemas.errors(f"mcp/hooks/{call.event}.response.json", decorated):
        _failure(context, call.session_id)
        call.told.clear()
        return answer
    return decorated


def _told(calls: Sequence[Callable[[], object]]) -> None:
    """The answer goes out now: tell the addons whose texts it carries. A failure changes nothing for Claude Code, and
    the addon hands its text out again."""
    for call in calls:
        with contextlib.suppress(ApiSockError):
            call()


DECISION_SECONDS = 8.0
"""The deadline of a decision hook's answer (HOT-51 stage 2): below the server's `HANDLER_TIMEOUT` (10 s) and well
below Claude Code's own 15 s. What is not decided by then gets the closed answer in time (`_Answer`, module docstring
step 6)."""
ANSWER_MARGIN_SECONDS = 1.5
"""The control process decides by `DECISION_SECONDS` less this margin (`answer_by`), so its decision - commit, reply
and the scheduling of this process included - still reaches the request before the deadline; after it the decision op
takes the closed answer itself."""
ROUTER_SECONDS = HANDLER_TIMEOUT - 1.5
"""After this time since the request the router may already have sent the closed answer itself (`Route.on_timeout`,
after `HANDLER_TIMEOUT`): a request whose own thread was held up this long sends the closed answer too and treats a
decision taken meanwhile as late (`_Answer.take`), so what it records always matches what Claude Code got."""


class _Answer:
    """The answer of one decision hook, shared by the request's thread and the worker that decides (HOT-51 stage 2):
    the worker sets the decided answer, then the final one (with addon texts); the request takes what is there at the
    deadline - the final answer, else the decided one without addon texts, else the closed answer - and from then on
    the worker knows what Claude Code got (`sent`)."""

    def __init__(self, fallback: Response, answer_by: float) -> None:
        self._cond = threading.Condition()
        self._fallback = fallback
        self._decided: Response | None = None
        self._final: Response | HttpError | None = None
        self.sent: Literal["final", "decided", "closed"] | None = None
        self.answer_by = answer_by
        """`time.monotonic()` (system-wide) by which the control process must have decided: after it a decision op
        takes the closed answer itself (`control_routes/prompts.answer_by`)."""
        self._session_id: str | None = None
        self._decision: str | None = None
        self._late = False
        self._reported = False
        self.overrun: tuple[str, str] | None = None
        """`(session_id, decision)` of a decision Claude Code did not get because the request overran (`take`)."""
        self.told: Sequence[Callable[[], object]] = ()
        """The confirmations of the texts in the final answer (`HookCall.told`), set before `finish`."""
        self.refused = False
        """The worker sent the refusal (`prompt.check` with `prompt` null): that call can accept nothing, so its
        failure leaves the session's state known (only the worker's thread sets and reads it)."""

    def resolved(self, session_id: str) -> str | None:
        """The worker named the hook's session; the session to report now when the answer already left too late."""
        with self._cond:
            self._session_id = session_id
            return self._report()

    def left_late(self) -> str | None:
        """The answer left so late that Claude Code went on without it; the session to report now, None while the
        worker has not named it yet (it reports once it does, `resolved`)."""
        with self._cond:
            self._late = True
            return self._report()

    def _report(self) -> str | None:
        if not self._late or self._session_id is None or self._reported:
            return None
        self._reported = True
        return self._session_id

    def closed_sent(self) -> bool:
        """Claude Code already got the closed answer: no decision may be taken any more."""
        with self._cond:
            return self.sent == "closed"

    def decided(self, response: Response, decision: str) -> bool:
        """Record the decided answer; False when Claude Code already got the closed answer."""
        with self._cond:
            if self.sent is None:
                self._decided, self._decision = response, decision
            return self.sent is None

    def addons_due(self) -> bool:
        """Whether addon texts can still reach Claude Code (nothing was sent yet)."""
        with self._cond:
            return self.sent is None

    def finish(self, response: Response | HttpError) -> None:
        """The final answer, or the error the request answers with (the router turns it into its response)."""
        with self._cond:
            self._final = response
            self._cond.notify_all()

    def take(self, timeout: float, router_at: float) -> Response | HttpError:
        """What Claude Code gets after at most `timeout`. Past `router_at` (`time.monotonic`; this thread itself was
        held up) the router may have sent the closed answer already, so the closed answer it is; a decision recorded
        before is then late (`overrun`: session and decision, for `_late`)."""
        with self._cond:
            self._cond.wait_for(lambda: self._final is not None, timeout)
            if time.monotonic() >= router_at:
                self.sent = "closed"
                if self._decision is not None and self._session_id is not None:
                    self.overrun = (self._session_id, self._decision)
                return self._fallback
            if self._final is not None:
                self.sent = "final"
                return self._final
            if self._decided is not None:
                self.sent = "decided"
                return self._decided
            self.sent = "closed"
            return self._fallback


WORKERS: int | None = None
"""The decision workers that may run at once; None: measured on the VM like the server's handlers
(`capacity.handlers(capacity.measured())`, HOT-42: no fixed number)."""


class _Workers:
    """The bound of the decision workers (HOT-51 stage 2): a worker can outlive its request (it ends its control calls
    after the answer left), so the workers are bounded like the server's handlers, not by the requests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: threading.BoundedSemaphore | None = None

    def slots(self) -> threading.BoundedSemaphore:
        with self._lock:
            if self._slots is None:
                count = WORKERS if WORKERS is not None else capacity.handlers(capacity.measured())
                self._slots = threading.BoundedSemaphore(count)
            return self._slots


_WORKERS = _Workers()


def handle(context: ApiContext, request: Request, event: str, addons: Sequence[tuple[str, HookAddon]]) -> Response:
    """Answer one hook (module docstring); a decision hook within `DECISION_SECONDS` (`_Answer`)."""
    if event not in DECISION_EVENTS:
        return _handle(context, request, event, addons, None)
    closed = closed_answer(event)
    fallback = {} if closed is None else closed
    # the deadlines count from the request's arrival (before the router's timer), not from this possibly late thread
    now = min(time.monotonic(), request.arrived if request.arrived is not None else time.monotonic())
    try:
        pool = _WORKERS.slots()
    except Exception:  # the bound could not be measured: answered closed, never 503
        sys.stderr.write(f"agent-guest-api: hook {event}: workers unavailable\n")
        STATS.count("errors")
        return json_response(fallback)
    slots: threading.BoundedSemaphore | None = pool
    if not pool.acquire(blocking=False):
        if closed is not None:
            # every worker is busy: the call is answered closed at once, nothing is decided (a tool call that never
            # runs, a prompt that stays unused and is delivered again); a turn's end is always worked (below)
            STATS.count("errors")
            return json_response(closed)
        slots = None
    answer = _Answer(json_response(fallback), now + DECISION_SECONDS - ANSWER_MARGIN_SECONDS)

    def work() -> None:
        response: Response | HttpError
        try:
            response = _handle(context, request, event, addons, answer)
        except HttpError as error:
            response = error
        except Exception:  # never leave the request without an answer
            sys.stderr.write(f"agent-guest-api: hook {event} failed\n")
            traceback.print_exc(file=sys.stderr)
            response = json_response({} if closed is None else closed)
        finally:
            if slots is not None:
                slots.release()
        answer.finish(response)

    started = MONOTONIC()
    try:
        threading.Thread(target=work, name="agent-guest-hook", daemon=True).start()
    except Exception:  # no thread could be started: the slot is freed and the call answered closed, never 503
        if slots is not None:
            slots.release()
        sys.stderr.write(f"agent-guest-api: hook {event}: worker not started\n")
        STATS.count("errors")
        return json_response(fallback)
    response = answer.take(max(0.0, now + DECISION_SECONDS - time.monotonic()), now + ROUTER_SECONDS)
    if answer.overrun is not None:
        # this thread was held up past the router's time: Claude Code got the closed answer, not the decision
        _late(context, answer.overrun[0], event, answer.overrun[1])
    if MONOTONIC() - started >= HOOK_TIMEOUT_SECONDS - LATE_MARGIN_SECONDS:
        # this process itself was held up so long that Claude Code went on without the answer (ADR-064 section 2);
        # reported now, or by the worker as soon as it named the session
        _left_late(context, answer.left_late(), event)
    elif answer.sent == "final":
        _told(answer.told)
    if isinstance(response, HttpError):
        raise response
    return response


def _left_late(context: ApiContext, session_id: str | None, event: str) -> None:
    """Report the session whose answer left after Claude Code's hook time (it may have acted without the decision)."""
    if session_id is not None:
        _failure(context, session_id)
        _hook_failed(context, session_id, event)


def _late(context: ApiContext, session_id: str, event: str, decision: str) -> None:
    """The decision came after Claude Code got the closed answer (HOT-51 stage 2): counted; the session ends only when
    the guest's state now contradicts what Claude Code got - an accepted prompt that Claude Code saw blocked. A tool
    call answered `deny` in time never ran, and a turn's end needs no decision (its addon still ends the turn)."""
    _failure(context, session_id)
    if event == "UserPromptSubmit" and decision == "allow" and not guard_suppressed(context.config):
        # the session is `working` while Claude Code never started the turn: it must end, also when the control
        # process is overloaded right now - tried again (`session.hook_failed` is idempotent: an ended session
        # answers `ended: false`), logged when it never got through
        args = {"session_id": session_id, "event": event}
        for wait in (*TURN_RETRY_SECONDS, None):
            try:
                context.control.call("session.hook_failed", args)
                return
            except ApiSockError:
                if wait is not None:
                    SLEEP(wait)
        sys.stderr.write("agent-guest-api: a late accepted prompt could not be reported\n")


def _handle(
    context: ApiContext,
    request: Request,
    event: str,
    addons: Sequence[tuple[str, HookAddon]],
    box: _Answer | None,
) -> Response:
    started = MONOTONIC()
    token = bearer(request.headers)
    closed = closed_answer(event)
    uid = peer.peer_uid(context.config.peer_table, request.server, request.peer)
    try:
        session = _again(event, lambda: context.control.resolve_session(token, uid), repeatable=True)
    except AuthLimited as error:
        STATS.count("unauthorized")
        return rate_limited(error.retry_after)
    except ApiSockError:
        STATS.count("errors")
        if closed is not None:
            return json_response(closed)
        if event in TURN_EVENTS:
            # Claude Code gets the turn's `{}` (its answer has no decision) after the attempts of `_again`; the session
            # cannot be named, so nothing can be reported for it (logged)
            sys.stderr.write(f"agent-guest-api: hook {event}: control process unreachable\n")
            return json_response({})
        raise HttpError("unavailable") from None
    if session is None:
        STATS.count("unauthorized")
        raise HttpError("unauthorized")
    session_id = session["id"]
    if box is not None:
        _left_late(context, box.resolved(session_id), event)
    if fault_active(context.config):
        STATS.count("faults")
        _note(context, "session.hook", {"event": event, "decision": "none", "reason": FAULT_REASON}, session_id)
        _note(context, "guest.error", {"code": "hook_handler_failed"}, session_id)
        _hook_failed(context, session_id, event)
        return json_response({"error": "unavailable"}, FAULT_STATUS)
    body = _read_body(context, event, request)
    return _answer(context, event, session, body, addons=addons, box=box, started=started)


def _answer(
    context: ApiContext,
    event: str,
    session: Mapping[str, Any],
    body: dict[str, Any] | None,
    *,
    addons: Sequence[tuple[str, HookAddon]],
    box: _Answer | None,
    started: float,
) -> Response:
    """The decision with the addons' texts (module docstring, steps 4 to 6)."""
    session_id = session["id"]
    closed = closed_answer(event)
    try:
        answer, decision = _decide(context, event, session, body, box)
    except Exception as error:
        if not isinstance(error, ApiSockError):
            sys.stderr.write(f"agent-guest-api: hook {event} failed\n")
            traceback.print_exc(file=sys.stderr)
        _failure(context, session_id)
        refused = box is not None and box.refused
        # a check that never reached the control process (it stayed away longer than `apisock.RECONNECT_SECONDS`)
        # accepted nothing either: its state is known. An `unavailable` the control process answered itself may come
        # after the acceptance was committed: its state is unknown, the session ends.
        unsent = (
            event == "UserPromptSubmit"
            and isinstance(error, ApiSockError)
            and error.code == "unavailable"
            and NOT_SENT in error.detail
        )
        if event != "PreToolUse" and not refused and not unsent:
            # a tool call gets its `deny` (it never runs); a prompt or a turn's end whose state is unknown ends. A
            # refusal that failed accepted nothing: the prompt stays unused, Claude Code has its `block` - counted only
            _hook_failed(context, session_id, event)
        if closed is not None:
            return json_response(closed)
        if event in TURN_EVENTS:
            return json_response({})  # a turn's end has no decision: its answer is always `{}`
        raise HttpError("unavailable") from None
    if box is not None and not box.decided(json_response(answer), decision):
        _late(context, session_id, event, decision)
    decorate = event in DECORATED_EVENTS and decision != "block"
    if decorate and box is not None and not box.addons_due():
        return json_response(answer)  # Claude Code has its answer: an addon must not consume what it cannot deliver
    call = HookCall(event=event, session_id=session_id, body=body, decision=decision, decorate=decorate)
    answer = _decorate(context, call, answer, addons, box.addons_due if box is not None else lambda: True)
    if box is not None:
        box.told = call.told
    elif MONOTONIC() - started >= HOOK_TIMEOUT_SECONDS - LATE_MARGIN_SECONDS:
        # Claude Code waited no longer and went on without this answer (ADR-064 section 2)
        _failure(context, session_id)
        _hook_failed(context, session_id, event)
    else:
        _told(call.told)
    return json_response(answer)


def routes(addons: Sequence[tuple[str, HookAddon]]) -> list[Route]:
    """One route per event; the body is read by the handler so that an unreadable body still gets an answer."""

    def route(event: str) -> Route:
        def handler(context: ApiContext, request: Request) -> Response:
            return handle(context, request, event, addons)

        closed = closed_answer(event)
        fallback = None if event not in DECISION_EVENTS else {} if closed is None else closed
        return Route(
            "POST",
            f"/hooks/{event}",
            handler,
            body="raw",
            max_body=ROUTE_MAX_BODY,
            on_timeout=None if fallback is None else partial(json_response, fallback),
        )

    return [route(event) for event in EVENTS]
