"""Sealed guest journal records (ADR-776 section 4, `agent_guest.journalseal`).

A guest with `GUEST-FSCRYPT` stores the body of every record of a kind with content of a session with a folder key
sealed under the session's journal key (`journalseal.CLEAR_KINDS` stay in clear) and hands it out as
`{"sealed": text}`. The key is
`journalseal.journal_key(taskwipe.folders.session_key(task key, session))` - the folder key the runner sends with the
session's start and resume, so nothing new travels - and the task's key is destroyed by the wipe, after which no copy of
the record left in the VM disk's free space opens.

`opened(conn, record, session=None)` is the record with its body opened, before its handler sees it (the journal loop
`sessions.consume.VmJournal` and its priority lane `sessions.lookahead.Lookahead`). A record that is not sealed is
returned as it is. A sealed one of a session this runner does not hold, of a task without a key, or one that does not
open (changed, of another session or kind) is refused with `SealedRecordInvalid` - a `ValueError`, so the loop skips it
with its fact line `runner.journal record_skipped` and goes on.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from psycopg import AsyncConnection

from agent_guest import journalseal
from agent_runner.guestlink.client import JournalRecord
from agent_runner.operations.records import task_key
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.taskwipe import folders


class SealedRecordInvalid(ValueError):
    """A sealed record that does not open (module docstring)."""


async def opened(
    conn: AsyncConnection[Any], record: JournalRecord, session: LocalSession | None = None
) -> JournalRecord:
    """The record with its body opened (module docstring)."""
    text = journalseal.sealed_text(record.body)
    if text is None:
        return record
    sid = record.session_id
    if session is None and sid is not None:
        session = await records.get(conn, sid)
    if session is None or session.id != sid:
        raise SealedRecordInvalid("sealed record of no session of this runner")
    key = await task_key(session.task_id, create=False)
    if key is None:
        raise SealedRecordInvalid("sealed record of a task without a key")
    journal_key = journalseal.journal_key(folders.session_key(key, session.id))
    try:
        body = json.loads(journalseal.open_text(journal_key, session.id, record.kind, text))
    except (journalseal.SealError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SealedRecordInvalid("sealed record does not open") from exc
    if not isinstance(body, dict):
        raise SealedRecordInvalid("sealed record without an object")
    return replace(record, body=body)
