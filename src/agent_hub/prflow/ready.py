"""The hub writes Ready itself (WP-29b, item RG-01 of ADR-1932): the `ready` intents of the mode `hub`.

A runner decides nothing about Ready and writes no Ready (the owner's rule of 2026-12-21, ADR-1932). Two paths record
a `ready` intent of the mode `hub` (`readying.MODE`) in `hub.core_pull_intent`, each after the hub decided it from its
own facts of exactly the head:

- a session's `github.update_pull_request` with `draft` false, accepted by check H3e of the registration
  (`agent_hub.operations.readying`, detail `origin` `session`);
- auto-merge's Ready of a finished draft (`agent_hub.automerge.store`, "Ready"; detail `origin` `auto_merge`), which
  ordered a device before.

Every `INTERVAL_SECONDS` one pass (`run_pass`) takes those intents without any row in `hub.core_pull_intent_run`,
recorded within `store.LIVE_WINDOW`, oldest first, in pages of `LIMIT` after the last one it read (a cursor of
`recorded_at` and `id`): it reads the next page while the page was full and fewer than `LIMIT` intents got an outcome,
at most `PAGES` pages, so intents deferred for want of facts never starve newer ones. It carries each out at most once,
as
`prflow.live` carries out its writes (its lock class `live.LOCK`, its rows `live.CLAIMED`):

1. In a first transaction, under the advisory lock of the key taken without waiting, the intent is revalidated against
   the reader's newest row (`store.read_pull`): another organization than the intent's is `refused:foreign_org`; a pull
   request that is no longer open at exactly the intent's head, or no draft any more, is `stale`; the hub's facts of
   exactly that head (`facts.FactsAssessor`) are asked again and must still allow Ready (`readying.refusal_of`: the
   guard does not own Ready, no person's hold, Review 1 and a clean Review 2) - a refusal is `stale`; no fresh facts or
   a hold that did not read yet leave it for the next pass. The
   organization must have the hub's writer now (`readying.writes_for`), else it waits as well. Then it is claimed.
2. Outside every transaction the merge executor's writer (`merging.policy.writer`, the one App of DFX Agent through
   the shared provider, ADR-1660 section 7) writes it (`AppWriter.ready`): no call holds a row or a lock a request waits
   for (ADR-1191 section 3).
3. A second transaction records the outcome: `done`, `refused:<code>` or `failed`.

A writer that is not wired (`merge_executor` off, no provider) is not available: the pass reads nothing, and the
registration refuses Ready with `hub_writer_unavailable` before (`readying.writes_for`), so no session waits for an
intent nobody writes. No feature switch of its own: the removal from the runners is unconditional.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.merging import policy
from agent_hub.merging.github_writer import WriterError

from . import live, store
from .facts import FactsAssessor

LOG = logging.getLogger("agent_hub.prflow")
MODE = "hub"
"""The mode of the intents this job carries out (`agent_hub.operations.readying.MODE`)."""
INTERVAL_SECONDS = 10.0
LIMIT = 50
PAGES = 10
"""The most pages of `LIMIT` pending intents one pass reads (`live.PAGES`), so intents deferred for want of fresh facts
never starve newer ones and a pass still ends."""
_PENDING = (
    "SELECT i.org_id, i.repo_id, i.number, i.head_sha, i.kind, i.key, i.detail, i.recorded_at, i.id"
    " FROM hub.core_pull_intent i"
    " WHERE i.recorded_at > %s AND (i.recorded_at, i.id) > (%s, %s) AND i.kind = 'ready' AND i.mode = 'hub'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " ORDER BY i.recorded_at, i.id LIMIT %s"
)
"""The next page of pending intents after a position (`recorded_at`, `id`) of the pass (as `live._PENDING`)."""


def _refusal_of(connection: Any, pull: store.Pull) -> str | None:
    """`readying.refusal_of` of the facts of exactly the head; `deferred` without them (step 1)."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` imports this package

    try:
        with connection.transaction():  # a savepoint: a failed statement of the assessor never ends the claim
            assessment = FactsAssessor().assess(connection, pull)
    except Exception:
        LOG.exception("prflow.ready assessor repo=%s number=%d failed", pull.repo_id, pull.view.number)
        return live.DEFERRED
    if assessment is None or assessment.head_sha != pull.view.head_sha:
        return live.DEFERRED
    found = readying.refusal_of(assessment)
    if found == "facts_unavailable":
        return live.DEFERRED  # a person's hold that did not read yet (`pending`, `unavailable`): read again next pass
    if found is not None:
        return "stale"
    return None if readying.writes_for(pull.org_id) else live.DEFERRED


