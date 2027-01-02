"""The final archive of a subagent (ADR-5806 step 4, KONZEPT E-109; ADR-072 addendum "the final archive of a
subagent").

An agent ends with its job, and its conversation is archived at the hub. For a main session that is its checkpoint.
A subagent had none before this step. Now its end makes one export due (`session_state.observe`: the guest's `stopped`
or `failed`, whoever ordered the end - its parent, the hub for a finished job, the end of its parent, or a failure; an
end no guest reported is found by `store.mark_ended`), which `Checkpointer` takes, seals and sends like a checkpoint:
the same export order, the same exclusions (no workspace, no file history, no pictures), the same pieces, the same key
of the task's workgroup, the same upload from this device, which is the device the subagent ran on. Nothing here reads
the subagent's rights profile, its agent program or its kind of subscription. The device decides nothing: the export
follows the end that was ordered, and what the hub takes is the hub's rule (`contexts.api`, the limits of one
archive).

What differs from a checkpoint:

- It is taken once, at the end. A subagent gets no periodic checkpoint, none at the end of a turn and none before its
  VM goes (`store.mark_periodic`, `store.mark_vm_due`, `store.mark_unanswered`, `rest` stay with main sessions); a
  request that is due when the VM goes is still taken first (`Checkpointer.flush_vm` lists every due request).
- It is kept per conversation, not per task (`runner.context_object.child`): it is no candidate for the restore of the
  task's main session (`store.objects_of_task`), the cache keeps the newest one of each subagent while the hub does
  not hold it and lets it go once the hub does (`Checkpointer.evict`), and a main session's checkpoints are sent
  before it (`store.uploads`).
- Each request that ends tells the hub what became of it with one outbox item, the audit `session.archive`
  (`report`): `taken` (sealed here, with the number of files git does not hold, `unsaved`, when it was counted),
  `none` (no archive, with the reason) or `refused` (the hub refused the sealed archive for good, with its code; the
  sealed copy stays in the cache). The hub marks it `complete` itself when it commits the upload.
- The guest keeps the subagent's directories until the runner says it may let them go (`release`); an export it handed
  out is not enough, since a device that stops before it sealed that export has no copy. The runner says so
  after the archive is sealed in the cache, after an unchanged export whose sealed copy the hub holds or the cache
  still holds whole (`Checkpointer._held`; else it is sealed again), when the guest has no conversation to export
  (`nothing`), and when the hub names an API before `ARCHIVE_API` (`HUB_WITHOUT`). While the hub's answer is not
  known - before the first reconcile of a started runner - the request waits (`decision_missing`), uses up no attempt
  and releases nothing. For every other end of a request - the attempts ran
  out, the transcript is above the export limit, the key of the workgroup is missing - the runner does not release:
  the guest's copy is the only one, and the guest keeps it for its retention (7 days after the end).

Old and new side by side: a hub before `ARCHIVE_API` refuses the chunks of a subagent's session and knows no
`session.archive`, so nothing is exported for it and the subagent is released as before this step; a guest without
`SUBAGENT-FINAL-ARCHIVE` (`guest_features.FINAL_ARCHIVE`) gets neither the start field nor the release and removes an
ended subagent one hour after its end, which still lets the export be taken in time.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.contexts.env import ContextEnv, audit_body
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features

ARCHIVE_API = 5
"""The `contexts.api` from which a hub takes the archive of a subagent's session and the audit `session.archive`."""
ACTION = "session.archive"
FIELD = "final_archive"
"""The field of a subagent's start that orders the guest to keep it until its final export
(`contracts/guest/sessions-create.request.json`)."""
RELEASE = "release"
"""The guest's control action that lets an ended subagent go at once (`agent_guest.control_routes.release`)."""
TAKEN, NONE, REFUSED = "taken", "none", "refused"
ENDS = frozenset({"stopped", "failed"})
"""The guest's states that end a subagent: each makes its final archive due."""
HUB_WITHOUT = "hub_without_archive"
"""Why no export is taken for a hub before `ARCHIVE_API`."""
REASON_MAX = 200
_TOKEN = re.compile(r"[A-Za-z0-9_.:=-]+")
_PATH = re.compile(r"[/\\~]")
"""A word with one of these is or holds a path."""
PATH_WORD = "path"
"""What stands in a reason for a word that holds a path."""


