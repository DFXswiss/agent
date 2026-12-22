"""The ledger of GitHub's deliveries: the list compared, the missing ones redelivered (ADR-2032 S1, W3 of ADR-1937).

GitHub sends a failed delivery again only when asked, and only for three days (ADR-1937 section 2). The job
`deliveryledger.compare` (`agent_hub.deliveryledger.jobs`) runs every `PASS_SECONDS` while the switch
`github_delivery_ledger` is on, and for every webhook of `sources.of` (until open decision O-3: the webhooks of the
GitHub Apps whose key the hub holds) does one pass under the hook's lease (`store.claim` with the pass's own ID; a
second hub process skips a hook another one holds, and every later transaction of the pass first checks with
`store.hold` that it still holds it, else the pass ends with `LeaseLost` and writes nothing more). A pass sends no
request after `DEADLINE_SECONDS`; its lease lasts `LEASE_SECONDS`, longer than the deadline, one request and the pass's
last statements together:

1. **The walk.** It reads GitHub's list newest first (`listing.parse_page`), at most `WALK_PAGES` pages per pass, down
   to its floor, fixed when the walk starts: `RECENT_SECONDS` below the newest delivery the last complete walk compared
   (`compared_through`), and `SWEEP_REACH_SECONDS` below it for the first walk of each `SWEEP_SECONDS` of the hub's
   clock, so a delivery GitHub lists up to `LATE_SECONDS` after it was sent is compared (an assumption the measurement
   after the release checks, plan section 8 S1). A hook's first walk starts at the hub's newest stored delivery (or,
   with none, at the pass) less `LATE_SECONDS`: what GitHub lists below that floor is not compared. A walk that does
   not reach its floor in one pass keeps GitHub's cursor and floor and goes on in the next (`store.save_walk`); a
   cursor GitHub refuses (`cursor_refused`) starts the walk again from the top of the list, once per pass. Only a walk
   that reached its floor or the end of GitHub's list sets `compared_at` (signal 1 of the plan's section 5.1: compared
   within `COMPARED_SECONDS`).
2. **The comparison** of each page, in one transaction: an attempt whose delivery ID `hub.github_delivery_raw` holds,
   or that GitHub lists as answered `2XX` or `409`, is held; every other one is a gap (`store.reason_of`,
   `store.open_gaps`): a refusal the route keeps for its body, its headers, its owner or its size (`400`, `403`,
   `413`) is settled at once and never asked for again, so the refusals of today keep no hook unhealthy and S1 works
   before S2; a `401` (`signature`: the hook's secret is wrong) and every other answer or none (`failed`) stay open.
3. **The redeliveries.** At most `REDELIVER_PER_PASS` per pass, newest first: a `failed` gap is asked at once and again
   after `REASK_SECONDS`, at most `MAX_ASKS` times; a `signature` gap is asked only once a newer delivery of the hook
   was accepted (`accepted_at`: the secret works again), since a redelivery with a wrong secret is refused again. Only
   an ask GitHub answered counts: `202` counts one ask, `404`/`422` close the gap `expired`; any other answer counts
   nothing, and a request that got no answer or a rate limit ends the pass's asks. No ask follows a list request that
   was rate limited or held back by the App's budget. A gap whose delivery is stored after it was asked closes
   `stored`; the time from its listing to its arrival is the measure of the plan's section 8. A gap GitHub can no
   longer send (outside the three days, or `MAX_ASKS` accepted asks without arrival after `REASK_SECONDS`) closes
   `expired`.
4. **The import.** A walk that found more than `MAX_MISSING` `failed` gaps, that follows a complete walk older than
   GitHub's three days (the hub compared nothing for longer), or that saw an accepted delivery while more than
   `MAX_MISSING` `signature` gaps are open (the backlog of a wrong secret), records `import_reason` (`missing`,
   `window`) on the hook: the owner's open state is to be imported again instead (plan section 5.2), which is package
   S3's import. The `failed` gaps of that
   walk and the `signature` gaps sent before the accepted delivery close `import` and are not asked for. Until S3 the
   reader's reconciliation of ADR-1137 keeps the listed repositories current: the hook shows the reason `import` for
   `IMPORT_SECONDS`, twice the reader's slowest period, and the walk that ends after them clears the record.

**The App's budget.** The ledger is the lowest-priority user of the App's own limit: before each request it reads the
source's `budget` and sends nothing while fewer than `BUDGET_FLOOR` points are left (`throttled`); a rate limit answer
to its own request holds only the ledger's source, never the rate guard the App's token mints use.

Requests: one list request per page and one per redelivery, all with the App's JWT (the App's own limit, not the
installation's `core`), counted per call site by `agent_hub.github_calls` (`caller` `job deliveryledger.compare`,
endpoints `GET /app/hook/deliveries` and `POST /app/hook/deliveries/*/attempts`). For a hook listing `r` attempts an
hour, a pass reads `ceil(r * (PASS_SECONDS + RECENT_SECONDS) / 360 000)` pages and the sweep of each
`SWEEP_SECONDS` `ceil(r * (PASS_SECONDS + SWEEP_REACH_SECONDS) / 360 000)`: 120 an hour up to 375 attempts an hour,
240 at 4 000 (one page a pass, eleven a sweep: 108 + 12 x 11), 432 at the measured peak of 6 417 (216 + 12 x 18), at
most `WALK_PAGES` a pass (1 440 an hour) while a walk catches up; redeliveries add at most `REDELIVER_PER_PASS` a pass
(240 an hour) while gaps are due.

A list request that fails records its code on the hook (`store.failed`; `hook_missing` when the App has no webhook)
and ends the walk of the pass; the walk resumes where it stood. Every count of the pass goes to `STATS`, which the
monitoring textfile shows (`lines`, for the hooks `current_hooks` compares now). Nothing runs in an Agent API request;
every statement is the job's (`store`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from agent_hub.db.pool import transaction
from agent_hub.deliveryledger import listing, sources, store
from agent_hub.features import GITHUB_DELIVERY_LEDGER
from agent_hub.pulls.github_app import SLOW_BELOW, SLOW_RECONCILE_SECONDS, TIMEOUT_SECONDS

LOG = logging.getLogger("agent_hub.deliveryledger")
PASS_SECONDS = 30.0
"""How often each hook's list is compared (plan section 3.4: every 30 seconds per hook)."""
RECENT_SECONDS = 60
"""How far below the last walk's newest delivery each walk compares again: a delivery listed up to a minute late is
compared by the next pass."""
LATE_SECONDS = 600
"""The latest a delivery GitHub lists is still compared: ten minutes after it was sent (an assumption, unverified until
the measurement after the release, plan section 8 S1)."""
SWEEP_SECONDS = 300
"""How often a walk reaches `SWEEP_REACH_SECONDS` back: the first walk of each such slot of the hub's clock."""
SWEEP_REACH_SECONDS = LATE_SECONDS + SWEEP_SECONDS + int(PASS_SECONDS)
"""The floor of a sweep below the last walk's newest delivery: a delivery listed `LATE_SECONDS` after it was sent is
listed at most `SWEEP_SECONDS + PASS_SECONDS` before the next sweep starts, so the sweep reaches it."""
COMPARED_SECONDS = 90
"""Signal 1 of the plan's section 5.1: the list was compared within this many seconds."""
WALK_PAGES = 12
"""List pages one pass reads at most: a sweep of a hook listing 4 500 attempts an hour (12 pages of 100 in 930 + 30
seconds) ends in one pass; a longer walk goes on in the next."""
WINDOW_SECONDS = 3 * 86_400
"""GitHub redelivers a delivery of the past three days only (ADR-1937 section 2)."""
MAX_MISSING = 2000
"""Open gaps of one walk (`failed`) or of a wrong secret (`signature`) above which the owner's state is imported again
instead (plan section 5.2)."""
MAX_ASKS = 3
"""Asks GitHub accepted per gap at most; after the last one and `REASK_SECONDS` without arrival it closes `expired`."""
REDELIVER_PER_PASS = 2
"""Redeliveries one pass asks for at most (240 an hour): the smallest count that asks `MAX_ASKS` times for each of
`MAX_MISSING` gaps (6 000 asks) within half of GitHub's three days (167 an hour needed)."""
REASK_SECONDS = 120
"""How long after an accepted ask a gap whose delivery has not arrived is asked again."""
BUDGET_FLOOR = SLOW_BELOW + int(3600 / PASS_SECONDS) * (WALK_PAGES + REDELIVER_PER_PASS)
"""Points of the App's own limit below which the ledger sends nothing (2 680): the level at which the hub's other users
of the App slow down (`SLOW_BELOW`, ADR-1137 section 3) plus the ledger's most requests in an hour (120 passes of
`WALK_PAGES + REDELIVER_PER_PASS`), so the ledger alone never brings them there within the hour of one reading."""
REQUEST_SECONDS = 4 * int(TIMEOUT_SECONDS)
"""The longest one request of a source lasts: the clients' timeout of 20 seconds for each of connect, write, read and
the pool (the reader App's client takes 10)."""
DEADLINE_SECONDS = int(2 * PASS_SECONDS)
"""A pass sends no request and starts no closing statement after this many seconds from its claim."""
SLACK_SECONDS = 40
"""The pass's statements after the deadline (each within 100 ms, at most a few) and a pause of the process."""
LEASE_SECONDS = DEADLINE_SECONDS + REQUEST_SECONDS + SLACK_SECONDS
"""How long a pass holds its hook (180 s): its last request starts before the deadline and ends within
`REQUEST_SECONDS`, its last statements within `SLACK_SECONDS`."""
IMPORT_SECONDS = 2 * SLOW_RECONCILE_SECONDS
"""How long the hook shows the reason `import` after a walk asked for one (600 s): until S3 the reader reconciles every
repository within `SLOW_RECONCILE_SECONDS`, also while slowed (ADR-1137), twice for margin."""
THROTTLED = ("rate_limited", "throttled")
"""Outcomes of a list request after which the pass asks for no redelivery."""
MAX_STATS_HOOKS = 50
"""Hooks `STATS` keeps counts for at most (`store.MAX_HOOKS`); another one counts under `OTHER`."""
OTHER = "(other)"


