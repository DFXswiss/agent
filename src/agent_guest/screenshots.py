"""The files the screenshot tools wrote into a session's workspace (ADR-072 addendum 2026-12-12: the hub stores no
pictures).

``browser_screenshot`` and ``workvm_browse`` are forwarded to the runner (``mcp_tools._forward``, pending kind
``workvm``); the runner writes the picture into the workspace, at the path the agent chose or at its default, and
answers with that path (``file.path`` of the browser answer, ``screenshot`` of ``workvm_browse``). The control process
stores every answer (``state.Pending.answer``) and records the path of such an answer for the session here, so a
context checkpoint can leave the file out wherever it lies: the export order's ``exclude.screenshot_tools`` names the
tools whose files stay out (``contexts.exclude_of``). The guest only records what an answer says was written; which
tools count is the hub's rule.

The record is ``guest_meta`` key ``screenshots:<session>`` (no new table, like ``draft_pr:<task>``): the sorted list of
``[tool, path]``, sealed with the session's journal key like a pending answer (``journalseal``, purpose ``PURPOSE``),
removed by the session's purge (``sessions.SessionManager.purge``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from agent_guest import journalseal

META_PREFIX = "screenshots:"
PURPOSE = "screenshots"
"""The purpose (associated data) of the sealed record."""
PATHS: Mapping[str, Callable[[Mapping[str, Any]], object]] = {
    "browser_screenshot": lambda result: (result.get("file") or {}).get("path"),
    "workvm_browse": lambda result: result.get("screenshot"),
}
"""Where the answer of each tool that writes a picture names the written file."""


def key(session_id: str) -> str:
    return META_PREFIX + session_id


def written(tool: object, answer: Mapping[str, Any]) -> str | None:
    """The workspace path a successful answer of ``tool`` says it wrote, None for any other answer."""
    find = PATHS.get(tool) if isinstance(tool, str) else None
    result = answer.get("result")
    if find is None or answer.get("status") != "ok" or not isinstance(result, dict):
        return None
    path = find(result)
    return path if isinstance(path, str) and path else None


class Unreadable(Exception):
    """The session's record exists but does not open (its folder is locked, or the record was changed): the files it
    names are unknown, so no export may go out as if there were none."""


def _load(db: sqlite3.Connection, sealer: journalseal.Sealer | None, session_id: str) -> set[tuple[str, str]] | None:
    """The recorded pairs; an empty set without a record, None for a record that does not open."""
    row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (key(session_id),)).fetchone()
    if row is None:
        return set()
    text = row[0] if sealer is None else sealer.opened(session_id, PURPOSE, row[0])
    if text is None:
        return None
    return {(str(tool), str(path)) for tool, path in json.loads(text)}


def recorded(db: sqlite3.Connection, sealer: journalseal.Sealer | None, session_id: str) -> set[tuple[str, str]]:
    """The ``(tool, path)`` pairs recorded for the session; ``Unreadable`` for a record that does not open (the
    export that needs it fails ``unavailable`` rather than send the files it names)."""
    pairs = _load(db, sealer, session_id)
    if pairs is None:
        raise Unreadable(session_id)
    return pairs


def record(db: sqlite3.Connection, sealer: journalseal.Sealer | None, session_id: str, tool: str, path: str) -> None:
    """Add ``(tool, path)`` to the session's record (in the caller's transaction, after the answer was written sealed:
    a locked folder refused that already). A record that does not open is never overwritten: it would lose the files it
    names, and the next export fails instead (``recorded``)."""
    found = _load(db, sealer, session_id)
    if found is None:
        return
    pairs = found | {(tool, path)}
    text = json.dumps(sorted([list(pair) for pair in pairs]), separators=(",", ":"))
    value = text if sealer is None else sealer.column(session_id, PURPOSE, text)
    db.execute(
        "INSERT INTO guest_meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key(session_id), value),
    )


def forget(db: sqlite3.Connection, session_id: str) -> None:
    """Remove the session's record (its purge)."""
    db.execute("DELETE FROM guest_meta WHERE key = ?", (key(session_id),))
