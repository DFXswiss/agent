"""The course of the summary in pages (ADR-2469; the paging of ADR-2200, applied to the course alone).

`GET /v1/me/subscriptions/summary` with a span reads the prepared rows (`stepcourse`) of at most `PAGE` subscriptions
per request, not of every one: a cold server needs a random read per subscription (the key of the step rows before,
their packed row since ADR-3046), and one read for 200 shared subscriptions took 120 to 189 ms cold
(docs/platform/hub-call-inventory/F-PR2469.md). Every other part of the answer is computed whole in every request.

The hub computes every figure of the course itself, also across pages (owner rule 2026-12-04: the page and the agent
tool compute none): a pass of the course is kept in the hub's process (`Pass`), and each page adds the figures of its
subscriptions to the sums of the pass (`stepcourse.Sums`), so every answer's `history` is the course of the
subscriptions of the pages so far and the last page's is the course of all of them - the same mean, summed in the
same order of the rows, as one answer computes it:

- The pass fixes, at its first page, the subscriptions the course counts in the order of the rows (`identity`: key,
  source, category, provider and the key of the name of every row that verifies), the lines, the span (one asked
  for without `until` ends at the first page's time, for the pages after it too), the hub's now the grid is
  evaluated at (`stepcourse.grid`) and with it the span the tables hold for the one asked for (`stepcourse.held`);
  a page reads the next `PAGE` of those rows.
- `history_page` of the answer names how far the pass is: `next` (the cursor of the next page, null after the last),
  `counted` (the subscriptions of the pages so far), `total`, `restarted` and `prepared` (false while the backfill of
  the samples kept before the prepared rows runs: a step may still miss its value). While `next` is set or `prepared`
  is false the course is not complete, and the clients say so (they never show it as complete).
- A cursor is the pass's random ID and the position its next page starts at. A page asked for with a cursor the hub
  does not keep (another caller's, an evicted or expired pass, a hub that restarted), at another position than the
  pass's next one (a page asked for twice), for another span, variant or names, or while the rows the course counts
  changed (a subscription added, removed, no longer verified, or of another category) starts a new pass and answers
  its first page with `restarted` true: the client reads from there on, and no subscription is counted twice or left
  out.
- At most `PASSES` passes are kept, each `KEPT_SECONDS` after its last page; the last page drops its pass.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.subscriptions import stepcourse

PAGE = 10
"""The subscriptions of one page, set by the cold measurement at the hub (docs/platform/hub-call-inventory/F-PR2469.md,
ADR-2469): of 10, 20 and 40 a page, 10 gave the lowest cold median and 99th percentile of a page request of 200 shared
subscriptions over 90 days, and its read of the course stayed at or below 47 ms cold, against up to 66 ms for 20 and
91 ms for 40; the rest of a request is the part every request reads, the same for every size."""
PASSES = 64
"""The passes the hub keeps at once; a further one evicts the one used longest ago."""
KEPT_SECONDS = 300.0
"""How long a pass is kept after its last page."""
CURSOR_RE = re.compile(r"^([A-Za-z0-9_-]{22})\.(0|[1-9][0-9]{0,6})$")

Identity = tuple[tuple[str, str, str, str, str | None], ...]
monotonic = time.monotonic
"""The clock of the expiry (a test sets its own)."""


@dataclass
class Pass:
    """One course in pages (module docstring)."""

    id: str
    user: UUID
    asked: tuple[Any, ...]
    identity: Identity
    lines: list[tuple[str, str]]
    span: Any
    """The span of the first page (`history.Query`), which every page reads."""
    now: datetime
    position: int
    used: float
    sums: stepcourse.Sums | None = None
    prepared: bool = True
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(frozen=True)
class Page:
    """The rows of one page of a pass (`rows`, from `start`), and whether the request started the pass again."""

    run: Pass
    start: int
    rows: list[Any]
    restarted: bool

    @property
    def end(self) -> int:
        return self.start + len(self.rows)


_LOCK = threading.Lock()
_PASSES: OrderedDict[str, Pass] = OrderedDict()


def cursor_of(value: str | None) -> tuple[str, int] | None:
    """The pass and position of a cursor; `400 request_invalid` with the pointer `/cursor` for a malformed one."""
    if value is None:
        return None
    found = CURSOR_RE.fullmatch(value)
    if found is None:
        raise HubError("request_invalid", detail={"pointers": ["/cursor"]})
    return found.group(1), int(found.group(2))


def identity_of(rows: Sequence[Any]) -> Identity:
    """What the course counts of `rows` (rows that verify), in their order (module docstring)."""
    return tuple((row.key, row.source, row.category, row.provider, row.name) for row in rows)


def _asked(span: Any, open_end: bool, variants: tuple[bool, ...], names: dict[str, str]) -> tuple[Any, ...]:
    """What a page and the pass it continues must agree on. The end of a span asked for without `until` moves with the
    clock, so only that it was asked for so counts."""
    return (span.since, None if open_end else span.until, span.step, variants, tuple(sorted(names.items())))


def end_of(cursor: tuple[str, int] | None, since: datetime | None, step: str | None) -> datetime | None:
    """The end of the span of a cursor's pass that was asked for from `since` in steps of `step` without `until` (None:
    no such pass is kept, so a page that asks for another span ends now, as the first page of its own pass). A page
    without `until` is checked against it (`summary.checked`), not against the clock, which moved on since the first
    page: a span as long as the hub allows would be too long by that time. When the page starts the pass again
    (`select`), the new pass keeps this end as well."""
    if cursor is None:
        return None
    clock = monotonic()
    with _LOCK:
        run = _PASSES.get(cursor[0])
        if run is None or clock - run.used > KEPT_SECONDS or (*run.asked[:2], str(run.asked[2])) != (since, None, step):
            return None
        end: datetime = run.span.until
        return end


def _drop_old(now: float) -> None:
    for key in [key for key, run in _PASSES.items() if now - run.used > KEPT_SECONDS]:
        del _PASSES[key]


def select(
    user: UUID,
    cursor: tuple[str, int] | None,
    *,
    span: Any,
    open_end: bool,
    variants: tuple[bool, ...],
    names: dict[str, str],
    countable: Sequence[Any],
    lines: list[tuple[str, str]],
    now: datetime,
) -> Page:
    """The page a request reads (module docstring): the next one of the cursor's pass, else the first of a new pass.
    The pass moves on to the page's end at once, so the same cursor asked again starts a new pass."""
    asked, identity, clock = _asked(span, open_end, variants, names), identity_of(countable), monotonic()
    with _LOCK:
        _drop_old(clock)
        run = None if cursor is None else _PASSES.get(cursor[0])
        if (
            run is not None
            and cursor is not None
            and run.user == user
            and run.asked == asked
            and run.identity == identity
            and run.position == cursor[1]
        ):
            start = run.position
            _PASSES.move_to_end(run.id)
        else:
            if run is not None:
                del _PASSES[run.id]
            run = Pass(secrets.token_urlsafe(16), user, asked, identity, list(lines), span, now, 0, clock)
            _PASSES[run.id] = run
            while len(_PASSES) > PASSES:
                _PASSES.popitem(last=False)
            start = 0
        run.used = clock
        rows = list(countable[start : start + PAGE])
        run.position = start + len(rows)
        if run.position >= len(identity):
            _PASSES.pop(run.id, None)
    return Page(run, start, rows, cursor is not None and start == 0)


def charts(page: Page, found: stepcourse.Read) -> dict[bool, dict[str, Any]]:
    """The course of the pages of the pass so far, the page's rows added (`stepcourse.Sums.add`)."""
    run = page.run
    with run.lock:
        if run.sums is None:
            run.sums = stepcourse.Sums.of(found.grid, run.lines, run.asked[3])
        run.sums.add(found, page.rows)
        run.prepared = run.prepared and found.prepared
        return run.sums.charts(found.grid, found.span)


def answer(page: Page) -> dict[str, Any]:
    """`history_page` of the answer (module docstring), after `charts` added the page."""
    total = len(page.run.identity)
    return {
        "next": f"{page.run.id}.{page.end}" if page.end < total else None,
        "counted": page.end,
        "total": total,
        "restarted": page.restarted,
        "prepared": page.run.prepared,
    }
