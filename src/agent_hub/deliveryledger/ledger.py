"""The ledger of GitHub's deliveries: the list compared, the missing ones redelivered (ADR-2032 S1, W3 of ADR-1937).

GitHub sends a failed delivery again only when asked, and only for three days (ADR-1937 section 2). The job
`deliveryledger.compare` (`agent_hub.deliveryledger.jobs`) runs every `PASS_SECONDS` while the switch
`github_delivery_ledger` is on, and for every webhook of `sources.of` (until open decision O-3: the webhooks of the
GitHub Apps whose key the hub holds) does one pass under the hook's lease (`store.claim`; a second hub process skips
a hook another one holds):

1. **The walk.** It reads GitHub's list newest first (`listing.parse_page`), at most `WALK_PAGES` pages per pass, down
   to the newest delivery the last complete walk compared (`through_at`) less `LATE_SECONDS`, because GitHub can list a
   delivery minutes after it was sent: the attempts of that margin are compared again in each pass, which changes
   nothing for those compared already. A walk that does not reach its floor in one pass keeps GitHub's cursor and
   goes on in the next (`store.save_walk`); the first walk of a hook and a walk after a stop of the hub go back as far
   as GitHub's three days (`WINDOW_SECONDS`). Only a walk that reached its floor or the end of GitHub's list sets
   `compared_at` (signal 1 of the plan's section 5.1: compared within `COMPARED_SECONDS`).
2. **The comparison** of each page, in one transaction: an attempt whose delivery ID `hub.github_delivery_raw` holds,
   or that GitHub lists as answered `2XX` or `409`, is held; every other one is a gap (`store.reason_of`,
   `store.open_gaps`): a refusal the route keeps for its body, its headers, its owner or its size (`400`, `403`,
   `413`) is settled at once and never asked for again, so the refusals of today keep no hook unhealthy and S1 works
   before S2; a `401` (`signature`: the hook's secret is wrong) and every other answer or none (`failed`) stay open.
3. **The redeliveries.** At most `REDELIVER_PER_PASS` per pass, newest first: a `failed` gap is asked at once and again
   after `REASK_SECONDS`, at most `MAX_ASKS` times; a `signature` gap is asked only once a newer delivery of the hook
   was accepted (`accepted_at`: the secret works again), since a redelivery with a wrong secret is refused again. A gap
   whose delivery is stored after it was asked closes `stored`; the time from its listing to its arrival is the
   measure of the plan's section 8. A gap GitHub can no longer send (outside the three days, `422`/`404` to the ask,
   or `MAX_ASKS` asks without arrival after `REASK_SECONDS`) closes `expired`.
4. **The import.** A walk that found more than `MAX_MISSING` `failed` gaps, or whose floor is older than GitHub's
   three days (the hub was down for longer), records `import_reason` (`missing`, `window`) on the hook: the owner's
   open state is to be imported again instead (plan section 5.2), which is package S3's import. Its `failed` gaps of
   that walk close `import` and are not asked for.

Requests: one list request per page and one per redelivery, all with the App's JWT (the App's own limit, not the
installation's `core`), counted per call site by `agent_hub.github_calls` (`caller` `job deliveryledger.compare`,
endpoints `GET /app/hook/deliveries` and `POST /app/hook/deliveries/*/attempts`). A pass reads `ceil(n / 100)` pages
for the `n` attempts GitHub lists in `PASS_SECONDS + LATE_SECONDS`: one page (120 an hour) while a hook lists at most
100 attempts in 90 seconds (4 000 an hour), two (240 an hour) up to 8 000 an hour, and at most `WALK_PAGES` (600 an
hour) while a walk catches up; redeliveries add at most `REDELIVER_PER_PASS` per pass (1 200 an hour) while gaps are
due.

A list request that fails records its code on the hook (`store.failed`; `hook_missing` when the App has no webhook)
and ends the pass; the walk resumes where it stood. Every count of the pass goes to `STATS`, which the monitoring
textfile shows (`lines`). Nothing runs in an Agent API request; every statement is the job's (`store`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.deliveryledger import listing, sources, store
from agent_hub.features import GITHUB_DELIVERY_LEDGER

LOG = logging.getLogger("agent_hub.deliveryledger")
PASS_SECONDS = 30.0
"""How often each hook's list is compared (plan section 3.4: every 30 seconds per hook)."""
LATE_SECONDS = 60
"""How far below the last walk's newest delivery a walk compares again: GitHub may list a delivery late."""
COMPARED_SECONDS = 90
"""Signal 1 of the plan's section 5.1: the list was compared within this many seconds."""
WALK_PAGES = 5
"""List pages one pass reads at most; a longer walk goes on in the next pass."""
WINDOW_SECONDS = 3 * 86_400
"""GitHub redelivers a delivery of the past three days only (ADR-1937 section 2)."""
MAX_MISSING = 2000
"""`failed` gaps of one walk above which the owner's state is imported again instead (plan section 5.2)."""
REDELIVER_PER_PASS = 10
"""Redeliveries one pass asks for at most."""
REASK_SECONDS = 120
"""How long after an ask a gap whose delivery has not arrived is asked again."""
MAX_ASKS = 3
"""Asks per gap at most; after the last one and `REASK_SECONDS` without arrival it closes `expired`."""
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


