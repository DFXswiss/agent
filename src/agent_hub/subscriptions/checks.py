"""The signature checks a request found missing, made right after its answer (ADR-1882, "Built: a limit per program"
point 7, amended by PR-3381).

`GET /v1/orgs/{org}/subscriptions`, `GET /v1/me/attention/summary` and `GET /v1/me/subscriptions/usage/hours` check no
signature in their request: they say which records have no kept check, or how many (`unchecked`,
`agent_hub.subscriptions.verdict`), and hand them over here once the answer is sent (`answered`, `later`). One
background thread makes the checks at once (`verdict.check`: small pages, each in its own transaction, with a pause
between them, so they do not hold up the requests beside them), and the next read finds them kept. The thread works on
one hand-over per owner - a person or an organization - at a time: a read that comes while it does hands over nothing,
and what is still missing afterwards the next read hands over again. That also repeats a check that failed: its records
stay unchecked until it is made. Only IDs wait here, never a record. `wait` lets tests drain the thread, as in
`agent_hub.invites.signals`."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.subscriptions import verdict

_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="subscriptions-check")
_pending: list[Future[None]] = []
_open: set[UUID] = set()
"""The owners whose checks are handed over and not ended yet."""
_OPEN_LOCK = threading.Lock()


def make(context: Any, owner: UUID, records: Sequence[UUID]) -> None:
    """Make the checks of these records of the owner (module docstring), on the background thread."""
    try:
        if not context.pool.closed:
            verdict.check(lambda: transaction(context.pool), context.config.platform_root_key, owner, records)
    finally:
        with _OPEN_LOCK:
            _open.discard(owner)


def later(context: Any, owner: UUID, records: Sequence[UUID]) -> None:
    """Hand the records over whose check is missing; it never blocks the caller, a request's event loop. A hand-over the
    thread does not take is logged like a check that failed and gives the owner free again: its records stay unchecked,
    and the next read hands them over anew."""
    with _OPEN_LOCK:
        if not records or owner in _open:
            return
        _open.add(owner)
    _pending[:] = [future for future in _pending if not future.done()]  # keep only the running ones
    try:
        # the thread carries no context: its statements count under `signal subscriptions` (agent_hub.http.timing)
        _pending.append(_worker.submit(timing.owned("signal", "subscriptions", make), context, owner, records))
    except Exception as error:  # `make` never runs, so it does not give the owner free
        with _OPEN_LOCK:
            _open.discard(owner)
        verdict.LOG.warning("%s hand_over_failed owner=%s error=%s", verdict.CHECK_NAME, owner, type(error).__name__)


async def answered(context: Any, missing: Mapping[UUID, Sequence[UUID]]) -> None:
    """`later` for the records of each owner, as the task of the response, which runs once its last byte was handed to
    the server: started before, the thread would share the interpreter with the rest of the same request, the record of
    its read included."""
    for owner, records in missing.items():
        later(context, owner, records)


def wait() -> None:
    """Wait until every check handed over has been made."""
    while _pending:
        _pending.pop(0).result()
