"""Removal of the legacy read rows of the audit with a new signed anchor (ADR-063 addendum of 2026-12-15):
`agent-hub audit prune-reads`.

- `measure` (the dry run, the default of the command; the writer reads): per action of `anchor.REMOVABLE` the number,
  the first and last `seq` and the stored bytes of the rows written before its cut-off, and the anchor when the audit
  has one already. It changes nothing.
- `apply` (`--apply`, as the owner, `AGENT_HUB_OWNER_DATABASE`): one transaction under the advisory lock
  `agent_hub.audit.verification.VERIFY_LOCK` of the job `audit.verify`, held to its end, so no step of that job runs
  while rows go and no second run starts. Without an anchor it reads the chain from `seq` 1 to the head it found
  (`read_audit`, in blocks bounded by bytes) and verifies every hash and link while it reads (`verify_rows`): a chain
  that does not verify is refused (`PruneRefused`) and nothing is removed. Every row the decision names
  (`anchor.removable`) below that head goes through the database function `hub.prune_audit_reads` in batches of
  `batch` rows; every other row is added to the digest of the kept rows (`anchor.KeptSeal`). At the end it signs the
  anchor with the hub key (`anchor.sign_anchor`) - the head, the kept rows and their digest, the removed rows and their
  range, the cut-offs - and stores it in `hub.audit_anchor`. The removal and the anchor commit together or not at all:
  a run that stops halfway leaves the chain as it was.
- A second run finds the anchor and changes nothing (`Applied.created` False); a hub without such rows (a fresh one)
  gets no anchor.

The transaction locks only the removed rows; the hub keeps appending above the head meanwhile (its rows link to the
head, which stays). The removal and the anchor commit together, so every single statement of a reader sees the chain
before or after them; the full verification (`agent_hub.audit.query.verify`, behind `agent-hub audit verify`) reads
head, anchor and chain in one `REPEATABLE READ` snapshot, so it checks either the chain before the removal or the chain
after it with its anchor, never the gaps without the anchor. The job behind `GET /v1/orgs/{org}/audit/verify` takes no
step during the run (the lock) and, after it, moves a cursor that stood before the anchor to it
(`agent_hub.audit.verification.from_anchor`). The export
reads in one such snapshot as well, and the restore checks the rows of its files. The space goes back to the file
system only with `agent-hub storage-reclaim --table audit` (runbook hub-storage section 9).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from agent_core.signing import HubSigner
from agent_hub.audit.anchor import (
    DEVICE_READS_BEFORE,
    REMOVABLE,
    SESSION_READS_BEFORE,
    AuditAnchor,
    KeptSeal,
    insert_anchor,
    read_anchor,
    removable,
    sign_anchor,
)
from agent_hub.audit.chain import StoredAudit, read_audit, verify_rows
from agent_hub.audit.verification import VERIFY_LOCK

Connection = psycopg.Connection[Any]

BATCH = 5000
"""Rows removed per call of `hub.prune_audit_reads`."""


class PruneRefused(RuntimeError):
    """The chain does not verify, so nothing is removed; the message names the first row that does not."""


@dataclass(frozen=True)
class Found:
    """The rows of one action the decision names: count, first and last `seq`, stored bytes."""

    action: str
    before: datetime
    rows: int
    first_seq: int | None
    last_seq: int | None
    bytes: int


@dataclass(frozen=True)
class Applied:
    """The result of `apply`: the anchor (None when there was nothing to remove) and whether this run wrote it."""

    anchor: AuditAnchor | None
    created: bool


def measure(connection: Connection) -> list[Found]:
    """The rows each action of `REMOVABLE` would lose (the dry run; reads only)."""
    actions = sorted(REMOVABLE)
    records = connection.execute(
        "SELECT r.action, count(a.seq), min(a.seq), max(a.seq), COALESCE(sum(pg_catalog.pg_column_size(a.*)), 0)"
        " FROM unnest(%s::text[], %s::timestamptz[]) AS r(action, before)"
        " LEFT JOIN hub.audit a ON a.action = r.action AND a.at < r.before"
        " GROUP BY r.action ORDER BY r.action",
        (actions, [REMOVABLE[action] for action in actions]),
    ).fetchall()
    return [
        Found(
            action=str(record[0]),
            before=REMOVABLE[str(record[0])],
            rows=int(record[1]),
            first_seq=None if record[2] is None else int(record[2]),
            last_seq=None if record[3] is None else int(record[3]),
            bytes=int(record[4]),
        )
        for record in records
    ]


@dataclass
class _Run:
    """The state of one pass of `apply`."""

    connection: Connection
    head_seq: int
    batch: int
    seal: KeptSeal
    pending: list[int]
    removed: int = 0
    first: int = 0
    last: int = 0

    def flush(self) -> None:
        """Remove the pending rows through the database function, which refuses any row outside the decision."""
        if not self.pending:
            return
        record = self.connection.execute("SELECT hub.prune_audit_reads(%s::bigint[])", (self.pending,)).fetchone()
        if record is None or int(record[0]) != len(self.pending):
            raise PruneRefused("the audit rows to remove changed during the run")
        self.pending = []

    def rows(self) -> Iterator[StoredAudit]:
        """The rows up to the head, each sorted into removed or kept on the way to the verifier."""
        for stored in read_audit(self.connection, 1, self.head_seq):
            if stored.seq < self.head_seq and removable(stored):
                self.pending.append(stored.seq)
                self.first = self.first or stored.seq
                self.last = stored.seq
                self.removed += 1
                if len(self.pending) >= self.batch:
                    self.flush()
            else:
                self.seal.add(stored)
            yield stored


def apply(connection: Connection, signer: HubSigner, now: datetime, batch: int = BATCH) -> Applied:
    """Remove the rows of the decision and write the signed anchor, in one transaction (module docstring)."""
    with connection.transaction():
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (VERIFY_LOCK,))
        existing = read_anchor(connection)
        if existing is not None:
            return Applied(existing, created=False)
        head = connection.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        if head is None:
            return Applied(None, created=False)
        run = _Run(connection, int(head[0]), batch, KeptSeal(), [])
        check = verify_rows(run.rows(), 1, None)
        if not check.ok or check.head_seq != run.head_seq:
            raise PruneRefused(f"the audit chain does not verify at seq {check.broken_seq or check.head_seq + 1}")
        if run.removed == 0:
            return Applied(None, created=False)
        run.flush()
        anchor = sign_anchor(
            signer,
            AuditAnchor(
                seq=run.head_seq,
                hash=str(head[1]),
                kept=run.seal.count,
                kept_digest=run.seal.hexdigest(),
                removed=run.removed,
                removed_first=run.first,
                removed_last=run.last,
                session_reads_before=SESSION_READS_BEFORE,
                device_reads_before=DEVICE_READS_BEFORE,
                hub_key_id=signer.key_id,
                published_at=now,
                signature=b"",
            ),
        )
        insert_anchor(connection, anchor)
        return Applied(anchor, created=True)