@dataclass
class Stats:
    """The counts of the hub process since its start, by hook (module docstring); safe for the hub's threads."""

    opened: dict[tuple[str, str], int] = field(default_factory=dict)
    closed: dict[tuple[str, str], int] = field(default_factory=dict)
    asked: dict[tuple[str, str], int] = field(default_factory=dict)
    listed: dict[tuple[str, str], int] = field(default_factory=dict)
    redelivery_sum: dict[str, float] = field(default_factory=dict)
    redelivery_count: dict[str, int] = field(default_factory=dict)
    redelivery_longest: dict[str, float] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _hook(self, hook: str) -> str:
        known = {key[0] for key in (*self.opened, *self.closed, *self.asked, *self.listed)} | set(self.redelivery_count)
        return hook if hook in known or len(known) < MAX_STATS_HOOKS else OTHER

    def add(self, table: str, hook: str, label: str, count: int = 1) -> None:
        """Add `count` to the counter `table` (`opened` by reason, `closed` by how, `asked` by outcome, `listed` by
        outcome) of `hook`."""
        if count <= 0:
            return
        with self.lock:
            counts: dict[tuple[str, str], int] = getattr(self, table)
            key = (self._hook(hook), label)
            counts[key] = counts.get(key, 0) + count

    def arrived(self, hook: str, seconds: float) -> None:
        """A redelivered delivery arrived `seconds` after the hub first listed it."""
        with self.lock:
            key = self._hook(hook)
            value = max(seconds, 0.0)
            self.redelivery_sum[key] = self.redelivery_sum.get(key, 0.0) + value
            self.redelivery_count[key] = self.redelivery_count.get(key, 0) + 1
            self.redelivery_longest[key] = max(self.redelivery_longest.get(key, 0.0), value)

    def lines(self) -> list[str]:
        """The counts in the Prometheus text format (08-monitoring.md section 1)."""
        with self.lock:
            tables = {
                "opened": (sorted(self.opened.items()), "reason"),
                "closed": (sorted(self.closed.items()), "closed_by"),
                "asked": (sorted(self.asked.items()), "outcome"),
                "listed": (sorted(self.listed.items()), "outcome"),
            }
            seconds: tuple[tuple[str, str, list[tuple[str, float]]], ...] = (
                ("sum", "counter", sorted(self.redelivery_sum.items())),
                ("count", "counter", [(hook, float(n)) for hook, n in sorted(self.redelivery_count.items())]),
                ("max", "gauge", sorted(self.redelivery_longest.items())),
            )
        found: list[str] = []
        for table, (items, label) in tables.items():
            name, text = _NAMES[table]
            found += [f"# HELP {name} {text}", f"# TYPE {name} counter"]
            found += [f'{name}{{hook="{hook}",{label}="{value}"}} {count}' for (hook, value), count in items]
        for suffix, kind, values in seconds:
            name = f"{REDELIVERY_NAME}_{suffix}"
            found += [f"# HELP {name} {_REDELIVERY_TEXT} ({suffix}).", f"# TYPE {name} {kind}"]
            found += [f'{name}{{hook="{hook}"}} {value:g}' for hook, value in values]
        return found