def takes(desired: Mapping[str, Any] | None) -> bool | None:
    """Whether the hub takes the archive of a subagent: its desired state names `contexts.api` of at least
    `ARCHIVE_API`. None while it is not known: no desired state since the runner started, or one without the value
    (`decision_missing`, KONZEPT E-76) - never taken for a hub that takes none, since that answer lets the guest delete
    the only copy."""
    found = None if desired is None else desired.get("contexts")
    api = found.get("api") if isinstance(found, Mapping) else None
    if not isinstance(api, int) or isinstance(api, bool):
        return None
    return api >= ARCHIVE_API


def reason_of(why: str) -> str:
    """The reason of a report: the words of the runner's log line for it (codes and `key=value`) joined by colons into
    one token, at most `REASON_MAX` characters. A word that holds a path is replaced whole by `PATH_WORD`, so no part
    of the path reaches the hub."""
    words = (PATH_WORD if _PATH.search(word) else word for word in why.split())
    return ":".join(token for word in words for token in _TOKEN.findall(word))[:REASON_MAX].rstrip(":") or "unknown"


async def report(
    env: ContextEnv,
    conn: AsyncConnection[Any],
    *,
    task_id: str,
    session_id: str,
    state: str,
    reason: str | None = None,
    unsaved: int | None = None,
    object_id: str | None = None,
) -> bool:
    """Enqueue the audit `session.archive` of a subagent's session in the caller's transaction, so it is written with
    the fact it names; False for a hub known to be before `ARCHIVE_API`, which refuses it. While the hub's answer is
    not known (`takes` None) the report is kept in the outbox like any other. `unsaved` None: the files were not
    counted."""
    if takes(env.sessions.desired) is False:
        return False
    detail: dict[str, object] = {"state": state}
    if reason is not None:
        detail["reason"] = reason_of(reason)
    if unsaved is not None:
        detail["unsaved"] = unsaved
    if object_id is not None:
        detail["object_id"] = object_id
    body = audit_body(action=ACTION, result="ok", task_id=task_id, session_id=session_id, detail=detail)
    await env.sessions.outbox.enqueue(conn, "audit", body)
    return True


async def release(env: ContextEnv, session: LocalSession, vm: Any) -> str:
    """Tell the guest that nothing of the ended subagent is needed there any more (module docstring): `released`,
    `unsupported` (a guest without the change: it removes the subagent by its own times), `refused` or `failed`. A
    release that did not arrive is not repeated: the guest then removes the subagent by its retention, or when the
    runner wipes its closed task."""
    async with env.sessions.transaction() as conn:
        if not await guest_features.current_guest(conn, vm.id, guest_features.FINAL_ARCHIVE):
            return "unsupported"
    try:
        async with await env.sessions.client(vm) as guest:
            await guest.control(session.id, RELEASE)
    except GuestRefused as refused:
        env.line(f"archive_release_refused session_id={session.id} error={refused.error}")
        return "refused"
    except (GuestError, RunnerError) as exc:
        env.line(f"archive_release_failed session_id={session.id} code={exc.code}")
        return "failed"
    env.line(f"archive_released session_id={session.id}")
    return "released"


async def order(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    """Request amender: the start of a subagent on a guest with the change names `final_archive`, so the guest keeps
    it after its end until the export (`agent_guest.sessions.archive_ordered`). Named for every subagent alike."""
    if session.depth == 0 or session.vm_id is None:
        return
    if await guest_features.current_guest(context.pool, session.vm_id, guest_features.FINAL_ARCHIVE):
        request[FIELD] = True