@dataclass
class _Walk:
    """The walk of one pass (module docstring, step 1)."""

    cursor: str | None
    top_at: datetime | None
    started_at: datetime
    missing: int
    accepted_at: datetime | None = None
    floor: datetime | None = None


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


def _walk(pool: Any, source: listing.Source, claimed: store.Claimed, now_of: Callable[[], datetime]) -> None:
    """Step 1 and 2 of the module docstring for one pass; the import of step 4 at the walk's end."""
    now = now_of()
    hook = source.hook
    if claimed.walk_started_at is not None and claimed.walk_cursor is not None:
        walk = _Walk(claimed.walk_cursor, claimed.walk_top_at, claimed.walk_started_at, claimed.walk_missing)
    else:
        walk = _Walk(None, None, now, 0)
    walk.floor = None if claimed.through_at is None else claimed.through_at - timedelta(seconds=LATE_SECONDS)
    window = now - timedelta(seconds=WINDOW_SECONDS)
    for _ in range(WALK_PAGES):
        try:
            status, body, link = source.page(walk.cursor)
            page = listing.parse_page(status, body, link)
        except listing.Failed as failure:
            STATS.add("listed", hook, failure.code)
            with transaction(pool) as connection:
                store.failed(connection, hook, failure.code, now_of())
            LOG.warning("deliveryledger.compare hook=%s list failed (%s)", hook, failure.code)
            return
        STATS.add("listed", hook, "ok")
        if walk.top_at is None and page.attempts:
            walk.top_at = page.attempts[0].delivered_at
        relevant = tuple(
            a
            for a in page.attempts
            if a.delivered_at >= window and (walk.floor is None or a.delivered_at >= walk.floor)
        )
        walk.accepted_at = _later(walk.accepted_at, _accepted(page.attempts))
        with transaction(pool) as connection:
            opened = compare_page(connection, hook, relevant, now_of())
        for reason in opened:
            STATS.add("opened", hook, reason)
        walk.missing += opened.count("failed")
        walk.cursor = page.next_cursor
        if len(relevant) < len(page.attempts) or walk.cursor is None:
            _end(pool, hook, claimed, walk, window=window, now_of=now_of)
            return
    with transaction(pool) as connection:
        assert walk.cursor is not None
        store.save_walk(
            connection,
            hook,
            cursor=walk.cursor,
            top_at=walk.top_at,
            started_at=walk.started_at,
            missing=walk.missing,
            accepted_at=walk.accepted_at,
            now=now_of(),
        )


def _drain(pool: Any, hook: str, how: str, step: Callable[[Any], list[str]], now: datetime) -> None:
    """Repeat a closing statement of `store` while it closed `store.BATCH` gaps (each in its own transaction)."""
    while True:
        with transaction(pool) as connection:
            closed = step(connection)
            store.count_open(connection, hook, (), closed, now)
        STATS.add("closed", hook, how, len(closed))
        if len(closed) < store.BATCH:
            return


def _end(
    pool: Any, hook: str, claimed: store.Claimed, walk: _Walk, *, window: datetime, now_of: Callable[[], datetime]
) -> None:
    """The end of a walk (step 1) with the import it asks for (step 4)."""
    reason = None
    if walk.missing > MAX_MISSING:
        reason = "missing"
    elif claimed.through_at is not None and claimed.through_at < window:
        reason = "window"
    now = now_of()
    with transaction(pool) as connection:
        store.end_walk(
            connection, hook, through_at=walk.top_at, accepted_at=walk.accepted_at, import_reason=reason, now=now
        )
    if reason is None:
        return
    LOG.warning("deliveryledger.compare hook=%s import needed (%s, %d missing)", hook, reason, walk.missing)
    since = walk.started_at
    _drain(pool, hook, "import", lambda connection: store.close_for_import(connection, hook, since, now), now)


def _close(pool: Any, hook: str, now_of: Callable[[], datetime]) -> None:
    """Close what arrived and what cannot arrive any more (step 3)."""
    now = now_of()
    with transaction(pool) as connection:
        arrived = store.close_stored(connection, hook, now)
        store.count_open(connection, hook, (), [reason for reason, _, _ in arrived], now)
    STATS.add("closed", hook, "stored", len(arrived))
    for _reason, listed_at, received_at in arrived:
        STATS.arrived(hook, (received_at - listed_at).total_seconds())
    window = now - timedelta(seconds=WINDOW_SECONDS)
    reask = now - timedelta(seconds=REASK_SECONDS)
    for reason in store.OPEN_REASONS:
        _drain(
            pool, hook, "expired", partial(store.close_expired, hook=hook, reason=reason, window=window, now=now), now
        )
    _drain(pool, hook, "expired", lambda connection: store.close_exhausted(connection, hook, MAX_ASKS, reask, now), now)