_NAMES = {
    "opened": ("agent_hub_github_delivery_gaps_total", "Listed GitHub deliveries the hub did not hold, by reason."),
    "closed": ("agent_hub_github_delivery_gaps_closed_total", "Closed delivery gaps, by how they closed."),
    "asked": ("agent_hub_github_redeliveries_total", "Redeliveries the hub asked GitHub for, by GitHub's answer."),
    "listed": ("agent_hub_github_delivery_lists_total", "Requests for a webhook's list of deliveries, by outcome."),
}
REDELIVERY_NAME = "agent_hub_github_redelivery_seconds"
_REDELIVERY_TEXT = "Seconds from the hub's first listing of a missing delivery to its stored redelivery"
STATS = Stats()
"""The counts of the hub process (`Stats`)."""


class LeaseLost(Exception):
    """The pass no longer holds its hook's lease (module docstring)."""


@dataclass
class _Pass:
    """One pass of one hook: its lease, its clock and its deadline."""

    pool: Any
    source: listing.Source
    holder: UUID
    started: datetime
    now_of: Callable[[], datetime]

    @property
    def hook(self) -> str:
        return self.source.hook

    def late(self) -> bool:
        """Whether the pass's deadline has passed (`DEADLINE_SECONDS`)."""
        return self.now_of() - self.started >= timedelta(seconds=DEADLINE_SECONDS)

    def starved(self) -> bool:
        """Whether the App's budget is below `BUDGET_FLOOR` (module docstring)."""
        left = self.source.budget(self.now_of().timestamp())
        return left is not None and left < BUDGET_FLOOR

    @contextmanager
    def write(self) -> Iterator[Any]:
        """A transaction of the pass, which holds the hook's lease first (`store.hold`)."""
        with transaction(self.pool) as connection:
            if not store.hold(connection, self.hook, self.holder, self.now_of()):
                raise LeaseLost(self.hook)
            yield connection