def _claim(connection: Any, row: Sequence[Any], now: datetime) -> tuple[str | None, policy.Pinned | None]:
    """Step 1: (`stale` or `FOREIGN`, None) recorded at once, (`DEFERRED`, None) left for the next pass, (`claimed`, the
    write) claimed, (None, None) when another process holds or claimed it."""
    org, repo_id, number, head_sha, key = cast(UUID, row[0]), cast(UUID, row[1]), int(row[2]), str(row[3]), str(row[5])
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (live.LOCK, key)).fetchone()
    if not locked or not locked[0] or connection.execute(live._RAN, (org, key)).fetchone() is not None:
        return None, None
    pull = store.read_pull(connection, repo_id, number)
    found: str | None
    if pull is None:
        found = "stale"
    elif pull.org_id != org:
        found = live.FOREIGN
    elif pull.view.state != "open" or pull.view.head_sha != head_sha or not pull.view.draft:
        found = "stale"
    else:
        found = _refusal_of(connection, pull)
    if found == live.DEFERRED:
        return found, None
    if found is not None or pull is None:
        connection.execute(live._RUN, (uuid7(), org, key, found or "stale", now))
        return found, None
    connection.execute(live._RUN, (uuid7(), org, key, live.CLAIMED, now))
    write = policy.Pinned(
        id=key,
        repo=pull.full_name,
        number=number,
        base=pull.view.base,
        head_sha=head_sha,
        policy_version=None,
        attempts=0,
        origin="ready",
        person=False,
        org=str(org),
    )
    return live.CLAIMED, write


def _written(writer: Any, write: policy.Pinned) -> str:
    """Step 2, outside every transaction: the outcome of the write."""
    try:
        written = writer.ready(write)
    except WriterError as error:
        return _refused(error.code)
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("prflow.ready key=%s org=%s failed", write.id, write.org)
        return "failed"
    if written.outcome == "ready":
        return "done"
    return _refused(written.code or written.outcome)


def _refused(code: str) -> str:
    """`refused:<code>` in the form of `hub.core_pull_intent_run.outcome` (`[a-z0-9_]{1,40}`)."""
    return "refused:" + (re.sub(r"[^a-z0-9_]", "_", code.lower())[:40] or "unknown")


def _one(pool: Any, row: Sequence[Any], now: datetime, writer: Any) -> str:
    """Steps 1 to 3 for one pending intent; the name it is counted by."""
    try:
        with transaction(pool) as connection:
            outcome, write = _claim(connection, row, now)
        if write is not None:
            outcome = _written(writer, write)
            with transaction(pool) as connection:
                connection.execute(live._RUN, (uuid7(), cast(UUID, row[0]), row[5], outcome, now))
    except Exception:  # one intent's failure is logged and never stops the others; a claim is never run again
        LOG.exception("prflow.ready key=%s failed", row[5])
        outcome = "error"
    return "locked" if outcome is None else outcome


def run_pass(pool: Any, now: datetime, writer: Any) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome. Nothing while the writer is not available or cannot
    write Ready."""
    if not callable(getattr(writer, "ready", None)) or not writer.available():
        return {}
    start = now - store.LIVE_WINDOW
    after: tuple[Any, Any] = (start, UUID(int=0))
    counted: dict[str, int] = {}
    handled = 0
    for _ in range(PAGES):
        with transaction(pool) as connection:
            rows = connection.execute(_PENDING, (start, after[0], after[1], LIMIT)).fetchall()
        for row in rows:
            name = _one(pool, row, now, writer)
            counted[name] = counted.get(name, 0) + 1
            handled += name not in (live.DEFERRED, "locked")
        if len(rows) < LIMIT or handled >= LIMIT:
            break
        after = (rows[-1][7], rows[-1][8])
    if counted:
        LOG.info("prflow.ready %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass with the merge executor's writer in use (module docstring)."""
    return run_pass(context.pool, context.clock(), policy.writer())


JOBS = (Job("prflow.ready", INTERVAL_SECONDS, sweep),)
