"""Prompt registration on the control socket and the prompt-origin op of ``api.sock`` (05-runner.md section 5.4).

* ``POST /v1/sessions/{id}/prompts {prompt_id, text, speaker?, first?}`` -> ``{"state": "registered"}``: the only way
  a prompt hash enters ``prompt_registry`` (05 section 4.6 no. 7), with the sender line of its verified author
  (ADR-083 section 1). ``first`` true queues it behind the prompt in delivery, ahead of the other waiting ones (the
  hub's priority-1 order, ADR-1088 section 6, ``delivery.Delivery.submit``); a guest without it refuses the field.
  ``turn`` (the hub's continuation of an early stop, guest change ``WORK-THROUGH-HANDOVER``) registers it only while
  the session's count of accepted prompts is that turn, else ``409 state_conflict`` (``prompts`` module docstring).
  ``again`` true with ``turn`` (the runner's registration again of that continuation) creates nothing: it queues the
  delivery again only while the unused row of exactly that prompt still holds that turn, else ``409 state_conflict``.
  ``attempt`` (the runner's identity of that registration; without ``turn`` since the guest change
  ``COORDINATOR-ATTEMPT``) is kept with the row and named in its ``prompt_accepted`` and ``prompt_refused``.
  ``shared`` true (guest change ``NOTICES-ONE-TURN``, ADR-5761) lets a notice of the platform go into one turn with
  the shared ones beside it (``bundles``); with ``first`` or ``turn`` it says nothing.
  Unknown session ``404 not_found``; stopped or failed session, or a ``prompt_id`` that was already accepted,
  ``409 state_conflict``; the same ``prompt_id`` with another text ``409 id_conflict``. The registered prompt is then
  queued for the explicitly selected Codex lifecycle or for delivery into the Claude TUI (``delivery.py``, GST-06);
  the result arrives through the journal (``session.state`` ``prompt_accepted`` / ``prompt_refused``).
* op ``prompt.check {session_id, prompt: string | null} -> {accepted, speaker}`` - the UserPromptSubmit decision of
  the API process (``prompts.PromptRegistry.decide``) with the sender line of exactly the row it accepted, read in
  the same transaction (``null``: refused, or a row without one; for notices that share the turn their different lines,
  a blank line between two of them); ``prompt`` ``null`` stands for a hook body that
  could not be read (refused). With ``answer_by`` (HOT-51 stage 2) a decision taken after that time - the API process
  has already answered Claude Code with the closed ``block`` - is the refusal, so the registered prompt stays unused
  and its delivery goes on as after any refusal. After a refusal, also one without a text, every notice the guest keeps
  that waits in no queue is queued again (``delivery.recover``, ADR-5761). An accepted prompt closes the session's
  compaction window (``turns.close``): the turn it starts is confirmed. For a session started with the hub's
  early-stop rule an accepted prompt that is not the platform's sets the scope of its last instruction of a person (``turn_rules.prompt_accepted``,
  pull request #2194, the same for the piped programs' worker): the text is read there and kept nowhere, only the
  word of its scope is.
* ``SESSION_EVENTS["agent_starting"]`` - the TUI-ready watcher of ``delivery.py`` (``prompt_delivering`` and the
  deferred initial prompt).
* ``STARTUP`` - after a restart of the control process the TUI-ready watcher of every ``agent_starting`` session is
  started again (KOR-02). Queued prompts are lost with the process; the runner sends a prompt that was handed over but
  has no result again (RUN-05 decision 9), and the registry's ``prompt_id`` keying makes that safe. The notices the
  journal keeps are queued again here for every session that takes input (``delivery.recover``, ADR-5761); those of a
  session whose agent starts or rests follow once its TUI is ready.
"""

from __future__ import annotations

import math
import sys
import traceback
from typing import Any

from agent_guest import delivery, sessions, turn_rules
from agent_guest.control import ControlContext
from agent_guest.control_routes import turns
from agent_guest.prompts import AGAIN, ATTEMPT, SHARED, TURN, PromptRegistry, normalise
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.state import StateError