@dataclass
class _Walk:
    """The walk of one pass (module docstring, step 1)."""

    cursor: str | None
    top_at: datetime | None
    started_at: datetime
    missing: int
    floor: datetime | None
    accepted_at: datetime | None = None
    signature: int = 0


def _accepted(attempts: tuple[listing.Attempt, ...]) -> datetime | None:
    return max((a.delivered_at for a in attempts if 200 <= a.status_code <= 299), default=None)


def _later(first: datetime | None, second: datetime | None) -> datetime | None:
    return second if first is None else first if second is None else max(first, second)


def compare_page(connection: Any, hook: str, attempts: tuple[listing.Attempt, ...], now: datetime) -> list[str]:
    """Step 2 of the module docstring for one page: the reasons of the gaps it opened."""
    held = set(store.stored_of(connection, [a.delivery_id for a in attempts]))
    held |= {a.delivery_id for a in attempts if store.reason_of(a.status_code) is None}
    gaps: dict[str, tuple[listing.Attempt, str]] = {}
    for attempt in attempts:  # newest first: a delivery keeps its newest attempt, the one a redelivery names
        reason = store.reason_of(attempt.status_code)
        if reason is not None and attempt.delivery_id not in held and attempt.delivery_id not in gaps:
            gaps[attempt.delivery_id] = (attempt, reason)
    opened = store.open_gaps(connection, hook, gaps.values(), now)
    store.count_open(connection, hook, opened, (), now)
    return opened


