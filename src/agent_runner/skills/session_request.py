"""Request amender of the skills area (`sessions.extensions`, ADR-433 sections 4 and 5, rule E-68): every session of an
organization with a skill source starts with the organization's skills, pinned to one commit.

`amend` runs for every start - a main session, a subagent, a session started again or moved - and, being `on_resume`,
also for a session resumed on its own VM, so no start ever goes without the set:

1. the source of the session's workgroup (`skills.settings.load`: the workgroup's override, else the organization's
   source). None counts as "no admin named a source" (the platform has no default; nothing is added and nothing
   recorded) only once no `settings.skills` of the organization is left for this daemon (`_caught_up`: the inbox's
   `drained`, else a probe of the hub for such an event after the device's cursor, `Inbox.pending`, and one pull,
   bounded by `CATCH_UP_S`) - a device newly assigned, or one whose org scopes migration `0076_skill_settings`
   replays, may not have the setting yet, so such a start fails `settings_unreadable`; other kinds the org scope holds
   back never stop a start;
2. the guest must take `harness.skills` (its golden has the change `SKILLS_GUEST`, `guest_features.current_guest`), else
   `guest_outdated` - an older guest would start the session without the skills;
3. the set (`skills.fetch.load`: pinned with the task owner's own GitHub connection, read, validated, kept per commit);
   a guest without the change `READ_GUEST` pastes every `SKILL.md` into the harness and refuses a set over its own
   bounds, so such a set is `guest_outdated` for it as well (`manifest.fits_pasting_guest`);
4. `harness.skills` of the request: the guest installs the set root-owned; the session has the names and descriptions in
   its harness and reads the rest with `read_skill`.

Every start records its outcome twice, in one transaction: a sealed `session.status` event `{state: "skills", outcome,
origin, repo, ref, manifest, sha, skills, error}` (the task's readers see source and commit in the chat; a setting
that cannot be read names no source, so `repo`, `ref` and `manifest` are null with `settings_unreadable`), and the
outbox audit row `session.skills` with metadata only (outcome, origin, SHA, the setting's event ID, the number of
skills, the error), from which the hub notifies the organization's admins of a failure. A failure then fails the
start with `skills_unavailable` (`StartFailed`): a session never starts silently without the skills, and an older
kept set is never used instead of the pinned commit.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, NoReturn

from agent_runner.contexts.env import audit_body
from agent_runner.sessions.events import session_event
from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.start import StartFailed
from agent_runner.skills import fetch, manifest, settings
from agent_runner.skills.settings import Setting, Unreadable
from agent_runner.subagents.guest_features import Change, current_guest

SKILLS_GUEST = Change("ADR-433-skills")
"""The guest change that takes `harness.skills` (ADR-433 section 4; a gate names its change, ADR-491)."""
READ_GUEST = Change("ADR-433-on-demand")
"""The guest change that keeps the skills out of the harness and answers `read_skill` (ADR-433 section 4)."""
ACTION = "session.skills"
REASON = "skills_unavailable"
SETTING_KINDS = ("settings.skills",)
CATCH_UP_S = 20.0
"""How long a start waits for the check of `_caught_up` (its probes and at most one pull of the inbox)."""


async def _caught_up(context: Any, org_id: str) -> bool:
    """No `settings.skills` of the organization is left for this daemon: it pulled the org scope to the end, or the hub
    holds no such event after the device's cursor - once more after one pull if it does. Other kinds the scope holds
    back (an event waiting for its key, a failing consumer) never count: an organization without a source starts."""
    from agent_runner.inbox.pull import inbox_for  # noqa: PLC0415 - the inbox discovers the areas' consumers

    inbox = inbox_for(context)
    if inbox is None:
        return False

    async def check() -> bool:
        if org_id in inbox.drained or not await inbox.pending(org_id, SETTING_KINDS):
            return True
        await inbox.pull_all()
        return org_id in inbox.drained or not await inbox.pending(org_id, SETTING_KINDS)

    with contextlib.suppress(Exception):  # a hub that does not answer leaves the setting unknown
        return await asyncio.wait_for(check(), CATCH_UP_S)
    return False


def _env(context: Any) -> Any:
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points

    service = service_for(context)
    if service is None:
        raise StartFailed(REASON)
    return service.env


async def _record(
    env: Any,
    session: LocalSession,
    found: Setting | Unreadable,
    *,
    sha: str | None,
    names: list[str],
    error: str | None,
) -> None:
    outcome = "failed" if error is not None else "loaded"
    # an unreadable setting names no source: the status says so with null fields, so the chat shows every start
    source: dict[str, str | None] = {"repo": None, "ref": None, "manifest": None}
    if isinstance(found, Setting):
        source = {**found.source.body()}
    detail = {
        "outcome": outcome,
        "origin": found.origin,
        "sha": sha,
        "setting": found.setting,
        "skills": len(names),
        "error": error,
    }
    audit = audit_body(
        action=ACTION,
        result="ok" if error is None else "failed",
        task_id=session.task_id,
        session_id=session.id,
        detail=detail,
    )
    status: dict[str, object] = {"state": "skills", "outcome": outcome, "origin": found.origin, **source}
    status |= {"sha": sha, "skills": names, "error": error}
    async with env.transaction() as conn:
        await session_event(conn, env.outbox, session, kind="session.status", body=status, ts=env.at())
        await env.outbox.enqueue(conn, "audit", audit)
    env.line(f"skills {outcome} session_id={session.id} origin={found.origin} sha={sha} error={error}")


async def _failed(
    env: Any, session: LocalSession, found: Setting | Unreadable, error: str, sha: str | None
) -> NoReturn:
    await _record(env, session, found, sha=sha, names=[], error=error)
    raise StartFailed(REASON)


async def _load(env: Any, session: LocalSession) -> Setting | Unreadable | None:
    async with env.read_transaction() as conn:
        return await settings.load(conn, env.storage_key, session.org_id, session.wg_id)


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    env = _env(context)
    found = await _load(env, session)
    if found is None:
        if not await _caught_up(context, session.org_id):
            # the setting may not have come yet: never "no source" before the org scope was pulled to the end
            await _failed(env, session, Unreadable("org", None), "settings_unreadable", None)
        found = await _load(env, session)  # what the pull brought
        if found is None:
            return
    if isinstance(found, Unreadable):
        await _failed(env, session, found, "settings_unreadable", None)
    if not await current_guest(context.pool, session.vm_id, SKILLS_GUEST):
        await _failed(env, session, found, "guest_outdated", None)
    try:
        skill_set = await fetch.load(
            context, str(session.owner_id), found.source, scope=(session.org_id, session.wg_id), note=env.line
        )
    except fetch.Failed as failure:
        await _failed(env, session, found, failure.code, failure.sha)
    if not manifest.fits_pasting_guest(skill_set) and not await current_guest(
        context.pool, session.vm_id, READ_GUEST
    ):
        await _failed(env, session, found, "guest_outdated", skill_set.sha)
    request["harness"]["skills"] = skill_set.body()
    await _record(env, session, found, sha=skill_set.sha, names=skill_set.names, error=None)


AMENDERS = [RequestAmender("skills.org", amend, on_resume=True)]