def _ask(pool: Any, source: listing.Source, now_of: Callable[[], datetime]) -> None:
    """Ask the due redeliveries (step 3)."""
    hook, now = source.hook, now_of()
    window = now - timedelta(seconds=WINDOW_SECONDS)
    reask = now - timedelta(seconds=REASK_SECONDS)
    with transaction(pool) as connection:
        row = connection.execute("SELECT accepted_at FROM hub.gh_hook_health WHERE hook = %s", (hook,)).fetchone()
        accepted = None if row is None else row[0]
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
        try:
            outcome = listing.asked(source.redeliver(gap.attempt_id))
        except listing.Failed as failure:
            outcome = failure.code
        STATS.add("asked", hook, outcome)
        with transaction(pool) as connection:
            if outcome == "gone":
                closed = connection.execute(
                    "UPDATE hub.gh_delivery_gap SET closed_at = %s, closed_by = 'expired' WHERE hook = %s"
                    " AND delivery_id = %s AND closed_at IS NULL RETURNING reason",
                    (now_of(), hook, gap.delivery_id),
                ).fetchall()
                store.count_open(connection, hook, (), [str(r[0]) for r in closed], now_of())
                STATS.add("closed", hook, "expired", len(closed))
            else:
                store.asked_one(connection, hook, gap.delivery_id, now_of())


def pass_hook(pool: Any, source: listing.Source, now_of: Callable[[], datetime]) -> bool:
    """One pass of one hook (module docstring); False when another hub process holds its lease."""
    with transaction(pool) as connection:
        claimed = store.claim(connection, source.hook, source.kind, now_of())
    if claimed is None:
        return False
    try:
        _walk(pool, source, claimed, now_of)
        _close(pool, source.hook, now_of)
        _ask(pool, source, now_of)
    finally:
        with transaction(pool) as connection:
            store.release(connection, source.hook, now_of())
    return True


def reasons_of(item: store.Health, now: datetime) -> list[str]:
    """Why a hook is not healthy, empty when it is: its list was not compared within `COMPARED_SECONDS`
    (`not_compared`), a list request failed since the last answered one (`list_failed`), `failed` gaps are open
    (`missing`), `signature` gaps are open (`signature`: the hook's secret is wrong)."""
    found = []
    if item.compared_at is None or now - item.compared_at > timedelta(seconds=COMPARED_SECONDS):
        found.append("not_compared")
    if item.error_at is not None and (item.listed_at is None or item.error_at > item.listed_at):
        found.append("list_failed")
    if item.open_failed > 0:
        found.append("missing")
    if item.open_signature > 0:
        found.append("signature")
    return found


REASONS = ("not_compared", "list_failed", "missing", "signature")
"""Every reason of `reasons_of`."""
UNHEALTHY_NAME = "agent_hub_github_hook_unhealthy"
AGE_NAME = "agent_hub_github_hook_compared_age_seconds"
OPEN_NAME = "agent_hub_github_hook_open_gaps"


def lines(connection: Any, now: datetime) -> list[str]:
    """What the monitoring textfile shows of the ledger: per hook (`store.health`, one statement) whether it is
    unhealthy for each reason of `REASONS` (1 or 0), the seconds since its list was compared and its open gaps by
    reason, and the counts of `STATS`."""
    found = [
        f"# HELP {UNHEALTHY_NAME} 1 while a compared GitHub webhook is not healthy for the reason (ADR-2032 S1).",
        f"# TYPE {UNHEALTHY_NAME} gauge",
    ]
    hooks = store.health(connection)
    for item in hooks:
        reasons = reasons_of(item, now)
        found += [f'{UNHEALTHY_NAME}{{hook="{item.hook}",reason="{r}"}} {int(r in reasons)}' for r in REASONS]
    found += [
        f"# HELP {AGE_NAME} Seconds since the webhook's list of deliveries was compared.",
        f"# TYPE {AGE_NAME} gauge",
    ]
    found += [
        f'{AGE_NAME}{{hook="{item.hook}"}} {max(int((now - item.compared_at).total_seconds()), 0)}'
        for item in hooks
        if item.compared_at is not None
    ]
    found += [
        f"# HELP {OPEN_NAME} Open gaps of the webhook's list of deliveries, by reason.",
        f"# TYPE {OPEN_NAME} gauge",
    ]
    for item in hooks:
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
