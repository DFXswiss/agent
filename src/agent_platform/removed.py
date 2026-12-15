"""The placeholders of removed events in `task show` and `task follow` (owner decision of 2026-12-15, ADR-111 addendum
2026-12-15 on event contents; agent-parity.md, action `task-removed-events`).

The hub's cleanup class `event-contents-2026-12` removed stored tool, operation result, run and file events of before
2026-12-14 above 8192 sealed bytes and keeps for each its place, kind, time and session (`GET
/v1/scopes/{scope}/removed-events?task=`, 03-api.md section 4.4) - no content, no signature. The web shows each as
„Eintrag entfernt (Aufräumen 2026-12)“ / "Entry removed (cleanup 2026-12)" where the event stood; the tool prints the
same as an item of the command's `events`, in the order of the scope's seqs:

    {"seq": 954, "kind": "event.removed", "ts": "...", "task": "...", "session": "...", "removed_kind": "workvm.run",
     "reason": "cleanup-2026-12", "line": "Entry removed (cleanup 2026-12)"}

`placeholders` reads the pages newest first along `next_before` (at most `PAGE` each, the hub's largest page), like the
web, but only the seqs a command shows: above `above` and below `below`, each seq once. A hub without the route (`404
not_found`, a hub from before the cleanup) has none; an answer of another form is `hub_refused` `response_invalid`, a
refusal of the hub fails the command, and a hub that names no `next_before` below the last one ends the read.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.hub import segment

KIND = "event.removed"
"""The `kind` of a placeholder item (the web's `REMOVED_KIND`)."""
LINE = "Entry removed (cleanup 2026-12)"
"""The web's English text of a placeholder (`task.chat.removed`)."""
PAGE = 1000
"""Placeholders of one answer at most (the hub's `REMOVED_MAX`)."""
_ITEM_KEYS = ("scope_seq", "kind", "ts", "session", "reason")


def _page(account: Account, wg: str, task: str, before: int | None) -> tuple[list[dict[str, Any]], int | None] | None:
    """One page of the task's placeholders below `before` and the hub's `next_before`; None from a hub without the
    route."""
    query: dict[str, Any] = {"task": task, "limit": PAGE}
    if before is not None:
        query["before"] = before
    try:
        answer = account.call("GET", f"/v1/scopes/{segment(wg)}/removed-events?{urlencode(query)}")
    except PlatformError as error:
        if error.code == "hub_refused" and error.fields.get("hub_error") == "not_found":
            return None
        raise
    found = answer.get("removed")
    after = answer.get("next_before")
    if not isinstance(found, list) or not (after is None or isinstance(after, int)):
        raise PlatformError("hub_refused", reason="response_invalid")
    items = [item for item in found if isinstance(item, dict) and all(key in item for key in _ITEM_KEYS)]
    if len(items) != len(found) or not all(isinstance(item["scope_seq"], int) for item in items):
        raise PlatformError("hub_refused", reason="response_invalid")
    return items, after


def placeholders(
    account: Account, wg: str, task: str, above: int = 0, below: int | None = None
) -> list[dict[str, Any]]:
    """The task's placeholders with a seq above `above` and below `below` (all when None), oldest first, as items of
    `events` (module docstring)."""
    found: dict[int, dict[str, Any]] = {}
    before = below
    while True:
        page = _page(account, wg, task, before)
        if page is None:
            return []
        items, after = page
        # each seq once, only within the seqs the command shows, whatever the hub answered
        found.update(
            {
                item["scope_seq"]: item
                for item in items
                if above < item["scope_seq"] and (below is None or item["scope_seq"] < below)
            }
        )
        # the read ends at the oldest seq the command shows, and at a hub that does not page back
        if after is None or after <= above or (before is not None and after >= before):
            break
        before = after
    return [
        {
            "seq": seq,
            "kind": KIND,
            "ts": item["ts"],
            "task": task,
            "session": item["session"],
            "removed_kind": item["kind"],
            "reason": item["reason"],
            "line": LINE,
        }
        for seq, item in sorted(found.items())
    ]


def merged(events: list[dict[str, Any]], found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`events` with the placeholders `found` where their events stood: by seq, both lists ordered by seq; an event
    without a seq keeps its place."""
    if not found:
        return events
    out: list[dict[str, Any]] = []
    rest = list(found)
    for event in events:
        seq = event.get("seq")
        while rest and isinstance(seq, int) and rest[0]["seq"] < seq:
            out.append(rest.pop(0))
        out.append(event)
    return out + rest
