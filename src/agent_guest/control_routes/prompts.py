"""Prompt registration on the control socket and the prompt-origin op of ``api.sock`` (05-runner.md section 5.4).

* ``POST /v1/sessions/{id}/prompts {prompt_id, text, speaker?}`` -> ``{"state": "registered"}``: the only way a
  prompt hash enters ``prompt_registry`` (05 section 4.6 no. 7), with the sender line of its verified author
  (ADR-083 section 1). Unknown session ``404 not_found``; stopped or failed session,
  or a ``prompt_id`` that was already accepted, ``409 state_conflict``; the same ``prompt_id`` with another text
  ``409 id_conflict``. The registered prompt is then queued for delivery into the TUI (``delivery.py``, GST-06); the
  result arrives through the journal (``session.state`` ``prompt_accepted`` / ``prompt_refused``).
* op ``prompt.check {session_id, prompt: string | null} -> {accepted, speaker}`` - the UserPromptSubmit decision of
  the API process (``prompts.PromptRegistry.decide``) with the sender line of exactly the row it accepted, read in
  the same transaction (``null``: refused, or a row without one); ``prompt`` ``null`` stands for a hook body that
  could not be read (refused). For typed text it asks the root tmux server whether a write client of the pane sent
  keys just before (``attach.keyed``) and marks the acceptance ``keyed`` then (KONZEPT E-58, ADR-680). With
  ``answer_by`` (HOT-51 stage 2) a decision taken after that time - the API process has already answered Claude Code
  with the closed ``block`` - is the refusal, so the registered prompt stays unused and its delivery goes on as after
  any refusal.
* ``SESSION_EVENTS["agent_starting"]`` - the TUI-ready watcher of ``delivery.py`` (``prompt_delivering`` and the
  deferred initial prompt).
* ``STARTUP`` - after a restart of the control process the TUI-ready watcher of every ``agent_starting`` session is
  started again (KOR-02). Queued prompts are lost with the process; the runner sends a prompt that was handed over but
  has no result again (RUN-05 decision 9), and the registry's ``prompt_id`` keying makes that safe.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

from agent_guest import attach, delivery, sessions
from agent_guest.control import ControlContext
from agent_guest.prompts import PromptRegistry
from agent_guest.routing import HttpError, Request, Response, Route, json_response
from agent_guest.state import StateError

WALL: Callable[[], float] = time.time
"""Unix time, the clock of tmux's `client_activity` (`attach.keyed`)."""


def register(context: ControlContext, request: Request) -> Response:
    registry = PromptRegistry(context.journal, context.state)
    try:
        registry.register(
            request.params["id"], request.data["prompt_id"], request.data["text"], request.data.get("speaker")
        )
    except StateError as error:
        raise HttpError(error.code) from None
    delivery.manager(context).submit(request.params["id"], request.data["prompt_id"], request.data["text"])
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

    def keyed() -> bool:  # asked only for typed text: did a person's write terminal send its keys (ADR-680)?
        manager = sessions.existing(context)  # without one this process runs no pane
        return manager is not None and attach.keyed(manager.tmux, session_id, WALL())

    accepted, speaker = registry.decide(session_id, prompt, answer_by=answer_by(args), delivering=writing, keyed=keyed)
    return {"accepted": accepted, "speaker": speaker}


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
    delivery.manager(context).agent_starting(session_id)


def startup(context: ControlContext) -> None:
    for session in context.state.sessions():
        if session.state == "agent_starting":
            delivery.manager(context).agent_starting(session.id)


STARTUP = startup
SESSION_EVENTS = {"agent_starting": agent_starting}
