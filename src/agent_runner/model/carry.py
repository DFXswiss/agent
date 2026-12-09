"""The model of a continued conversation (ADR-081 section 4 point 10; 05-runner.md section 10.1).

Claude Code keeps the model a conversation last ran when it continues that conversation - `--resume` on the session's
own VM, or a transcript restored from a context checkpoint (`contexts.restore`) - without `--model` and without model
environment: the model lives in the transcript itself (the model of its last assistant record; a synthetic error
record does not change it), not in the session's home; a `--model` given once becomes the transcript's model
(observed with the pinned Claude Code 2.1.330 against a stub that records the requested model). The subscription and
the API key take the catalog default `null` (Claude Code's own default, no `--model`). So a session that ran on the
platform model and is continued on a subscription or an API key went on requesting the platform model, and the guest
gateway refused every request (`400 The model is not allowed for this session`; task #813 after
`session.model_switched` cause `released`).

`fit(env, desired, choice, request)` runs on the guest request of every start and resume after its amenders, so it
sees whether the request continues a conversation (`resume_claude_session_id`, or `restore` of the restore amender).
When it does and the choice names no model (`choice.model_id` None), it names one explicitly when the conversation's
model is known, because without `--model` the conversation would go on with its transcript's model whatever the
runner records:

- the model the conversation last ran is not allowed for the chosen access kind (**carried**): the owner's or the
  task's `model_id_pref` when the kind allows it (the selection takes it already; kept here so the rule reads in one
  place); else the model the session ran on that access kind before its model pause, when known and allowed
  (`runner.model_pause` `from_access`/`from_model` of the session, else of the session it continues, `resume_from`);
  else the kind's default model;
- it is allowed and the session's model preference changed since its last resolution by this daemon (`before`: a
  cleared task model, a changed personal default; ADR-641 section 3) (**default**): the kind's default model, so the
  change reaches the conversation;
- it is allowed and nothing changed: a restored transcript's model needs no `--model` (the conversation runs on it);
  the model the runner named at the session's last start or resume is named again (**kept**) - also before the
  conversation ran a turn on it (a wake for a terminal, an idle suspend, a resume that failed after its create), when
  the transcript still names the model before;
- it is not known (`null`): `null` again (no `--model`, as before), unless the session was ever paused for model quota
  (`model.pauses.ever`) and nothing was restored (**paused**): such a conversation may have run another family while
  the runner recorded `null` - every session a resume of the former rule left on a refused model - and gets the kind's
  default model. Such a session that still runs its agent (`stuck`) is suspended by `prompts.deliver` at once when idle
  or before a prompt, so this resume comes with its next prompt.

The model the conversation last ran is the restored transcript's (`note`, set by the restore amender from
`archive.Context.last_model`) when the request restores one, else the session's recorded `runner.session.model_id`
(the model the runner gave it at its last start or resume). The kind's default model is the first model the catalog
allows for it: the catalog lists the model Claude Code takes by default first (05 section 10.5, checked by a test), so
the session runs on what a new conversation of that kind would run on. The chosen model goes into the request
(`model.model_id`, which the guest passes as `--model`), is logged (`model_named ... reason=`) and returned, so the
caller records it (`records.update(model_id=...)`) and the hub no longer shows the platform model next to a
subscription access.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from agent_runner.model import access, pauses
from agent_runner.model.selection import Choice
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired

ATTRIBUTE = "model_carry"
PAUSE_SQL = "SELECT from_access, from_model FROM runner.model_pause WHERE session_id = %s"


@dataclass
class Notes:
    """Per daemon: the model of the transcript the restore amender put into a session's request (`note`), and the
    sessions whose model preference changed since their last resolution (`before`); both are taken by `fit`."""

    restored: dict[str, str | None] = field(default_factory=dict)
    changed: set[str] = field(default_factory=set)


def notes(context: Any) -> Notes:
    """The notes of the daemon; without a daemon context (no restore, no resolution to compare) a fresh, empty set."""
    if context is None:
        return Notes()
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Notes):
        return found
    created = Notes()
    setattr(context, ATTRIBUTE, created)
    return created


def note(context: Any, session_id: str, model: str | None) -> None:
    """The model of the transcript the restore amender put into the session's request (taken by `fit`)."""
    notes(context).restored[session_id] = model


def taken(context: Any, session_id: str) -> tuple[bool, str | None, bool]:
    """`(noted, model, changed)` of the session: whether the restore amender noted a transcript and its model (both
    removed), and whether `before` found its model preference changed (kept until `done`)."""
    found = notes(context)
    return session_id in found.restored, found.restored.pop(session_id, None), session_id in found.changed


