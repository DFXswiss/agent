"""The stored verification of the audit chain (ADR-1191 section 4: a result prepared in the background and stored,
which the call only reads; 03-api.md section 4.11, 02-data-model.md section 2.9).

`GET /v1/orgs/{org}/audit/verify` answers what the job `audit.verify` verified and stored, and how many rows of the
head it has not verified yet; it recomputes no hash. The operator's `agent-hub audit verify`
(`agent_hub.audit.query.verify`) stays the full check, which recomputes every row from `seq` 1 itself.

**The job** (`run_verify`, every `CHECK_SECONDS`) moves the two cursors of the one row of `hub.audit_verify` in steps
(`verify_step`) of at most `STEP_ROWS` rows. A step is a transaction of its own under the advisory lock `VERIFY_LOCK`,
taken with `pg_try_advisory_xact_lock`: while another hub process holds it the step does nothing, so no step waits for
it and no two processes verify the same rows; no request takes the lock. A pass (`verify_pass`) runs steps until no
cursor moves or `PASS_SECONDS` are over, with a pause of `PAUSE_SECONDS` after each step, in which the step's pool
connection is back in the pool and the worker thread computes nothing (ADR-1191 section 3: a job holds nothing a call
needs for long). Both cursors check each row with `agent_hub.audit.chain.row_verifies`, the per-row check of the full
verification, and every step goes on from the stored hash of the last row it verified, so the rows it verifies link
to the ones before:

- The tail (`seq`, `hash`) verifies the rows after the last verified one up to the head, and at every pass the rows
  written since. The first row that does not verify (or is missing) is stored as `broken_seq`; the tail stays before
  it and checks it again at each step, so a row that verifies again (after a restore) lets it go on and clears
  `broken_seq`.
- The sweep (`sweep_started_at`, `sweep_seq`, `sweep_hash`, `sweep_broken_seq`) verifies every row again from the start
  up to the tail, so a row changed after the tail verified it is found. A sweep starts in a step in which the tail has
  nothing to verify, at most once per `SWEEP_INTERVAL` since the start of the one before. A sweep that reaches the tail
  is complete: `swept_started_at` and `swept_seq` name the newest complete sweep. A sweep that finds a row that does
  not verify stops right before it (`sweep_broken_seq` is `sweep_seq + 1`) until the next sweep is due. The next sweep
  keeps that finding until it has verified past the row (then it clears it) or finds a row that does not verify
  itself, so the answer never forgets a known broken row while a sweep is on its way to it; no step of a sweep ends
  right before an earlier finding (`_sweep_through`), so a sweep that stopped and one on its way stay apart.

The tail goes first: the sweep moves only in a step in which the tail verified nothing. `checked_at` is the time of the
newest step.

**The answer** (`stored_verification`) reads the head of the chain, the row of `hub.audit_verify` and the newest
checkpoint of the hub key in one `REPEATABLE READ, READ ONLY` snapshot, each by its key, and checks the checkpoint as
the full check does (`checkpoint_valid`: its signature and the stored hash at its `seq`). `verified` is the tail
(`{seq: 0, hash: "0" * 64, at: null}` before the job's first step), `unverified` the rows of the head after it,
`broken_seq` the lower of the rows the tail and the sweep found that do not verify (null when neither found one),
`swept` the newest complete sweep (`{started_at, seq}`, null before the first). `ok` is true when no row was found that
does not verify and the checkpoint holds (or none exists yet). `state` is the hub's one statement about the chain
(`verdict`), which a client shows as it comes: `broken_row` when a row was found that does not verify (`broken_seq`),
`broken` when the checkpoint does not hold, `pending` while rows of the head are not verified yet (`unverified` above
0), `intact` otherwise.
With a signed anchor (`hub.audit_anchor`, ADR-063 section 6, `agent_hub.audit.anchor`) the answer also reads the anchor
by its key in the same snapshot: `proof` is `from_anchor` (else `full`) and `anchor` the anchor (else null); `ok` also
needs the anchor's signature under the hub key, an anchor that does not verify makes `state` `broken`, and a newest
checkpoint whose row the anchor's removal took holds by its signature alone (`checkpoint_valid` with the anchor).
`reads_waiting` (`agent_hub.audit.readwait.status`, read in the same snapshot) says how many first rows of reads are
committed but still wait for their place in the chain and since when (ADR-063 section 3,
amendment of 2026-12-18); they are no part of `head`, `unverified` or `state` until they are appended.
It also counts the windows of accepted pieces that are over and not written yet (`agent_hub.audit.pieces.unwritten`).
The one snapshot holds a window either as unwritten or with its row, so a record is never counted twice or left out.

**Where the cursors start** (`chain_start`): at the row before `seq` 1 (`seq` 0, no hash), or at the signed anchor's
`seq` and hash when the audit has one, so that neither cursor reaches the rows the anchor documents as removed; the rows
up to the anchor stay proven by the full check. It is the one place that names where the tail and every sweep start.
A cursor that stood before the anchor when the removal committed starts again at the anchor in the job's next step
(`from_anchor`): the tail with its `broken_seq` cleared, a started sweep with a finding at or before the anchor cleared
(a finding after it stays). The removal (`agent_hub.audit.prune.apply`) holds `VERIFY_LOCK` for its whole transaction,
so no step runs while rows go, and the next step sees the removal and the anchor together.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.audit import pieces, readwait
from agent_hub.audit.anchor import AuditAnchor, anchor_json, anchor_valid, read_anchor
from agent_hub.audit.chain import ChainCheck, read_audit, verify_rows
from agent_hub.audit.checkpoint import checkpoint_valid, newest_checkpoint
from agent_hub.audit.query import EMPTY_HASH, checkpoint_json
from agent_hub.crypto.encoding import format_time

Connection = psycopg.Connection[Any]

VERIFY_LOCK = 742180105
"""Advisory lock of the verification job (next to the checkpoint and event-batch locks 742180103 and 742180104)."""
STEP_ROWS = 500
"""The most rows one step verifies (half a batch of `read_audit`): the slowest single step took 35.8 ms over a chain of
12 million rows (`tests/platform/hub/audit_api/test_verify_timing.py` with `ROWS` at 12 million, pull request #1312)."""
CHECK_SECONDS = 10.0
PASS_SECONDS = 5.0
PAUSE_SECONDS = 0.05
SWEEP_INTERVAL = timedelta(hours=24)

_COLUMNS = (
    "seq, hash, broken_seq, checked_at, sweep_started_at, sweep_seq, sweep_hash, sweep_broken_seq, swept_started_at,"
    " swept_seq"
)
_UPSERT = (
    f"INSERT INTO hub.audit_verify (id, {_COLUMNS}) VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    f" ON CONFLICT (id) DO UPDATE SET ({_COLUMNS}) = ROW("
    + ", ".join(f"EXCLUDED.{column.strip()}" for column in _COLUMNS.split(","))
    + ")"
)


@dataclass(frozen=True)
class Verification:
    """The row of `hub.audit_verify` (module docstring); the default is the state before the job's first step."""

    seq: int = 0
    hash: str | None = None
    broken_seq: int | None = None
    checked_at: datetime | None = None
    sweep_started_at: datetime | None = None
    sweep_seq: int = 0
    sweep_hash: str | None = None
    sweep_broken_seq: int | None = None
    swept_started_at: datetime | None = None
    swept_seq: int | None = None

    @property
    def sweeping(self) -> bool:
        """A sweep has started, is not complete and has not stopped before a row that does not verify (a finding of an
        earlier sweep further on does not stop it)."""
        return (
            self.sweep_started_at is not None
            and self.swept_started_at != self.sweep_started_at
            and self.sweep_broken_seq != self.sweep_seq + 1
        )


def read_verification(connection: Connection) -> Verification:
    """The stored verification; the state before the first step when the job has written no row yet."""
    record = connection.execute(f"SELECT {_COLUMNS} FROM hub.audit_verify WHERE id = 1").fetchone()
    if record is None:
        return Verification()
    return Verification(
        seq=int(record[0]),
        hash=record[1],
        broken_seq=record[2],
        checked_at=record[3],
        sweep_started_at=record[4],
        sweep_seq=int(record[5]),
        sweep_hash=record[6],
        sweep_broken_seq=record[7],
        swept_started_at=record[8],
        swept_seq=record[9],
    )


def _store(connection: Connection, state: Verification) -> None:
    connection.execute(
        _UPSERT,
        (
            state.seq,
            state.hash,
            state.broken_seq,
            state.checked_at,
            state.sweep_started_at,
            state.sweep_seq,
            state.sweep_hash,
            state.sweep_broken_seq,
            state.swept_started_at,
            state.swept_seq,
        ),
    )


def chain_start(connection: Connection) -> tuple[int, str | None]:
    """Where both cursors start: the `seq` and hash of the verified row before the first row they check (module
    docstring) - the signed anchor when the audit has one, else the row before `seq` 1."""
    anchor = read_anchor(connection)
    return (0, None) if anchor is None else (anchor.seq, anchor.hash)


def from_anchor(state: Verification, anchor: AuditAnchor | None) -> Verification:
    """`state` with every cursor that stands before the anchor moved to it (module docstring): the tail, and a sweep
    that has started, go on from the anchor's `seq` and hash; a finding at or before the anchor's `seq` is cleared, a
    finding after it stays."""
    if anchor is None:
        return state
    if 0 < state.seq < anchor.seq:
        state = replace(state, seq=anchor.seq, hash=anchor.hash, broken_seq=None)
    if state.sweep_started_at is not None and state.sweep_seq < anchor.seq:
        found = state.sweep_broken_seq
        later = found if found is not None and found > anchor.seq else None
        state = replace(state, sweep_seq=anchor.seq, sweep_hash=anchor.hash, sweep_broken_seq=later)
    return state


def _head(connection: Connection) -> tuple[int, str] | None:
    found = connection.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    return None if found is None else (int(found[0]), str(found[1]))


def verify_range(connection: Connection, after: int, after_hash: str | None, through: int) -> ChainCheck:
    """Verify the rows `after + 1 .. through` against the verified row `after` whose hash is `after_hash`; a missing
    row does not verify."""
    check = verify_rows(read_audit(connection, after + 1, through), after + 1, after_hash)
    if check.ok and check.head_seq < through:
        return replace(check, ok=False, broken_seq=check.head_seq + 1)
    return check


def _tail(connection: Connection, state: Verification, head: int) -> tuple[Verification, bool]:
    """One step of the tail; the new state and whether every row it read verified (then it may go on)."""
    if state.seq == 0:
        start, start_hash = chain_start(connection)
        state = replace(state, seq=start, hash=start_hash)
    check = verify_range(connection, state.seq, state.hash, min(head, state.seq + STEP_ROWS))
    return replace(state, seq=check.head_seq, hash=check.head_hash, broken_seq=check.broken_seq), check.ok


def _sweep_through(state: Verification) -> int:
    """The last row of the sweep's next step: `STEP_ROWS` on, at most the tail, and one row further when the step would
    end right before the row of an earlier finding, so that a clean step never leaves the state of a sweep that stopped
    there (module docstring)."""
    through = min(state.seq, state.sweep_seq + STEP_ROWS)
    if state.sweep_broken_seq is not None and through == state.sweep_broken_seq - 1:
        return min(state.seq, state.sweep_broken_seq)
    return through


def _sweep(connection: Connection, state: Verification, now: datetime) -> tuple[Verification, bool]:
    """One step of the sweep; the new state and whether it verified rows and has more to verify."""
    if not state.sweeping:
        due = state.sweep_started_at is None or now - state.sweep_started_at >= SWEEP_INTERVAL
        if not due or state.seq == 0:
            return state, False
        start, start_hash = chain_start(connection)
        # the finding of the sweep before stays until this sweep has verified past its row (module docstring)
        state = replace(state, sweep_started_at=now, sweep_seq=start, sweep_hash=start_hash)
    earlier = state.sweep_broken_seq
    check = verify_range(connection, state.sweep_seq, state.sweep_hash, _sweep_through(state))
    if not check.ok:
        found = check.broken_seq
    elif earlier is not None and check.head_seq < earlier:
        found = earlier
    else:
        found = None
    state = replace(state, sweep_seq=check.head_seq, sweep_hash=check.head_hash, sweep_broken_seq=found)
    if check.ok and check.head_seq >= state.seq:
        return replace(state, swept_started_at=state.sweep_started_at, swept_seq=check.head_seq), False
    return state, check.ok


def verify_step(connection: Connection, now: datetime) -> bool:
    """One step of the job (module docstring) in a transaction of its own; whether a cursor verified rows and has more
    to verify. False when another process holds `VERIFY_LOCK`, the audit is empty or neither cursor has a row left."""
    with connection.transaction():
        locked = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (VERIFY_LOCK,)).fetchone()
        if locked != (True,):
            return False
        head = _head(connection)
        if head is None:
            return False
        state = from_anchor(replace(read_verification(connection), checked_at=now), read_anchor(connection))
        moved = False
        if state.seq < head[0]:
            state, moved = _tail(connection, state, head[0])
        if not moved:
            state, moved = _sweep(connection, state, now)
        _store(connection, state)
        return moved


def verify_pass(
    connect: Callable[[], AbstractContextManager[Connection]],
    clock: Callable[[], datetime],
    *,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Steps until none moves or `PASS_SECONDS` are over, each with a connection of its own and a pause after it; the
    number of steps that moved."""
    ends = monotonic() + PASS_SECONDS
    moved = 0
    while True:
        with connect() as connection:
            if not verify_step(connection, clock()):
                return moved
        moved += 1
        if monotonic() >= ends:
            return moved
        sleep(PAUSE_SECONDS)


def run_verify(context: Any) -> int:
    """One pass of the job on the hub clock."""
    return verify_pass(context.pool.connection, context.clock)


def verdict(*, broken: bool, checkpoint_ok: bool, unverified: int, anchor_ok: bool = True) -> str:
    """The `state` of the answer (module docstring): `broken_row` when a row was found that does not verify, `broken`
    when the checkpoint or the anchor does not hold, `pending` while rows of the head are not verified yet, else
    `intact`."""
    if broken:
        return "broken_row"
    if not checkpoint_ok or not anchor_ok:
        return "broken"
    if unverified > 0:
        return "pending"
    return "intact"


def stored_verification(
    connection: Connection, hub_key_id: str, hub_public_key: bytes, *, pieces_opened_by: datetime | None = None
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/audit/verify` (module docstring); `connection` must not be inside a
    transaction. A window of pieces opened at or before `pieces_opened_by` is over, by the read log's clock and window,
    which the route names; without it only the windows that ended early count (`pieces.unwritten`)."""
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        head = _head(connection)
        state = read_verification(connection)
        anchor = read_anchor(connection)
        checkpoint = newest_checkpoint(connection, hub_key_id)
        checkpoint_ok = checkpoint is None or checkpoint_valid(connection, checkpoint, hub_public_key, anchor)
        unwritten = pieces.unwritten(connection, pieces_opened_by, readwait.STATUS_LIMIT + 1)
        reads_waiting = readwait.status(connection, unwritten=unwritten)
    anchor_ok = anchor is None or anchor_valid(anchor, hub_key_id, hub_public_key)
    head_seq, head_hash = (0, EMPTY_HASH) if head is None else head
    broken = [seq for seq in (state.broken_seq, state.sweep_broken_seq) if seq is not None]
    swept = None
    if state.swept_started_at is not None and state.swept_seq is not None:
        swept = {"started_at": format_time(state.swept_started_at), "seq": state.swept_seq}
    unverified = max(head_seq - state.seq, 0)
    return {
        "ok": not broken and checkpoint_ok and anchor_ok,
        "state": verdict(broken=bool(broken), checkpoint_ok=checkpoint_ok, unverified=unverified, anchor_ok=anchor_ok),
        "head": {"seq": head_seq, "hash": head_hash},
        "checkpoint": None if checkpoint is None else checkpoint_json(checkpoint),
        "verified": {
            "seq": state.seq,
            "hash": EMPTY_HASH if state.hash is None else state.hash,
            "at": None if state.checked_at is None else format_time(state.checked_at),
        },
        "unverified": unverified,
        "broken_seq": min(broken) if broken else None,
        "swept": swept,
        "proof": "full" if anchor is None else "from_anchor",
        "anchor": None if anchor is None else anchor_json(anchor),
        "reads_waiting": reads_waiting,
    }
