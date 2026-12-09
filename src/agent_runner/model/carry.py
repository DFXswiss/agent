"""The model of a continued conversation (ADR-081 section 4 point 10; 05-runner.md section 10.1).

Claude Code keeps the model a conversation last ran when it continues that conversation - `--resume` on the session's
own VM, or a transcript restored from a context checkpoint (`contexts.restore`) - without `--model` and without model
environment: the model lives in the transcript itself (the model of its last assistant record; a synthetic error
record does not change it), not in the session's home (observed with the pinned Claude Code 2.1.330 against a stub
that records the requested model). The subscription and the API key take the catalog default `null` (Claude Code's
own default, no `--model`). So a session that ran on the platform model and is continued on a subscription or an API
key went on requesting the platform model, and the guest gateway refused every request (`400 The model is not allowed
for this session`; task #813 after `session.model_switched` cause `released`).

`fit(env, desired, choice, request)` runs on the guest request of every start and resume after its amenders, so it
sees whether the request continues a conversation (`resume_claude_session_id`, or `restore` of the restore amender).
When it does, the choice names no model (`choice.model_id` None) and the model the conversation last ran is not
allowed for the chosen access kind, the session gets an explicit model the kind allows:

1. the owner's or the task's `model_id_pref` when the kind allows it (the selection takes it already; kept here so
   the rule reads in one place);
2. else the model the session ran on that access kind before its model pause, when known and allowed
   (`runner.model_pause` `from_access`/`from_model` of the session, else of the session it continues, `resume_from`);
3. else the first model the catalog allows for the kind (the catalog lists the model Claude Code takes by default
   first, so the session runs on what a new conversation of that kind would run on; 05 section 10.5).

The model the conversation last ran is the restored transcript's (`note`, set by the restore amender from
`archive.Context.last_model`) when the request restores one, else the session's recorded `runner.session.model_id`
(the model the runner gave it at its last start or resume; `null` for Claude Code's default). A
conversation that never ran a model outside the access keeps `None`: no `--model`, as before. The chosen model goes
into the request (`model.model_id`, which the guest passes as `--model`) and is returned, so the caller records it
(`records.update(model_id=...)`) and the hub no longer shows the platform model next to a subscription access. Once a
conversation ran on the explicit model, its transcript carries that model, so the next resume needs no `--model`
again.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from agent_runner.model.access import OPERATOR
from agent_runner.model.selection import Choice
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired

ATTRIBUTE = "model_carry"
PAUSE_SQL = "SELECT from_access, from_model FROM runner.model_pause WHERE session_id = %s"


def _notes(context: Any) -> dict[str, str | None]:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, dict):
        return found
    created: dict[str, str | None] = {}
    setattr(context, ATTRIBUTE, created)
    return created


def note(context: Any, session_id: str, model: str | None) -> None:
    """The model of the transcript the restore amender put into the session's request (taken by `fit`)."""
    if context is not None:
        _notes(context)[session_id] = model


def taken(context: Any, session_id: str) -> tuple[bool, str | None]:
    """`(noted, model)`: whether the restore amender noted a transcript for the session, and its model (removed)."""
    notes = {} if context is None else _notes(context)
    return session_id in notes, notes.pop(session_id, None)


def continues(request: dict[str, Any]) -> bool:
    """The guest request continues a conversation: `--resume` on the own VM or a restored transcript."""
    return request.get("resume_claude_session_id") is not None or request.get("restore") is not None


def _kind(label: str | None) -> str | None:
    """The access kind of a pause's `from_access` label (the operator's pool runs as `subscription`)."""
    return "subscription" if label == OPERATOR else label


async def _ran(conn: Any, desired: Desired, restored: tuple[bool, str | None]) -> str | None:
    """The model the continued conversation last ran (module docstring)."""
    noted, model = restored
    if noted:
        return model
    session = await records.get(conn, desired.session_id)
    return None if session is None else session.model_id


async def _paused(conn: Any, session_id: str | None, kind: str, allowed: tuple[str, ...]) -> str | None:
    if session_id is None:
        return None
    row = await (await conn.execute(PAUSE_SQL, (session_id,))).fetchone()
    if row is None:
        return None
    from_access, from_model = row
    return from_model if _kind(from_access) == kind and from_model in allowed else None


def choose(allowed: tuple[str, ...], preferred: str | None, paused: str | None) -> str | None:
    """Steps 1-3 of the module docstring; None when the kind allows no model at all."""
    if preferred is not None and preferred in allowed:
        return preferred
    if paused is not None:
        return paused
    return allowed[0] if allowed else None


async def fit(env: Any, desired: Desired, choice: Choice, request: dict[str, Any]) -> Choice:
    """The choice with an explicit model when the request continues a conversation whose model the access does not
    allow (module docstring); the request's `model.model_id` follows it."""
    restored = taken(env.context, desired.session_id)
    if choice.model_id is not None or not continues(request):
        return choice
    allowed = env.catalog.policy(choice.access).allowed
    async with env.transaction() as conn:
        ran = await _ran(conn, desired, restored)
        if ran is None or ran in allowed:
            return choice
        paused = await _paused(conn, desired.session_id, choice.access, allowed)
        if paused is None:
            paused = await _paused(conn, desired.resume_from, choice.access, allowed)
    model = choose(allowed, desired.model_id_pref, paused)
    if model is None:
        return choice
    env.line(f"model_carried session_id={desired.session_id} access={choice.access} from={ran} to={model}")
    request["model"] = {**request["model"], "model_id": model}
    return replace(choice, model_id=model)
