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

0. First the read-only revalidation of step 1 (the reader's row, the hub's facts, the writer for the organization)
   without a lock: an intent it defers or refuses costs no read of GitHub (Review 1 of #1939). Only for an intent the
   hub would claim now, the pull request's node ID comes from the central reader's row (`hub.core_pull.node_id`, E-93:
   no read of GitHub here; an intent whose row names none yet waits for the reader), and outside every transaction
   the writer resolves the organization's scope and a token of the write before anything is claimed
   (`AppWriter.ready_scope`). While one of them is missing for now (`scope_unknown`, a token not given) nothing is
   claimed or recorded and the next pass asks again; one that will never come (outside a known scope) is recorded
   `refused:<code>` under the lock below.
1. In a first transaction, under the advisory lock of the key taken without waiting, the intent is revalidated against
   the reader's newest row (`store.read_pull`): another organization than the intent's is `refused:foreign_org`; a pull
   request that is no longer open at exactly the intent's head, or no draft any more, is `stale`; the hub's facts of
   exactly that head (`facts.FactsAssessor`) are asked again and must still allow Ready (`readying.refusal_of`: no
   person's hold - for a session's intent read for the account the session acts as, `detail.actor` -, Review 1 and a
   clean Review 2) - a refusal is `stale`; no fresh facts or
   a hold that did not read yet leave it for the next pass. The
   organization must have the hub's writer now (`readying.writes_for`), else it waits as well. Then it is claimed.
2. Outside every transaction the merge executor's writer (`merging.policy.writer`, the one App of DFX Agent through
   the shared provider, ADR-1660 section 7) writes it (`AppWriter.mark_ready`, the node ID of step 0): no call holds a
   row or a lock a request waits for (ADR-1191 section 3).
3. A second transaction records the outcome: `done`, `refused:<code>` or `failed`.

A Ready that ends without the write - `stale`, `refused:<code>`, `failed`, or never run within `store.LIVE_WINDOW` -
is told to the task and wanted again by auto-merge (`agent_hub.operations.readying.failed`,
`agent_hub.automerge.store._ready_failed`), never lost silently.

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
NODE = "SELECT node_id FROM hub.core_pull WHERE repo_id = %s AND number = %s"
"""GitHub's node ID of the pull request as the central reader keeps it (`agent_hub.pulls.graphql.Pull.node_id`, E-93;
the primary key of the reader's row)."""


def _own(row: Sequence[Any]) -> int | None:
    """The account a session's intent acts as (`detail.actor`, `readying.record`); None for auto-merge's own."""
    detail = row[6]
    found = detail.get("actor") if isinstance(detail, dict) else None
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def _refusal_of(connection: Any, pull: store.Pull, own: int | None = None) -> str | None:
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
    found = readying.refusal_of(assessment, own)
    if found == "facts_unavailable":
        return live.DEFERRED  # a hold that did not read (`unavailable`, or facts built before it): read again next pass
    if found is not None:
        return "stale"
    return None if readying.writes_for(pull.org_id) else live.DEFERRED


def _pinned(pull: store.Pull, row: Sequence[Any]) -> policy.Pinned:
    """The write of a pending row for the writer (its key as the request's ID)."""
    return policy.Pinned(
        id=str(row[5]),
        repo=pull.full_name,
        number=int(row[2]),
        base=pull.view.base,
        head_sha=str(row[3]),
        policy_version=None,
        attempts=0,
        origin="ready",
        person=False,
        org=str(row[0]),
    )


def _allowed_now(pull: store.Pull | None, row: Sequence[Any]) -> bool:
    """The reader's row still allows the write: the intent's organization, open at exactly its head, a draft."""
    return (
        pull is not None
        and pull.org_id == row[0]
        and pull.view.state == "open"
        and pull.view.head_sha == str(row[3])
        and pull.view.draft
    )