def _slot(at: datetime) -> int:
    return int(at.timestamp() // SWEEP_SECONDS)


def floor_of(claimed: store.Claimed, newest: datetime | None, now: datetime) -> datetime:
    """The floor of a walk that starts at `now` (module docstring, step 1); `newest` is the hub's newest stored
    delivery, read for a hook's first walk only."""
    if claimed.compared_through is None:
        return (now if newest is None else newest) - timedelta(seconds=LATE_SECONDS)
    sweep = claimed.compared_at is None or _slot(claimed.compared_at) != _slot(now)
    return claimed.compared_through - timedelta(seconds=SWEEP_REACH_SECONDS if sweep else RECENT_SECONDS)


def _start(run: _Pass, claimed: store.Claimed) -> _Walk:
    if claimed.walk_started_at is not None and claimed.walk_cursor is not None:
        return _Walk(
            claimed.walk_cursor, claimed.walk_top_at, claimed.walk_started_at, claimed.walk_missing, claimed.walk_floor
        )
    now = run.now_of()
    newest = None
    if claimed.compared_through is None:
        with transaction(run.pool) as connection:
            newest = store.newest_delivery(connection)
    return _Walk(None, None, now, 0, floor_of(claimed, newest, now))


def _failed(run: _Pass, code: str) -> str:
    STATS.add("listed", run.hook, code)
    with run.write() as connection:
        store.failed(connection, run.hook, code, run.now_of())
    LOG.warning("deliveryledger.compare hook=%s list failed (%s)", run.hook, code)
    return code


def _walk(run: _Pass, claimed: store.Claimed) -> tuple[str | None, datetime | None]:
    """Step 1 and 2 of the module docstring for one pass, the import of step 4 at the walk's end: the code of a failed
    list request (None when none failed) and the newest accepted delivery the hook's row and the walk know."""
    walk = _start(run, claimed)
    window = run.now_of() - timedelta(seconds=WINDOW_SECONDS)
    restarted = False
    pages = 0
    while pages < WALK_PAGES and not run.late():
        if run.starved():
            return _failed(run, "throttled"), _later(claimed.accepted_at, walk.accepted_at)
        try:
            status, body, link = run.source.page(walk.cursor)
            page = listing.parse_page(status, body, link)
        except listing.Failed as failure:
            if failure.code == "cursor_refused" and walk.cursor is not None and not restarted:
                STATS.add("listed", run.hook, failure.code)
                LOG.warning("deliveryledger.compare hook=%s cursor refused, walk restarted", run.hook)
                walk.cursor, walk.top_at, restarted = None, None, True
                continue
            return _failed(run, failure.code), _later(claimed.accepted_at, walk.accepted_at)
        pages += 1
        STATS.add("listed", run.hook, "ok")
        if walk.top_at is None and page.attempts:
            walk.top_at = page.attempts[0].delivered_at
        relevant = tuple(
            a
            for a in page.attempts
            if a.delivered_at >= window and (walk.floor is None or a.delivered_at >= walk.floor)
        )
        walk.accepted_at = _later(walk.accepted_at, _accepted(page.attempts))
        with run.write() as connection:
            opened = compare_page(connection, run.hook, relevant, run.now_of())
        for reason in opened:
            STATS.add("opened", run.hook, reason)
        walk.missing += opened.count("failed")
        walk.signature += opened.count("signature")
        walk.cursor = page.next_cursor
        if len(relevant) < len(page.attempts) or walk.cursor is None:
            _end(run, claimed, walk, window=window)
            return None, _later(claimed.accepted_at, walk.accepted_at)
    if walk.cursor is not None:
        with run.write() as connection:
            store.save_walk(
                connection,
                run.hook,
                cursor=walk.cursor,
                top_at=walk.top_at,
                started_at=walk.started_at,
                missing=walk.missing,
                floor=walk.floor,
                accepted_at=walk.accepted_at,
                now=run.now_of(),
            )
    return None, _later(claimed.accepted_at, walk.accepted_at)


def _drain(run: _Pass, how: str, step: Callable[[Any], list[str]], now: datetime) -> None:
    """Repeat a closing statement of `store` while it closed `store.BATCH` gaps (each in its own transaction) and the
    pass's deadline has not passed; the rest closes in the next pass."""
    while True:
        with run.write() as connection:
            closed = step(connection)
            store.count_open(connection, run.hook, (), closed, now)
        STATS.add("closed", run.hook, how, len(closed))
        if len(closed) < store.BATCH or run.late():
            return


def _end(run: _Pass, claimed: store.Claimed, walk: _Walk, *, window: datetime) -> None:
    """The end of a walk (step 1) with the import it asks for (step 4)."""
    reason = None
    backlog = walk.accepted_at is not None and claimed.open_signature + walk.signature > MAX_MISSING
    if walk.missing > MAX_MISSING or backlog:
        reason = "missing"
    elif claimed.compared_at is not None and claimed.compared_at < window:
        reason = "window"
    now = run.now_of()
    with run.write() as connection:
        store.end_walk(
            connection,
            run.hook,
            through_at=walk.top_at,
            accepted_at=walk.accepted_at,
            import_reason=reason,
            consumed=now - timedelta(seconds=IMPORT_SECONDS),
            now=now,
        )
    if reason is None:
        return
    LOG.warning("deliveryledger.compare hook=%s import needed (%s, %d missing)", run.hook, reason, walk.missing)
    hook, since = run.hook, walk.started_at
    _drain(run, "import", lambda connection: store.close_for_import(connection, hook, since, now), now)
    if backlog and walk.accepted_at is not None:
        accepted = walk.accepted_at
        _drain(run, "import", lambda c: store.close_signature_for_import(c, hook, accepted, now), now)


def _close(run: _Pass) -> None:
    """Close what arrived and what cannot arrive any more (step 3)."""
    hook, now = run.hook, run.now_of()
    with run.write() as connection:
        arrived = store.close_stored(connection, hook, now)
        store.count_open(connection, hook, (), [reason for reason, _, _ in arrived], now)
    STATS.add("closed", hook, "stored", len(arrived))
    for _reason, listed_at, received_at in arrived:
        STATS.arrived(hook, (received_at - listed_at).total_seconds())
    window = now - timedelta(seconds=WINDOW_SECONDS)
    reask = now - timedelta(seconds=REASK_SECONDS)
    for reason in store.OPEN_REASONS:
        _drain(run, "expired", partial(store.close_expired, hook=hook, reason=reason, window=window, now=now), now)
    _drain(run, "expired", lambda connection: store.close_exhausted(connection, hook, MAX_ASKS, reask, now), now)


def _ask(run: _Pass, accepted: datetime | None) -> None:
    """Ask the due redeliveries (step 3)."""
    hook, now = run.hook, run.now_of()
    window = now - timedelta(seconds=WINDOW_SECONDS)
    reask = now - timedelta(seconds=REASK_SECONDS)
    with transaction(run.pool) as connection:
        found = store.due(
            connection,
            hook,
            "failed",
            before=now,
            window=window,
            max_asks=MAX_ASKS,
            reask=reask,
            limit=REDELIVER_PER_PASS,
        )
        if accepted is not None and len(found) < REDELIVER_PER_PASS:
            found += store.due(
                connection,
                hook,
                "signature",
                before=accepted,
                window=window,
                max_asks=MAX_ASKS,
                reask=reask,
                limit=REDELIVER_PER_PASS - len(found),
            )
    for gap in found:
        if run.late():
            return
        if run.starved():
            STATS.add("asked", hook, "throttled")
            return
        try:
            outcome = listing.asked(run.source.redeliver(gap.attempt_id))
        except listing.Failed as failure:
            STATS.add("asked", hook, failure.code)
            return
        STATS.add("asked", hook, outcome)
        if outcome == "failed":
            continue
        with run.write() as connection:
            if outcome == "gone":
                closed = store.close_gone(connection, hook, gap.delivery_id, run.now_of())
                store.count_open(connection, hook, (), closed, run.now_of())
                STATS.add("closed", hook, "expired", len(closed))
            else:
                store.asked_one(connection, hook, gap.delivery_id, run.now_of())


def pass_hook(pool: Any, source: listing.Source, now_of: Callable[[], datetime]) -> bool:
    """One pass of one hook (module docstring); False when another pass holds its lease."""
    holder, started = uuid4(), now_of()
    with transaction(pool) as connection:
        claimed = store.claim(
            connection,
            source.hook,
            source.kind,
            holder=holder,
            until=started + timedelta(seconds=LEASE_SECONDS),
            now=started,
        )
    if claimed is None:
        return False
    run = _Pass(pool, source, holder, started, now_of)
    try:
        code, accepted = _walk(run, claimed)
        _close(run)
        if code not in THROTTLED:
            _ask(run, accepted)
    except LeaseLost:
        LOG.warning("deliveryledger.compare hook=%s lease lost, pass ended", source.hook)
    finally:
        with transaction(pool) as connection:
            store.release(connection, source.hook, holder, now_of())
    return True


def reasons_of(item: store.Health, now: datetime) -> list[str]:
    """Why a hook is not healthy, empty when it is: its list was not compared within `COMPARED_SECONDS`
    (`not_compared`), a list request failed since the last answered one (`list_failed`), `failed` gaps are open
    (`missing`), `signature` gaps are open (`signature`: the hook's secret is wrong), a walk asked for an import within
    `IMPORT_SECONDS` (`import`)."""
    found = []
    if item.compared_at is None or now - item.compared_at > timedelta(seconds=COMPARED_SECONDS):
        found.append("not_compared")
    if item.error_at is not None and (item.listed_at is None or item.error_at > item.listed_at):
        found.append("list_failed")
    if item.open_failed > 0:
        found.append("missing")
    if item.open_signature > 0:
        found.append("signature")
    if item.import_at is not None and now - item.import_at < timedelta(seconds=IMPORT_SECONDS):
        found.append("import")
    return found


REASONS = ("not_compared", "list_failed", "missing", "signature", "import")
"""Every reason of `reasons_of`."""
UNHEALTHY_NAME = "agent_hub_github_hook_unhealthy"
AGE_NAME = "agent_hub_github_hook_compared_age_seconds"
OPEN_NAME = "agent_hub_github_hook_open_gaps"


def current_hooks(config: Any) -> frozenset[str]:
    """The hooks the job compares now: none while the switch is off, else every hook of `sources.of`."""
    if not config.features.enabled(GITHUB_DELIVERY_LEDGER):
        return frozenset()
    return frozenset(source.hook for source in sources.of(config))


def lines(connection: Any, now: datetime, hooks: frozenset[str]) -> list[str]:
    """What the monitoring textfile shows of the ledger: per hook of `hooks` (`current_hooks`; a hook's row of an
    earlier source or of a switch turned off shows nothing) whether it is unhealthy for each reason of `REASONS` (1 or
    0), the seconds since its list was compared and its open gaps by reason (`store.health`, one statement, read only
    with a current hook), and the counts of `STATS`."""
    found = [
        f"# HELP {UNHEALTHY_NAME} 1 while a compared GitHub webhook is not healthy for the reason (ADR-2032 S1).",
        f"# TYPE {UNHEALTHY_NAME} gauge",
    ]
    rows = [item for item in store.health(connection) if item.hook in hooks] if hooks else []
    for item in rows:
        reasons = reasons_of(item, now)
        found += [f'{UNHEALTHY_NAME}{{hook="{item.hook}",reason="{r}"}} {int(r in reasons)}' for r in REASONS]
    found += [
        f"# HELP {AGE_NAME} Seconds since the webhook's list of deliveries was compared.",
        f"# TYPE {AGE_NAME} gauge",
    ]
    found += [
        f'{AGE_NAME}{{hook="{item.hook}"}} {max(int((now - item.compared_at).total_seconds()), 0)}'
        for item in rows
        if item.compared_at is not None
    ]
    found += [
        f"# HELP {OPEN_NAME} Open gaps of the webhook's list of deliveries, by reason.",
        f"# TYPE {OPEN_NAME} gauge",
    ]
    for item in rows:
        found += [
            f'{OPEN_NAME}{{hook="{item.hook}",reason="failed"}} {item.open_failed}',
            f'{OPEN_NAME}{{hook="{item.hook}",reason="signature"}} {item.open_signature}',
        ]
    return [*found, *STATS.lines()]


def run_job(context: Any) -> None:
    """The job `deliveryledger.compare`: one pass of every hook while the switch is on."""
    if not context.config.features.enabled(GITHUB_DELIVERY_LEDGER):
        return
    for source in sources.of(context.config):
        pass_hook(context.pool, source, context.clock)