def register(context: ControlContext, request: Request) -> Response:
    registry = PromptRegistry(context.journal, context.state)
    try:
        registry.register(
            request.params["id"],
            request.data["prompt_id"],
            request.data["text"],
            request.data.get("speaker"),
            request.data.get(TURN),
            again=request.data.get(AGAIN) is True,
            attempt=request.data.get(ATTEMPT),
        )
    except StateError as error:
        raise HttpError(error.code) from None
    first = request.data.get("first") is True
    # a continuation answers one turn and a `first` prompt is an order of its own: neither ever shares a turn
    shared = request.data.get(SHARED) is True and not first and TURN not in request.data
    manager = sessions.manager(context)
    try:
        codex = manager.submit_codex(request.params["id"], request.data["prompt_id"], request.data["text"], shared)
    except sessions.SessionError as error:
        raise HttpError(error.code) from None
    if not codex:
        delivery.manager(context).submit(
            request.params["id"], request.data["prompt_id"], request.data["text"], first, shared
        )
    return json_response({"state": "registered"})


def answer_by(args: dict[str, Any]) -> float | None:
    """The optional ``answer_by`` of a decision op: the system-wide monotonic time (``time.monotonic``, the same clock
    in every process of the VM) by which the API process must have the decision; after it the API process has given
    Claude Code the closed answer, so the decision must be that closed one too (HOT-51 stage 2)."""
    value = args.get("answer_by")
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise StateError("request_invalid")
    return float(value)


def check(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id, prompt = args.get("session_id"), args.get("prompt")
    if not {"session_id", "prompt"} <= set(args) <= {"session_id", "prompt", "answer_by"}:
        raise StateError("request_invalid")
    if not isinstance(session_id, str) or (prompt is not None and not isinstance(prompt, str)):
        raise StateError("request_invalid")
    registry = PromptRegistry(context.journal, context.state)
    # typed text is refused only while the guest writes a prompt into the pane, or when it is the text of a prompt whose
    # delivery was just refused (a late hook must not run that failed prompt as a turn of no platform prompt)
    writing = delivery.delivering(context, session_id) or delivery.withdrawn(context, session_id, prompt)
    accepted, speaker = registry.decide(session_id, prompt, answer_by=answer_by(args), delivering=writing)
    if accepted:
        turns.close(context, session_id)  # a confirmed turn needs no compaction window (`turns`)
        _note(context, session_id, prompt, speaker)
    else:
        delivery.recover(context, session_id)  # no notice is stranded, whatever text was refused and also without one
    return {"accepted": accepted, "speaker": speaker}


def _note(context: ControlContext, session_id: str, prompt: str | None, speaker: str | None) -> None:
    """The scope of an accepted instruction of a person for the early-stop rule, as the piped programs' worker sets it
    (`agent_guest.turn_rules.prompt_accepted`, pull request #2194); a rule that cannot be applied changes nothing
    about the decision."""
    try:
        meta = sessions.manager(context)._meta(session_id)
    except Exception:  # the prompt's decision never fails for the check
        sys.stderr.write("agent-guest-control: early-stop scope failed\n")
        traceback.print_exc(file=sys.stderr)
        return
    turn_rules.prompt_accepted(context, meta, session_id, None if prompt is None else normalise(prompt), speaker)


ROUTES = [
    Route(
        "POST",
        "/v1/sessions/{id}/prompts",
        register,
        request_schema="guest/session-prompts.request.json",
        path_params={"id": "common.json#/$defs/uuid"},
    )
]
API_OPS = {"prompt.check": check}


def agent_starting(context: ControlContext, session_id: str) -> None:
    if sessions.manager(context).agent_kind(session_id) == "claude":
        delivery.manager(context).agent_starting(session_id)


def startup(context: ControlContext) -> None:
    for session in context.state.sessions():
        if session.state == "agent_starting" and sessions.manager(context).agent_kind(session.id) == "claude":
            delivery.manager(context).agent_starting(session.id)
        elif session.state in delivery.READY_STATES | {"working"}:
            delivery.recover(context, session.id)


STARTUP = startup
SESSION_EVENTS = {"agent_starting": agent_starting}
