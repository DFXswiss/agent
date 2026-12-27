"""The texts of the notes about a pull request for `pull.note_list` (ADR-2925, 03-api.md section 9).

The hub answers the clear facts of the notes (`agent_hub.records.notes`), the text of each stays sealed in the
`operation.params` event of the `pull.note` that wrote it, in the author's workgroup with the note's ID as `ref`. This
device fetches that one event (`GET /v1/device/pull?cursor=<workgroup>:0&kinds=operation.params&ref=<note>&limit=1`, a
key probe at the hub), verifies it like a pulled one (`refetch.verified`: scope, header, log, the author's right) and
opens it with the workgroup key.

`texts(context, wg_id, org_id, notes, task_id)`: every note of the hub's answer with its `text`. A session reads its own
workgroup only, so a note of another workgroup keeps its clear facts and has `text` null, and its event is not fetched.
The same holds for a note of another task when `task_id` names the session's task: its rights profile reads only its own
task (`profiles.check.reach`). A note whose event does not verify, does not open or names another operation has `text`
null as well. A hub that cannot be reached, or answers out of contract, refuses the read `unavailable`: a missing text
never stands for a failed request.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_runner.inbox.pull import TARGET, parse_page
from agent_runner.orgs.book import book_for
from agent_runner.queries import common, projection, refetch
from agent_runner.queries.device_api import HUB_INVALID, HUB_UNAVAILABLE
from agent_runner.reconcile.wire import ResponseInvalid
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

KIND = "operation.params"
WRITE = "pull.note"


def text_of(body: Mapping[str, Any] | None, note_id: str) -> str | None:
    """The text of the opened params event of the note; None for a body that is not the `pull.note` of that ID."""
    if body is None or body.get("operation_id") != note_id or body.get("type") != WRITE:
        return None
    params = body.get("params")
    text = params.get("text") if isinstance(params, Mapping) else None
    return text if isinstance(text, str) else None


async def _event(context: Any, wg_id: str, org_id: str, note: Mapping[str, Any]) -> projection.Stored | None:
    """The verified params event of the note, None when the hub has none that verifies."""
    sync = runtime(context)
    if sync is None:
        raise HUB_UNAVAILABLE
    note_id = str(note["id"])
    try:
        answer = await sync.client.request("GET", f"{TARGET}?cursor={wg_id}:0&kinds={KIND}&ref={note_id}&limit=1")
        items, _more = parse_page(answer)
    except (HubRefusal, HubTransportError, ResponseInvalid) as failed:
        context.log.write(f"runner.queries note_failed note={note_id} error={type(failed).__name__}\n")
        context.log.flush()
        raise (HUB_INVALID if isinstance(failed, ResponseInvalid) else HUB_UNAVAILABLE) from None
    book = book_for(context)
    for item in items:
        found = refetch.verified(book, item, org_id=org_id, scope_id=wg_id, task_id=str(note["task_id"]), kinds=(KIND,))
        if found is not None and found.ref == note_id:
            return found
    return None


async def texts(
    context: Any, *, wg_id: str, org_id: str, notes: Sequence[Mapping[str, Any]], task_id: str | None = None
) -> list[dict[str, Any]]:
    """The notes in the hub's order, each with its `text`; with `task_id` only those of that task (module docstring)."""
    events = [
        await _event(context, wg_id, org_id, note)
        if note["wg_id"] == wg_id and task_id in (None, note["task_id"])
        else None
        for note in notes
    ]
    found: list[dict[str, Any]] = []
    async with common.store(context) as (conn, key):
        for note, event in zip(notes, events, strict=True):
            body = None if event is None else await projection.open_body(conn, key, event)
            found.append({**note, "text": text_of(body, str(note["id"]))})
    return found