def before(env: Any, desired: Desired) -> None:
    """Called by the start and the resume before the access is resolved again: note when the session's model
    preference differs from the one its last resolution by this daemon was made with (`access.Provisions.models`);
    unknown after a restart of the daemon, which then keeps the model as `prompts.deliver` does (ADR-641 section 3).
    The note stays until the model of a start or resume is recorded (`done`): the resolution overwrites the preference
    it compares with at once, so an attempt that fails after it and is tried again still knows of the change."""
    prior = None if env.context is None else access.provisions(env.context).models.get(desired.session_id)
    if prior is not None and prior != (desired.model_id_pref, desired.model_required):
        notes(env.context).changed.add(desired.session_id)


def done(env: Any, session_id: str) -> None:
    """The model of the session's start or resume is recorded: a changed preference reached it (`before`)."""
    notes(env.context).changed.discard(session_id)


STUCK = "named-model"
"""The `prompts.deliver` switch target of a session `stuck` names (its resume names the model, `fit`)."""
PAUSED_SQL = "SELECT session_id::text FROM runner.model_pause"


async def paused_sessions(conn: Any) -> set[str]:
    """The sessions ever paused for model quota (`model.pauses.ever` of all of them at once)."""
    return {row[0] for row in await (await conn.execute(PAUSED_SQL)).fetchall()}


def stuck(catalog: Any, session: Any, paused: bool) -> bool:
    """A running main session the former rule may have left on a refused model: no model recorded on a kind whose
    catalog allows models, and ever paused for model quota (`paused`) - its conversation may still run the platform
    model. `prompts.deliver` suspends it like a session whose task's model changed, so its resume names the kind's
    default model (`fit`, reason `paused`) and records it; then it is no longer stuck."""
    allowed = catalog.policy(session.model_access or "").allowed
    return paused and session.depth == 0 and session.model_id is None and bool(allowed)


def continues(request: dict[str, Any]) -> bool:
    """The guest request continues a conversation: `--resume` on the own VM or a restored transcript."""
    return request.get("resume_claude_session_id") is not None or request.get("restore") is not None


def _kind(label: str | None) -> str | None:
    """The access kind of a pause's `from_access` label (the operator's pool runs as `subscription`)."""
    return "subscription" if label == access.OPERATOR else label


async def _paused(conn: Any, session_id: str | None, kind: str, allowed: tuple[str, ...]) -> str | None:
    if session_id is None:
        return None
    row = await (await conn.execute(PAUSE_SQL, (session_id,))).fetchone()
    if row is None:
        return None
    from_access, from_model = row
    return from_model if _kind(from_access) == kind and from_model in allowed else None


def choose(allowed: tuple[str, ...], preferred: str | None, paused: str | None) -> str | None:
    """The carried model (module docstring); None when the kind allows no model at all."""
    if preferred is not None and preferred in allowed:
        return preferred
    if paused is not None:
        return paused
    return allowed[0] if allowed else None


async def _named(
    conn: Any, desired: Desired, kind: str, ran: str | None, allowed: tuple[str, ...], *, restored: bool, changed: bool
) -> tuple[str | None, str]:
    """`(model, reason)` of the module docstring; model None: no `--model`."""
    if ran is None:
        paused = not restored and bool(allowed) and await pauses.ever(conn, desired.session_id)
        return (allowed[0], "paused") if paused else (None, "unknown")
    if ran not in allowed:
        before_pause = await _paused(conn, desired.session_id, kind, allowed)
        if before_pause is None:
            before_pause = await _paused(conn, desired.resume_from, kind, allowed)
        return choose(allowed, desired.model_id_pref, before_pause), "carried"
    if changed:
        return allowed[0], "default"
    # the restored transcript runs an allowed model without `--model`; one the runner named may not be in it yet
    return (None, "allowed") if restored else (ran, "kept")


async def fit(env: Any, desired: Desired, choice: Choice, request: dict[str, Any]) -> Choice:
    """The choice with an explicit model when the request continues a conversation whose model is known (module
    docstring); the request's `model.model_id` follows it."""
    noted, transcript, changed = taken(env.context, desired.session_id)
    if choice.model_id is not None or not continues(request):
        return choice
    allowed = env.catalog.policy(choice.access).allowed
    async with env.transaction() as conn:
        if noted:
            ran = transcript
        else:
            session = await records.get(conn, desired.session_id)
            ran = None if session is None else session.model_id
        model, reason = await _named(conn, desired, choice.access, ran, allowed, restored=noted, changed=changed)
    if model is None:
        return choice
    env.line(
        f"model_named session_id={desired.session_id} access={choice.access} from={ran} to={model} reason={reason}"
    )
    request["model"] = {**request["model"], "model_id": model}
    return replace(choice, model_id=model)