def _prepared(pool: Any, row: Sequence[Any], writer: Any) -> str | policy.Written | None:
    """Step 0, before any claim (Review 2 of #1939): the scope, the token and the node ID of the pull request
    (`AppWriter.ready_scope`, no read of GitHub), asked outside every transaction, and the node ID the central reader
    keeps (`NODE`). The node ID; a `Written` refusal that will not change;
    `DEFERRED` while one of them is missing for now (nothing is claimed or recorded: the next pass asks again); None
    when the reader's row or the hub's facts no longer allow the write (the claim records why). The writer is asked
    only for an intent the hub would claim now (Review 1 of #1939): the read-only revalidation of step 1 - the
    reader's row, the facts and the writer for the organization - runs first, so an intent deferred for want of facts
    or of the writer costs no read of GitHub, on the App's quota the merge executor shares."""
    with transaction(pool) as connection:
        pull = store.read_pull(connection, cast(UUID, row[1]), int(row[2]))
        if pull is None or not _allowed_now(pull, row):
            return None
        found = _refusal_of(connection, pull, _own(row))
        named = connection.execute(NODE, (row[1], int(row[2]))).fetchone()
    if found == live.DEFERRED:
        return live.DEFERRED
    if found is not None:
        return None
    node = None if named is None else named[0]
    if not isinstance(node, str):
        return live.DEFERRED  # the central reader has not read the pull request's node ID yet: it reads it again
    try:
        refused = writer.ready_scope(_pinned(pull, row))
    except WriterError as error:
        LOG.info("prflow.ready key=%s deferred=%s", row[5], error.code)
        return live.DEFERRED
    return node if refused is None else cast(policy.Written, refused)


def _claim(
    connection: Any, row: Sequence[Any], now: datetime, prepared: str | policy.Written | None
) -> tuple[str | None, policy.Pinned | None]:
    """Step 1: (`stale`, `FOREIGN` or `refused:<code>`, None) recorded at once, (`DEFERRED`, None) left for the next
    pass, (`claimed`, the write) claimed, (None, None) when another process holds or claimed it. A write is claimed only
    with the node ID step 0 resolved (`prepared`), so nothing that could still fail before the call is ever claimed."""
    org, key = cast(UUID, row[0]), str(row[5])
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (live.LOCK, key)).fetchone()
    if not locked or not locked[0] or connection.execute(live._RAN, (org, key)).fetchone() is not None:
        return None, None
    pull = store.read_pull(connection, cast(UUID, row[1]), int(row[2]))
    found: str | None
    if pull is None:
        found = "stale"
    elif pull.org_id != org:
        found = live.FOREIGN
    elif not _allowed_now(pull, row):
        found = "stale"
    else:
        found = _refusal_of(connection, pull, _own(row))
    if found is None and isinstance(prepared, policy.Written):
        found = _refused(prepared.code or prepared.outcome)  # the scope or the pull request will not change
    elif found is None and not isinstance(prepared, str):
        found = live.DEFERRED  # the row allows it now, step 0 did not resolve it: the next pass resolves it
    if found == live.DEFERRED:
        return found, None
    if found is not None or pull is None:
        connection.execute(live._RUN, (uuid7(), org, key, found or "stale", now))
        return found, None
    connection.execute(live._RUN, (uuid7(), org, key, live.CLAIMED, now))
    return live.CLAIMED, _pinned(pull, row)


def _written(writer: Any, write: policy.Pinned, node: str) -> str:
    """Step 2, outside every transaction: the outcome of the one write (`AppWriter.mark_ready`)."""
    try:
        written = writer.mark_ready(write, node)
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
        prepared = _prepared(pool, row, writer)
        if prepared == live.DEFERRED:
            return live.DEFERRED
        with transaction(pool) as connection:
            outcome, write = _claim(connection, row, now, prepared)
        if write is not None and isinstance(prepared, str):
            outcome = _written(writer, write, prepared)
            with transaction(pool) as connection:
                connection.execute(live._RUN, (uuid7(), cast(UUID, row[0]), row[5], outcome, now))
    except Exception:  # one intent's failure is logged and never stops the others; a claim is never run again
        LOG.exception("prflow.ready key=%s failed", row[5])
        outcome = "error"
    return "locked" if outcome is None else outcome


def run_pass(pool: Any, now: datetime, writer: Any) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome. Nothing while the writer is not available or cannot
    write Ready."""
    if (
        not all(callable(getattr(writer, name, None)) for name in ("ready_scope", "mark_ready"))
        or not writer.available()
    ):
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
