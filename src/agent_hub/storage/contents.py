"""The stored event contents of before 2026-12-14 above today's cap are removed (owner decision of 2026-12-15; ADR-111
addendum 2026-12-15 on event contents, KONZEPT E-66).

The owner's decision, verbatim: „Event-Inhalte: Alle Events der Arten session.tool, operation.result, workvm.run und
session.file, die vor dem 14.12.2026 00:00 UTC gespeichert wurden und grösser sind als die heutige Kürzungsgrenze ihrer
Art, werden gelöscht - bei allen Tasks, auch laufenden (Owner: 'Alles vor dem 14.12.'). Umsetzung als Aufräum-Klasse
des Hubs (storage-cleanup, mit Probelauf/dry run), keine Ad-hoc-SQL; die Lücke im Task-Verlauf soll im Web als 'Eintrag
entfernt (Aufräumen 2026-12)' erkennbar sein statt still zu fehlen, soweit das ohne Signaturbruch der verbleibenden
Events geht.“

**Which events.** An event of `KINDS`, stored (`received_at`) before `CUTOFF`, whose sealed content (`size`, the bytes
of `ct`) is larger than `CAP_BYTES` - in every task, running or not. The hub never opens an event, so it judges by the
stored size, and reads „die heutige Kürzungsgrenze ihrer Art“ as one bound of 8192 bytes of sealed content (body JSON
plus the 16-byte seal tag) for all four kinds - a reading, not a cap the code applies in bytes (ADR-111 addendum
2026-12-15 on event contents, open with the owner). The runner caps three fields of a `session.tool` at 8192 characters
each (`agent_runner.sessions.clip.FIELD_CAP`), which is up to about 148 KB sealed (up to 6 bytes per escaped control
character), and kept 8192 characters of a run's output until 2026-12-12; events of these kinds within those character
caps but above 8192 sealed bytes are removed too. `operation.result` and `session.file` have no cap today. How many
events of before 2026-12-14 above the bound still carried content is not measured; an event at or below the bound stays,
also when it carried content. The database holds the same rule (`hub.event_contents_2026_12`, migration
`20261215135002_event_contents_cleanup`); a test keeps the two equal.

**How.** `prune_all` (the class `event-contents-2026-12`, `agent-hub storage-cleanup --apply --class
event-contents-2026-12`) reads the candidates in one read of `hub.event` and removes them scope by scope in
batches of `batch` events, each in its own short transaction, through `hub.prune_event_contents`: the function removes
only what the rule names - for `session.tool` and `session.file`, the kinds the audit job summarised when these events
were stored (before 2026-12-14), only at or below the job's cover -, writes a placeholder per event into
`hub.event_removed` and accounts in `hub.event_pruned`. An event the function leaves (above the cover) is found again
by the next run. Without `--apply` the class only counts (`found`,
`by_kind`).

**What stays verifiable.** Every kept event is the signed original: an event signs its own header and ciphertext only
(04-crypto.md section 4.3), so the removal of another changes nothing it proves. The restore
(`agent_hub.backup.restore.verify_events`) checks per scope that the kept events and the pruned count make up the head
and that the XORs match, as for terminal output. The audit chain is not touched.

**The gap in the history.** `hub.event_removed` keeps for every removed event its place (scope and seq), its ID and the
plaintext header facts the hub stored beside it anyway (task, session, author, kind, `ts`) - no content, no signature.
`agent_hub.events.removed` reads them for `GET /v1/scopes/{scope_id}/removed-events`, and the web's chat shows each
as „Eintrag entfernt (Aufräumen 2026-12)“ / "Entry removed (cleanup 2026-12)" where the event stood.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
NAME = "event-contents-2026-12"
KINDS = ("session.tool", "operation.result", "workvm.run", "session.file")
"""The kinds of the owner's decision, in its order."""
CUTOFF = datetime(2026, 12, 14, tzinfo=UTC)
"""Events stored before this moment (`received_at`), the owner's „vor dem 14.12.2026 00:00 UTC“."""
CAP_BYTES = 8192
"""The bound of sealed content, the class's reading of today's cap for all four kinds (module docstring): an event above
it is removed."""
AUDITED = ("session.tool", "session.file")
"""The kinds the audit job summarised when these events were stored (before 2026-12-14; the other two kinds had an
`event.append` row each): removed only at or below the job's cover. Fixed for this class: a later change of
`agent_hub.audit.eventbatch.BATCHED_KINDS` (more kinds summarised) does not concern events stored before then."""
REASON = "cleanup-2026-12"
"""The reason of every placeholder (`hub.event_removed.reason`)."""
SETTING = "event-contents-2026-12"
"""The value of `hub.prune` while the function removes (the trigger lets nothing else through)."""
BATCH = 2000
"""Events removed per transaction."""

