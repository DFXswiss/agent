"""Who holds a `write` terminal on a main session's pane, as a fact the device verified (KONZEPT E-58, ADR-680).

Text typed into a session's pane starts a turn that names no prompt (KONZEPT E-52). Only two things can type into
that pane: the guest, which types only registered prompts (their turns are never typed turns), and a person's
terminal attached with `write` access (`agent_guest.attach`: a reader's tmux client takes no keys; the tmux server is
root's, its socket 0600, out of reach of the session's sandbox). So the persons who held a `write` terminal on the
pane while a typed text was written are the only possible authors of it. This module records them; the decision who
acts in the typed turn is `agent_runner.credentials.acting` (`prompt_accepted`), the only place that decides it.

- `held(flow, session, access)`: around the `sshd` of one connection (`terminal.requests._join`). For `write` access it
  stores the row `runner.terminal_writer` - the request, the session, the person the request acts for (`flow.user`:
  the device checked the request's signature against the person or the person's agent and maps an agent to its user,
  `requests.service`), this daemon run (`BOOT`) - in its own transaction **before** the `sshd` starts, and marks it
  ended (`detached_at`) after the `sshd` ended. A row that cannot be stored never leaves an unrecorded writer: the
  connection starts read-only instead (`runner.terminal writer_unrecorded error=<type>`), so nobody can type on it.
  An end that cannot be stored is logged (`writer_unclosed`); the row then counts as lasting, which can only make
  more people count, never fewer.
- `ENDED`: SQL of the end of a connection - its `detached_at`, while it lasts `infinity`, and for an open row of an
  earlier daemon run the start of this run (`BOOT_AT`): the connection cannot have outlived the daemon that relayed
  it, so that time is a safe upper bound of its end.
- A row is pruned when a new one is stored, once it ended more than a day ago (by `ENDED`) and can no longer count
  for a typed turn: its session ended, is gone, or its window (`MARGIN` before the session's previous acceptance) began
  after the row ended. A long turn keeps the rows of everybody who may have queued text in it.

Nothing of the terminal's content is stored: only who, which session, and when (E-46).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

BOOT = str(uuid.uuid4())
"""This daemon run (module docstring, `ENDED`)."""
BOOT_AT = datetime.now(UTC)
"""When this daemon run began (when this module was loaded; no connection of this run is older)."""
WRITE = "write"
READ = "read"
ENDED = "COALESCE(w.detached_at, CASE WHEN w.boot = %(boot)s::uuid THEN 'infinity'::timestamptz ELSE %(boot_at)s END)"
"""SQL of a connection's end (module docstring); parameters `boot` and `boot_at` (`params`)."""
KEEP = "1 day"
MARGIN = "10 minutes"
"""How far before a session's previous acceptance a `write` terminal still counts for its next typed turn
(`credentials.acting.TYPED_MARGIN`); a row stays while it may still count."""


def params() -> dict[str, Any]:
    """The parameters of `ENDED`."""
    return {"boot": BOOT, "boot_at": BOOT_AT}


def _line(flow: Any, text: str) -> None:
    flow.context.log.write(f"runner.terminal {text} request_id={flow.id}\n")
    flow.context.log.flush()


async def attached(conn: AsyncConnection[Any], *, request_id: str, session_id: str, user_id: str) -> None:
    """Store a `write` connection that starts now (a repeated request ID keeps its first row) and prune old rows."""
    await conn.execute(
        "INSERT INTO runner.terminal_writer (request_id, session_id, user_id, boot) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (request_id) DO NOTHING",
        (request_id, session_id, user_id, BOOT),
    )
    await conn.execute(
        f"DELETE FROM runner.terminal_writer w WHERE {ENDED} < now() - interval '{KEEP}' AND NOT EXISTS (SELECT 1"
        " FROM runner.session s WHERE s.id = w.session_id AND s.ended_at IS NULL AND"
        f" {ENDED} >= COALESCE(s.accepted_at - interval '{MARGIN}', '-infinity'::timestamptz))",
        params(),
    )


async def detached(conn: AsyncConnection[Any], request_id: str) -> None:
    """The connection of `request_id` ended now (an ended one keeps its first end)."""
    await conn.execute(
        "UPDATE runner.terminal_writer SET detached_at = now() WHERE request_id = %s AND detached_at IS NULL",
        (request_id,),
    )


@asynccontextmanager
async def held(flow: Any, session_id: str, access: str) -> AsyncIterator[str]:
    """The access the connection's `sshd` gets, with a `write` connection recorded while the block runs (module
    docstring)."""
    if access != WRITE:
        yield access
        return
    try:
        async with flow.context.pool.connection() as conn:
            await attached(conn, request_id=flow.id, session_id=session_id, user_id=flow.user)
    except Exception as error:
        # an unrecorded writer could type unseen: the connection only watches (fail closed)
        _line(flow, f"writer_unrecorded error={type(error).__name__}")
        yield READ
        return
    try:
        yield WRITE
    finally:
        try:
            async with flow.context.pool.connection() as conn:
                await detached(conn, flow.id)
        except Exception as error:
            # the row then counts as lasting: more writers count, never fewer
            _line(flow, f"writer_unclosed error={type(error).__name__}")