RULE = (
    "e.kind = ANY(%(kinds)s) AND e.received_at < %(cutoff)s AND e.size > %(cap)s"
    " AND (e.kind <> ALL(%(audited)s) OR e.scope_seq <= COALESCE(c.covered_seq, 0))"
)
"""The rule of `hub.prune_event_contents` on the event `e` with its scope's audit cover `c` (left-joined)."""
FROM = "FROM hub.event e LEFT JOIN hub.event_audit_cover c ON c.scope_id = e.scope_id WHERE "


def params() -> dict[str, Any]:
    return {"kinds": list(KINDS), "cutoff": CUTOFF, "cap": CAP_BYTES, "audited": list(AUDITED)}


def by_kind(connection: Connection) -> dict[str, Pruned]:
    """The dry run: per kind of `KINDS` the events the function would remove now and their sealed bytes (`size`, the
    bytes `hub.event_pruned` accounts), read only."""
    rows = connection.execute(
        f"SELECT e.kind, count(*), COALESCE(sum(e.size), 0) {FROM}{RULE} GROUP BY e.kind", params()
    ).fetchall()
    found = {str(row[0]): Pruned(int(row[1]), int(row[2])) for row in rows}
    return {kind: found.get(kind, Pruned()) for kind in KINDS}


def candidates(connection: Connection) -> list[tuple[UUID, int]]:
    """`(scope_id, scope_seq)` of every event the function would remove now, in key order (one read; the rule names
    only events stored before `CUTOFF`, so nothing new joins them)."""
    rows = connection.execute(
        f"SELECT e.scope_id, e.scope_seq {FROM}{RULE} ORDER BY e.scope_id, e.scope_seq", params()
    ).fetchall()
    return [(row[0], int(row[1])) for row in rows]


def remove(connection: Connection, scope_id: UUID, seqs: list[int], now: datetime) -> Pruned:
    """Remove the named events of one scope through `hub.prune_event_contents` (only those its rule names)."""
    row = connection.execute(
        "SELECT pruned_events, pruned_bytes FROM hub.prune_event_contents(%s, %s::bigint[], %s)", (scope_id, seqs, now)
    ).fetchone()
    assert row is not None  # the function always returns one row
    return Pruned(int(row[0]), int(row[1]))


def prune_all(pool: Pool, now: datetime, batch: int = BATCH, pause: Callable[[], None] = lambda: None) -> Pruned:
    """One pass (module docstring): the candidates of one read, removed in batches of `batch` events of one scope,
    each its own transaction, with `pause` after every full batch."""
    with pool.connection() as connection:
        found = candidates(connection)
    scopes: dict[UUID, list[int]] = {}
    for scope_id, seq in found:
        scopes.setdefault(scope_id, []).append(seq)
    total = Pruned()
    for scope_id, seqs in scopes.items():
        for start in range(0, len(seqs), batch):
            part = seqs[start : start + batch]
            with transaction(pool) as connection:
                total += remove(connection, scope_id, part, now)
            if len(part) == batch:
                pause()
    return total
