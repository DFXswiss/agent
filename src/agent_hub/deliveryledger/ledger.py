"""The ledger of GitHub's deliveries: the list compared with the stored deliveries, the missing ones redelivered
(ADR-2032 S1a and S1c, W3 of ADR-1937).

GitHub keeps for three days the list of every delivery it tried (ADR-1937 section 2). The job `deliveryledger.compare`
(`agent_hub.deliveryledger.jobs`) runs every `PASS_SECONDS` while the switch `github_delivery_ledger` is on, and for
every webhook of `sources.of` (the webhooks of the GitHub Apps whose key the hub holds) does one pass under the hook's
lease (`store.claim` with the pass's own ID; a second hub process skips a hook another one holds, and every later
transaction of the pass first checks with `store.hold` that it still holds it, else the pass ends with `LeaseLost` and
writes nothing more). A pass sends no
request after `DEADLINE_SECONDS`; its lease lasts `LEASE_SECONDS`, the deadline, one request and the pass's last
statements together. The passes of the hooks run one after another; a pass that fails otherwise is logged and the next
hook's pass runs (`run_job`). The one write at GitHub is the redelivery of step 5, only while the switch
`github_delivery_redelivery` is on; off, a missing delivery stays an open gap that the operator's route and the alarm
show, as in S1a.

1. **The walk.** It reads GitHub's list newest first (`listing.parse_page`), at most `WALK_PAGES` pages per pass (one
   more after a cursor GitHub refused), down
   to its floor, fixed when the walk starts (`floor_of`): `RECENT_SECONDS` below the newest delivery the last complete
   walk compared (`compared_through`), or, for the first walk of each `SWEEP_SECONDS` of the hub's clock (a sweep),
   `SWEEP_REACH_SECONDS` below it and at least `LATE_SECONDS` below the newest delivery the last complete sweep covered
   (`swept_through`), so a delivery GitHub lists up to `LATE_SECONDS` after it was sent is compared also when walks
   span several passes. A hook's first walk is a sweep from the hub's newest stored delivery (or, with none, the pass)
   less `LATE_SECONDS`; its floor stays on the hook (`first_floor`), and no later walk compares or counts anything
   GitHub lists below it. A walk that does not reach its floor in one pass keeps GitHub's cursor, its floor, its counts
   and the newest delivery it saw accepted and goes on in the next (`store.save_walk`), also when a list request of the
   pass failed after pages it compared; a cursor GitHub refuses (`cursor_refused`) starts the walk again from the top of
   the list, once per pass. Only a walk that reached its floor or the end of GitHub's list sets `compared_at` (signal 1
   of the plan's section 5.1: compared within `COMPARED_SECONDS`). An attempt older than GitHub's three days
   (`WINDOW_SECONDS`) is never compared.
2. **The comparison** of each page, in one transaction: an attempt whose delivery ID `hub.github_delivery_raw` holds, or
   that GitHub lists as answered `409` (the route's replay guard), is held; every other one is a gap
   (`store.reason_of`, `store.open_gaps`): a refusal the route keeps for its body, its headers, its owner or its size
   (`400`, `403`, `413`) is settled at once, so the refusals of today keep no hook unhealthy and S1 works before S2; a
   `401` (`signature`: the hook's secret is wrong), every other answer or none (`failed`) and an answer `2XX` the hub
   does not hold although it was sent more than `SETTLE_SECONDS` ago (`unstored`: the route answers `2XX` only after
   the delivery is stored, so the hub lost it or another receiver answered) stay open; a `2XX` younger than that is
   held until a later walk compares it again. On a sweep's last page the attempts below its floor are compared too
   (they were fetched anyway): one not held and not yet a gap was listed later than `LATE_SECONDS` allowed, and its gap
   counts as `beyond_margin` - the measurement of `LATE_SECONDS` (a sweep's floor lies at least `LATE_SECONDS` below
   what the last sweep covered; the floor of every other walk only `RECENT_SECONDS`, whose late deliveries the next
   sweep compares). An open gap whose delivery a later listed attempt shows refused for one of the settled reasons
   closes `settled` with that reason in the same transaction (`store.settle_listed`): the route would refuse every
   further redelivery too. So a delivery that failed first, while the hub was not reachable, and that the hub then
   refuses for its owner keeps no gap open (amendment of 2026-12-31). Where the mirror holds the repository of such a
   delivery, or GitHub's list named none, the hub reads it or may read it, so the refusal settles nothing: that gap
   closes `expired` with the reason it had and stays a loss for every reader (`store.OURS`, amendment of 2027-01-01).
   The same holds for a delivery GitHub lists as refused for its owner the first time a walk sees it: its gap is
   closed at once, `expired` with the reason `failed`, unless it is of an event nothing of the hub reads or a
   `check_suite` that only asks an App to run (`store.UNREAD`, `store.ASKED`, `store.LOST`; second amendment of
   2027-01-01, narrowed by #5178).
3. **The closing.** A gap closes `stored` when its delivery arrives (`store.close_stored`, reading the stored deliveries
   after the hook's cursor in the order they arrived): GitHub does not deliver a failed delivery again by itself, so
   the redelivery of step 5 (or a person's from GitHub's list) brings it, after the last of them the read of its
   content does (step 5), and otherwise the gap closes `expired` once it is older than GitHub's three days. The time
   from the listing of a gap that was asked for to the arrival of its delivery is the measurement of the plan's section
   8 (`agent_hub_github_redelivery_seconds`).
4. **The import.** A walk that found more than `MAX_MISSING` missing deliveries (`failed` and `unstored` gaps,
   `store.MISSING`), that follows a complete walk older than
   GitHub's three days (the hub compared nothing for longer), or that saw an accepted delivery while more than
   `MAX_MISSING` `signature` gaps are open (the backlog of a wrong secret), records `import_reason` (`missing`,
   `window`) on the hook: the owner's open state is to be imported again instead (plan section 5.2), which is package
   S3's import. The `failed` and `unstored` gaps that walk listed and the `signature` gaps sent before the accepted
   delivery close
   `import`; what the pass's deadline leaves open stays recorded on the hook (`import_since`, `import_until`,
   `import_before`) and the next passes close it first (`_resume`). Until S3 the reader's reconciliation of ADR-1137
   keeps the listed repositories current: the hook shows the reason `import` for `IMPORT_SECONDS`, twice the reader's
   slowest period, and the walk that ends after them clears it. An import is the other path beside step 5: a gap it
   closes is never asked for.
5. **The redelivery** (S1c, only while the switch `github_delivery_redelivery` is on; `agent_hub.deliveryledger.
   redelivery`, whose docstring states its steps and bounds). It runs after steps 1 to 4, only in a pass whose walk
   ended (no failed or held list request, no cursor kept for the next pass) and with no import of the hook pending, and
   is guarded (`_redeliver`), so a failure of it is logged and counted (`error`) and never stops the comparison. The
   newest delivery the hub stored that a walk saw GitHub list accepted is kept on the hook (`accepted_at`, `_accepted`):
   it makes a `signature` gap due. A gap still open after its last ask has its content read from GitHub's record
   (`redelivery`, step 7, and `agent_hub.deliveryledger.contents`): the delivery is taken in through the checks of the
   webhook route, or the gap closes `settled` or `expired`. The hook that speaks for it is the one that verified
   accepted deliveries before and after it with none of another hook between them. The walks keep that evidence on the
   hook's row (`_accepted`, `signing`), so it is the same for every hub process and after a restart, and it is
   complete when this step runs, since that is only after a walk ended. Without it no content is read.

**The App's budget.** The ledger is the lowest-priority user of the App's own limit: before each request it reads the
source's `budget`, its own reading of the App's JWT limit, and sends nothing while fewer than `BUDGET_FLOOR` points are
left (`throttled`). The provider's source also answers 0 while the provider's rate guard admits no request (a low
window of the provider's own answers): the ledger then sends nothing either. Without a reading (an answer without
GitHub's rate headers, or none yet) the hub's own bound takes the place of the floor: `STATS` counts the ledger's own
requests per identity (`Source.identity`: list pages, reads of the address, redeliveries, reads of a content, each
right before it is sent), and the ledger sends nothing while the last 60 minutes hold `OWN_PER_HOUR` of them
(`throttled` as well). So a missing reading slows nothing the design allows and is no reason of an unhealthy hook; the
hook's row records whether the last reading of the pass was missing (`budget_unknown`). A rate limit answer to its own
request holds only the ledger.

**The bound across a takeover.** That count is the process's and begins anew with it, and the mirror process and the hub
may take the job from each other at any time (ADR-4716), each beginning a pass at once. What holds then is the distance
of the passes, kept in the database: the job begins a pass of a hook only `REST_SECONDS` after the last one ended,
whichever process ran it (`store.claim`, `rested`: the end of a pass stands in the hook's row, and a pass that was cut
keeps its lease for `LEASE_SECONDS`). Within one process nothing changes, since a lane begins a job's next pass
`PASS_SECONDS` after the end of the last one. So any 60 minutes meet at most `3600 / REST_SECONDS + 1` passes of a hook,
rounded down, each with at most `WALK_PAGES + 1` pages and `redelivery.PER_PASS` redeliveries and reads of a content
together, however often the job changes hands: `HANDED_PER_HOUR` = 2 125 requests, 85 more than `OWN_PER_HOUR`. The read
of the address lies within it, as within `OWN_PER_HOUR`: the redeliveries and reads of a content of 60 minutes are
fewer than `2 * redelivery.PER_HOUR` = 480, a count the database keeps, while the bound allows 500.

Requests: one list request per page with the App's JWT (the App's own limit, not the installation's `core`), counted by
`agent_hub.github_calls` (`caller` `job deliveryledger.compare`, endpoint `GET /app/hook/deliveries`). For a hook
listing `r` attempts an hour, a pass reads `ceil(r * (PASS_SECONDS + RECENT_SECONDS) / 360 000)` pages and a sweep
`ceil(r * (PASS_SECONDS + SWEEP_REACH_SECONDS) / 360 000)`: 120 an hour up to 375 attempts an hour, 240 at 4 000 (one
page a pass, eleven a sweep: 108 + 12 x 11), 432 at the measured peak of 6 417 (216 + 12 x 18), at most
`WALK_PAGES + 1` a pass (1 560 an hour) while a walk catches up. The redeliveries and the reads of a content
(`GET /app/hook/deliveries/*`) together add at most
`redelivery.PER_PASS` a run and `redelivery.PER_HOUR` in the estimated rolling hour per identity (up to 1.5 times
that in a real 60 minutes, `redelivery`'s module docstring), and one read of the webhook's
address an hour per App hook (`caller` the same, endpoints `POST /app/hook/deliveries/*/attempts`, `GET
/app/hook/config`). A hook stays unhealthy (`missing`) until its last gap closed; the reader's reconciliation of
ADR-1137 keeps the listed repositories current meanwhile, as in S1a.

A list request that fails records its code on the hook (`store.failed`; `hook_missing` when the App has no webhook)
and ends the walk of the pass; the walk resumes where it stood. Every count of the pass goes to `STATS`, which the
monitoring textfile shows (`lines`: the hooks `current_hooks` compares now and the expected ones of `expected_hooks`,
each without a row of its own as `not_compared`; every counter of a current hook from zero on). Nothing runs in an
Agent API request; every statement is the job's (`store`).
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from agent_hub.automerge import asked
from agent_hub.db.pool import transaction
from agent_hub.deliveryledger import listing, redelivery, signing, sources, store
from agent_hub.features import GITHUB_DELIVERY_LEDGER, GITHUB_DELIVERY_REDELIVERY, GITHUB_HOOK_KINDS
from agent_hub.pulls.github_app import PAUSE_BELOW, SLOW_RECONCILE_SECONDS, TIMEOUT_SECONDS

LOG = logging.getLogger("agent_hub.deliveryledger")
PASS_SECONDS = 30.0
"""How often each hook's list is compared (plan section 3.4: every 30 seconds per hook)."""
RECENT_SECONDS = 60
"""How far below the last walk's newest delivery each walk compares again: a delivery listed up to a minute late is
compared by the next pass."""
LATE_SECONDS = 600
"""The latest a delivery GitHub lists is still compared: ten minutes after it was sent (an assumption, checked after the
release by the gaps found below a walk's floor, `beyond_margin`, plan section 8 S1)."""
SWEEP_SECONDS = 300
"""How often a walk reaches back: the first walk of each such slot of the hub's clock is a sweep."""
SWEEP_REACH_SECONDS = LATE_SECONDS + SWEEP_SECONDS + int(PASS_SECONDS)
"""The floor of a sweep below the last walk's newest delivery: a delivery listed `LATE_SECONDS` after it was sent is
listed at most `SWEEP_SECONDS + PASS_SECONDS` before the next sweep starts, so the sweep reaches it; a sweep also
reaches `LATE_SECONDS` below what the last complete sweep covered, which a walk over several passes leaves behind."""
COMPARED_SECONDS = 90
"""Signal 1 of the plan's section 5.1: the list was compared within this many seconds."""
WALK_PAGES = 12
"""List pages one pass reads at most: a sweep of a hook listing 4 500 attempts an hour (12 pages of 100 in 930 + 30
seconds) ends in one pass; a longer walk goes on in the next."""
WINDOW_SECONDS = 3 * 86_400
"""GitHub keeps and lists a delivery of the past three days only (ADR-1937 section 2)."""
MAX_MISSING = 2000
"""Open gaps of one walk (`failed`, `unstored`) or of a wrong secret (`signature`) above which the owner's state is
imported again instead (plan section 5.2)."""
BUDGET_FLOOR = 5 * PAUSE_BELOW
"""Points of the App's own limit below which the ledger sends nothing (1 000). The other users of the App's JWT are the
token mints and the verification of the providers: one mint per kept token key (App role, installation, tenant,
repository, permissions) about once an hour, and the guard of the App's clients pauses every request below
`PAUSE_BELOW` (200). The ledger stops 800 points above that pause, four times its reserve, which carries 800 mints in
the hour of one reading; S0's counter measures the mints (`POST /app/installations/*/access_tokens`)."""
OWN_PER_HOUR = int(3600 / PASS_SECONDS) * (WALK_PAGES + 1 + redelivery.PER_PASS)
"""The ledger's own requests of one identity in any 60 minutes while GitHub names no remaining budget (2 040): the most
its own design sends, 120 passes with `WALK_PAGES + 1` pages (1 560) and `redelivery.PER_PASS` redeliveries (480, more
than any 60 minutes hold); the one read of the address an hour lies within it. Of the 5 000 requests an hour assumed
for the App's JWT it leaves 2 960 to the token mints and the verification, nearly three times `BUDGET_FLOOR`."""
REST_SECONDS = PASS_SECONDS - 1
"""How long a hook rests after a pass of any process before the job begins the next one: a second less than the lane's
own wait, so the hub's clock and the lane's timer never disagree about a pass that is due."""
HANDED_PER_HOUR = (int(3600 / REST_SECONDS) + 1) * (WALK_PAGES + 1 + redelivery.PER_PASS)
"""The most requests of one hook's passes in any 60 minutes, whichever processes run them (2 125; module docstring, "The
bound across a takeover")."""
REQUEST_SECONDS = 5 * int(TIMEOUT_SECONDS)
"""The longest one list request of a source lasts (100 s): the provider's client takes up to its timeout of 20 seconds
for each of the pool, the connect, the send, the headers and the first piece of the body before its body's deadline is
checked; the reader App's client lasts at most 60 s (`github_access.HOOK_PAGE_SECONDS`)."""
DEADLINE_SECONDS = int(2 * PASS_SECONDS)
"""A pass sends no request and starts no closing round after this many seconds from its claim."""
SLACK_SECONDS = 40
"""The pass's statements after the deadline (each within its maximum, at most a few) and a pause of the process."""
LEASE_SECONDS = DEADLINE_SECONDS + REQUEST_SECONDS + SLACK_SECONDS
"""How long a pass holds its hook (200 s): its last request starts before the deadline and ends within
`REQUEST_SECONDS`, its last statements within `SLACK_SECONDS`."""
IMPORT_SECONDS = 2 * SLOW_RECONCILE_SECONDS
"""How long the hook shows the reason `import` after a walk asked for one (600 s): until S3 the reader reconciles every
repository within `SLOW_RECONCILE_SECONDS`, also while slowed (ADR-1137), twice for margin."""
SETTLE_SECONDS = 60
"""How old a stored delivery is before the cursor of `store.close_stored` moves past it: one that arrived since may be
committed out of the order of its `seq`, so the younger ones are read again by the next pass."""
ARRIVAL_SECONDS = 60
"""How far the arrival of a stored delivery may lie from GitHub's time of the attempt it answered `2XX` to be taken for
that attempt (`_accepted`): GitHub waits ten seconds for an answer, the rest is the difference of the two clocks."""
MAX_STATS_HOOKS = 50
"""Hooks `STATS` keeps counts for at most (`store.MAX_HOOKS`); another one counts under `OTHER`."""
OTHER = "(other)"


@dataclass
class Stats:
    """The counts of the hub process since its start, by hook, and the ledger's own requests of the last hour, by
    identity (`sent`; module docstring); safe for the hub's threads."""

    opened: dict[tuple[str, str], int] = field(default_factory=dict)
    closed: dict[tuple[str, str], int] = field(default_factory=dict)
    listed: dict[tuple[str, str], int] = field(default_factory=dict)
    beyond: dict[tuple[str, str], int] = field(default_factory=dict)
    asked: dict[tuple[str, str], int] = field(default_factory=dict)
    contents: dict[tuple[str, str], int] = field(default_factory=dict)
    arrived: dict[str, tuple[float, int, float]] = field(default_factory=dict)
    sent: dict[str, deque[datetime]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def sending(self, identity: str, now: datetime) -> None:
        """The ledger sends a request GitHub counts against `identity` (module docstring, the App's budget); older ones
        are forgotten here too, since `sent_within_hour` is asked only without a reading."""
        with self.lock:
            times = self.sent.setdefault(identity, deque())
            self._forget(times, now)
            times.append(now)

    def sent_within_hour(self, identity: str, now: datetime) -> int:
        """The ledger's own requests of `identity` in the 60 minutes before `now`; older ones are forgotten."""
        with self.lock:
            times = self.sent.get(identity, deque())
            self._forget(times, now)
            return len(times)

    @staticmethod
    def _forget(times: deque[datetime], now: datetime) -> None:
        """Drop the requests sent 60 minutes or more before `now`; the caller holds the lock."""
        while times and now - times[0] >= timedelta(hours=1):
            times.popleft()

    def _hook(self, hook: str) -> str:
        known = {key[0] for table in ZEROS for key in getattr(self, table)}
        known |= set(self.arrived)
        return hook if hook in known or len(known) < MAX_STATS_HOOKS else OTHER

    def add(self, table: str, hook: str, label: str, count: int = 1) -> None:
        """Add `count` to the counter `table` (`opened` by reason, `closed` by how, `listed` by outcome, `beyond` by
        reason, `asked` and `contents` by outcome) of `hook`."""
        if count <= 0:
            return
        with self.lock:
            counts: dict[tuple[str, str], int] = getattr(self, table)
            key = (self._hook(hook), label)
            counts[key] = counts.get(key, 0) + count

    def redelivered(self, hook: str, seconds: list[float]) -> None:
        """Gaps of `hook` that were asked for closed `stored`, each `seconds` after its listing (S1c's measurement)."""
        if not seconds:
            return
        with self.lock:
            key = self._hook(hook)
            total, count, longest = self.arrived.get(key, (0.0, 0, 0.0))
            self.arrived[key] = (total + sum(seconds), count + len(seconds), max(longest, *seconds))

    def lines(self, hooks: frozenset[str] = frozenset()) -> list[str]:
        """The counts in the Prometheus text format (08-monitoring.md section 1); each hook of `hooks` with every
        value of each label from zero on, so the first increase of a counter is seen (`ZEROS`), and the time of the
        redeliveries (`REDELIVERY_NAME`, its sum, count and longest) from zero on as well."""
        shown = sorted(hooks)[:MAX_STATS_HOOKS]
        with self.lock:
            tables = {table: (dict(getattr(self, table)), label) for table, (label, _values) in ZEROS.items()}
            arrived = dict(self.arrived)
        found: list[str] = []
        for table, (counts, label) in tables.items():
            for hook in shown:
                for value in ZEROS[table][1]:
                    counts.setdefault((hook, value), 0)
            name, text = _NAMES[table]
            found += [f"# HELP {name} {text}", f"# TYPE {name} counter"]
            found += [
                f'{name}{{hook="{hook}",{label}="{value}"}} {count}' for (hook, value), count in sorted(counts.items())
            ]
        for hook in shown:
            arrived.setdefault(hook, (0.0, 0, 0.0))
        for index, (suffix, kind, text) in enumerate(_REDELIVERY_PARTS):
            name = f"{REDELIVERY_NAME}_{suffix}"
            found += [f"# HELP {name} {text}", f"# TYPE {name} {kind}"]
            found += [f'{name}{{hook="{hook}"}} {float(arrived[hook][index]):g}' for hook in sorted(arrived)]
        return found


ZEROS = {
    "opened": ("reason", store.REASONS),
    "closed": ("closed_by", store.CLOSED_BY),
    "listed": ("outcome", ("ok", *listing.CODES)),
    "beyond": ("reason", store.REASONS),
    "asked": ("outcome", redelivery.ASK_OUTCOMES),
    "contents": ("outcome", redelivery.CONTENT_OUTCOMES),
}
"""Per counter of `Stats` its label and the values a current hook shows from zero on."""
REDELIVERY_NAME = "agent_hub_github_redelivery_seconds"
_REDELIVERY_PARTS = (
    ("sum", "counter", "Seconds from the listing of a missing delivery to its stored redelivery, summed."),
    ("count", "counter", "Missing deliveries the hub asked for that arrived."),
    ("max", "gauge", "The longest time from the listing of a missing delivery to its stored redelivery."),
)


_NAMES = {
    "opened": ("agent_hub_github_delivery_gaps_total", "Listed GitHub deliveries the hub did not hold, by reason."),
    "closed": ("agent_hub_github_delivery_gaps_closed_total", "Closed delivery gaps, by how they closed."),
    "listed": ("agent_hub_github_delivery_lists_total", "Requests for a webhook's list of deliveries, by outcome."),
    "beyond": (
        "agent_hub_github_delivery_gaps_beyond_margin_total",
        "Gaps found below a sweep's floor: deliveries GitHub listed later than the late margin, by reason.",
    ),
    "asked": ("agent_hub_github_redeliveries_total", "Redeliveries the hub asked GitHub for, by outcome."),
    "contents": (
        "agent_hub_github_delivery_contents_total",
        "Reads of the content of a delivery no redelivery brought, by outcome.",
    ),
}
STATS = Stats()
"""The counts of the hub process (`Stats`)."""


class LeaseLost(Exception):
    """The pass no longer holds its hook's lease (module docstring)."""


@dataclass
class _Pass:
    """One pass of one hook: its lease, its clock, its deadline and what it knows of the App's budget."""

    pool: Any
    source: listing.Source
    holder: UUID
    started: datetime
    now_of: Callable[[], datetime]
    kinds: bool = False
    """The switch `github_hook_kinds`, by which the route's checks tell an `app` hook (`contents`)."""
    budget_unknown: bool = False
    stopped: bool = False
    """A list request of the pass failed or was held (`_stop`): the pass asks for no redelivery."""
    walk_open: bool = False
    """The pass kept an unfinished walk for the next pass (`_walk`): it asks for no redelivery."""
    import_pending: bool = False
    """An import of the hook still has gaps to close (`_import`): the pass asks for no redelivery."""
    accepted_at: datetime | None = None
    """The newest delivery the hub stored that the pass's ended walk saw GitHub list accepted (`_end`)."""
    opened_signature: bool = False
    """The pass opened a `signature` gap (`_walk`), which cleared `armed_through` after the pass
    read it (`claim`)."""

    @property
    def hook(self) -> str:
        return self.source.hook

    def count(self, table: str, label: str, count: int = 1) -> None:
        """Add to a counter of `STATS` for the pass's hook (`redelivery`'s counts)."""
        STATS.add(table, self.hook, label, count)

    def late(self) -> bool:
        """Whether the pass's deadline has passed (`DEADLINE_SECONDS`)."""
        return self.now_of() - self.started >= timedelta(seconds=DEADLINE_SECONDS)

    def budget(self) -> str:
        """`low` below `BUDGET_FLOOR` or, without a reading, at the ledger's own bound (`OWN_PER_HOUR`), else `ok`; the
        hook's row records whether the last call of the pass had no reading (`budget_unknown`), so an answer that
        brought one clears it."""
        now = self.now_of()
        left = self.source.budget(now.timestamp())
        self.budget_unknown = left is None
        if left is None:
            return "low" if STATS.sent_within_hour(self.source.identity, now) >= OWN_PER_HOUR else "ok"
        return "low" if left < BUDGET_FLOOR else "ok"

    def sending(self) -> None:
        """Count a request of the pass right before it is sent, with and without a reading (`Stats.sending`)."""
        STATS.sending(self.source.identity, self.now_of())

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
    sweep: bool
    accepted_at: datetime | None = None
    signature: int = 0


def _accepted(connection: Any, hook: str, attempts: tuple[listing.Attempt, ...], now: datetime) -> datetime | None:
    """The newest of `attempts` GitHub lists accepted (`2XX`) whose delivery the hub stored after it verified its
    signature (S1c: another receiver's `2XX` proves nothing of this hub's secret, also when the hub took the delivery in
    from GitHub's record later, `contents`). Which hook of the hub verified each of them is kept on the row of the
    ledger's `hook` (`signing`), but not of one that arrived more than `ARRIVAL_SECONDS` from the attempt's time:
    another attempt of the delivery brought it, which may be signed with another secret."""
    answered = [a for a in attempts if 200 <= a.status_code <= 299]
    stored = store.stored_of(connection, [a.delivery_id for a in answered])
    newest: datetime | None = None
    points: list[tuple[datetime, UUID]] = []
    for attempt in answered:
        verified = stored.get(attempt.delivery_id)
        if verified is None:
            continue
        newest = _later(newest, attempt.delivered_at)
        if abs(verified[1] - attempt.delivered_at) <= timedelta(seconds=ARRIVAL_SECONDS):
            points.append((attempt.delivered_at, verified[0]))
    if points:
        known = store.signing_of(connection, hook)
        runs = signing.merged(known, points, after=now - timedelta(seconds=WINDOW_SECONDS))
        if runs != known:
            store.set_signing(connection, hook, runs, now)
    return newest


def _later(first: datetime | None, second: datetime | None) -> datetime | None:
    return second if first is None else first if second is None else max(first, second)


def _reason(attempt: listing.Attempt, settled: datetime) -> str | None:
    """The reason of a listed attempt the hub does not hold (step 2): `store.reason_of`, and `unstored` for an answer
    `2XX` sent before `settled`; None for a `409` and a younger `2XX`."""
    reason = store.reason_of(attempt.status_code)
    if reason is None and 200 <= attempt.status_code <= 299 and attempt.delivered_at < settled:
        return "unstored"
    return reason


def compare_page(connection: Any, hook: str, attempts: tuple[listing.Attempt, ...], now: datetime) -> list[str]:
    """Step 2 of the module docstring for one page: the reasons of the gaps it opened."""
    settled = now - timedelta(seconds=SETTLE_SECONDS)
    held = set(store.stored_of(connection, [a.delivery_id for a in attempts]))
    held |= {a.delivery_id for a in attempts if _reason(a, settled) is None}
    gaps: dict[str, tuple[listing.Attempt, str]] = {}
    for attempt in attempts:  # newest first: a delivery keeps its newest attempt
        reason = _reason(attempt, settled)
        if reason is not None and attempt.delivery_id not in held and attempt.delivery_id not in gaps:
            gaps[attempt.delivery_id] = (attempt, reason)
    opened = store.open_gaps(connection, hook, gaps.values(), now)
    store.count_open(connection, hook, opened, (), now)
    return opened


def _slot(at: datetime) -> int:
    return int(at.timestamp() // SWEEP_SECONDS)


def floor_of(claimed: store.Claimed, newest: datetime | None, now: datetime) -> tuple[datetime, bool]:
    """The floor of a walk that starts at `now` and whether it is a sweep (module docstring, step 1); `newest` is the
    arrival of the hub's newest stored delivery, read for a hook's first walk only. The first walk's floor bounds every
    walk where the attempts are taken, `_walk`'s `bottom`, so a floor below it selects nothing more."""
    if claimed.compared_through is None:
        return (now if newest is None else newest) - timedelta(seconds=LATE_SECONDS), True
    if claimed.compared_at is not None and _slot(claimed.compared_at) == _slot(now):
        return claimed.compared_through - timedelta(seconds=RECENT_SECONDS), False
    swept = claimed.swept_through or claimed.compared_through  # a first walk is a sweep: both are set together
    return min(
        claimed.compared_through - timedelta(seconds=SWEEP_REACH_SECONDS), swept - timedelta(seconds=LATE_SECONDS)
    ), True


def _first(claimed: store.Claimed, walk: _Walk) -> datetime | None:
    """The floor of the hook's first walk: kept on its row, or this walk's while it is the first (step 1)."""
    if claimed.first_floor is not None:
        return claimed.first_floor
    return walk.floor if claimed.compared_through is None else None


def _start(run: _Pass, claimed: store.Claimed) -> tuple[_Walk, int | None]:
    """The walk of the pass and, for a hook without a cursor of the stored deliveries, the newest stored one's `seq`."""
    newest = None
    if claimed.compared_through is None or claimed.stored_seq is None:
        with transaction(run.pool) as connection:
            newest = store.newest_delivery(connection)
    first_seq = None if claimed.stored_seq is not None else (0 if newest is None else newest[0])
    if claimed.walk_started_at is not None and claimed.walk_cursor is not None:
        walk = _Walk(
            claimed.walk_cursor,
            claimed.walk_top_at,
            claimed.walk_started_at,
            claimed.walk_missing,
            claimed.walk_floor,
            claimed.walk_sweep,
            claimed.walk_accepted_at,
        )
        return walk, first_seq
    now = run.now_of()
    floor, sweep = floor_of(claimed, None if newest is None else newest[1], now)
    return _Walk(None, None, now, 0, floor, sweep), first_seq


def _failed(run: _Pass, code: str, now: datetime) -> None:
    STATS.add("listed", run.hook, code)
    with run.write() as connection:
        store.failed(connection, run.hook, code, run.budget_unknown, now)
    LOG.warning("deliveryledger.compare hook=%s list failed (%s)", run.hook, code)


def _save(run: _Pass, claimed: store.Claimed, walk: _Walk, now: datetime) -> None:
    """Keep the walk in progress for the next pass (step 1)."""
    if walk.cursor is None:
        return
    with run.write() as connection:
        store.save_walk(
            connection,
            run.hook,
            cursor=walk.cursor,
            top_at=walk.top_at,
            started_at=walk.started_at,
            missing=walk.missing,
            floor=walk.floor,
            sweep=walk.sweep,
            accepted_at=walk.accepted_at,
            first_floor=_first(claimed, walk),
            budget_unknown=run.budget_unknown,
            now=now,
        )


def _stop(run: _Pass, claimed: store.Claimed, walk: _Walk, code: str, *, compared: bool) -> None:
    """End the pass's walk on a failed or held list request: the pages it compared stay compared and their counts stay
    with the walk (`compared`), and the failure is recorded at the same time, so the hook shows `list_failed`."""
    now = run.now_of()
    run.stopped = True
    if compared:
        _save(run, claimed, walk, now)
    _failed(run, code, now)


def _tell(run: _Pass, found: list[str], beyond: list[str]) -> None:
    """Count the gaps a page opened, `found` with those of `beyond` among them, and ask for the heads they concern. One
    closed at once as a loss (`store.LOST`) counts as opened `failed`, the reason it keeps, and closed `expired`."""
    if found:
        asked.every()  # a lost delivery is a sign against the proofs of a head (`agent_hub.automerge.heads`)
    for reason in found:
        STATS.add("opened", run.hook, "failed" if reason == store.LOST else reason)
    for reason in beyond:
        STATS.add("beyond", run.hook, "failed" if reason == store.LOST else reason)
    STATS.add("closed", run.hook, "settled", sum(reason in store.SETTLED.values() for reason in found))
    STATS.add("closed", run.hook, "expired", found.count(store.LOST))


def _walk(run: _Pass, claimed: store.Claimed, walk: _Walk) -> None:
    """Step 1 and 2 of the module docstring for one pass, the import of step 4 at the walk's end."""
    window = run.now_of() - timedelta(seconds=WINDOW_SECONDS)
    first = _first(claimed, walk)
    bottom = window if first is None else max(window, first)  # nothing below the first walk's floor is compared
    restarted = False
    pages = 0
    while pages < WALK_PAGES and not run.late():
        if run.budget() == "low":
            _stop(run, claimed, walk, "throttled", compared=pages > 0)
            return
        run.sending()
        try:
            status, body, link = run.source.page(walk.cursor)
            page = listing.parse_page(status, body, link)
        except listing.Failed as failure:
            if failure.code == "cursor_refused" and walk.cursor is not None and not restarted:
                STATS.add("listed", run.hook, failure.code)
                LOG.warning("deliveryledger.compare hook=%s cursor refused, walk restarted", run.hook)
                walk.cursor, walk.top_at, restarted = None, None, True
                continue
            _stop(run, claimed, walk, failure.code, compared=pages > 0)
            return
        pages += 1
        STATS.add("listed", run.hook, "ok")
        if walk.top_at is None and page.attempts:
            walk.top_at = page.attempts[0].delivered_at
        inside = tuple(a for a in page.attempts if a.delivered_at >= bottom)
        relevant = tuple(a for a in inside if walk.floor is None or a.delivered_at >= walk.floor)
        walk.cursor = page.next_cursor
        last = len(relevant) < len(page.attempts) or walk.cursor is None
        measured = last and walk.sweep and claimed.compared_through is not None
        below = tuple(a for a in inside if a not in relevant) if measured else ()
        with run.write() as connection:
            walk.accepted_at = _later(walk.accepted_at, _accepted(connection, run.hook, inside, run.now_of()))
            opened = compare_page(connection, run.hook, relevant, run.now_of())
            beyond = compare_page(connection, run.hook, below, run.now_of()) if below else []
            refused = store.settle_listed(connection, run.hook, inside, run.now_of())
            store.count_open(connection, run.hook, (), [was for was, _ in refused], run.now_of())
        STATS.add("closed", run.hook, "settled", sum(how == "settled" for _, how in refused))
        STATS.add("closed", run.hook, "expired", sum(how == "expired" for _, how in refused))
        found = [*opened, *beyond]
        _tell(run, found, beyond)
        walk.missing += sum(reason in store.MISSING for reason in found)
        walk.signature += found.count("signature")
        run.opened_signature = run.opened_signature or "signature" in found
        if last:
            _end(run, claimed, walk, window=window)
            return
    run.walk_open = walk.cursor is not None
    _save(run, claimed, walk, run.now_of())


def _drain(run: _Pass, how: str, step: Callable[[Any], list[str]], now: datetime) -> bool:
    """Repeat a closing statement of `store` while it closed `store.BATCH` gaps (each in its own transaction) and the
    pass's deadline has not passed; whether it closed everything (the rest closes in a later pass)."""
    while True:
        with run.write() as connection:
            closed = step(connection)
            store.count_open(connection, run.hook, (), closed, now)
        STATS.add("closed", run.hook, how, len(closed))
        if len(closed) < store.BATCH:
            return True
        if run.late():
            return False


def _import(
    run: _Pass, *, since: datetime | None, until: datetime | None, before: datetime | None, now: datetime
) -> None:
    """Close the gaps an import replaces (step 4): the `failed` and `unstored` ones listed from `since` to `until`, the
    `signature` ones sent before `before`; what the deadline leaves stays recorded on the hook for the next pass."""
    hook = run.hook
    failed = signature = True
    if since is not None and until is not None:
        start, end = since, until
        failed = _drain(run, "import", lambda c: store.close_for_import(c, hook, start, end, now), now)
    if before is not None and failed:
        accepted = before
        signature = _drain(run, "import", lambda c: store.close_signature_for_import(c, hook, accepted, now), now)
    elif before is not None:
        signature = False
    run.import_pending = not (failed and signature)
    with run.write() as connection:
        store.import_done(connection, hook, failed=failed, signature=signature, now=now)


def _resume(run: _Pass, claimed: store.Claimed) -> None:
    """Close first what an earlier pass's import left open (step 4)."""
    if claimed.import_since is None and claimed.import_before is None:
        return
    _import(run, since=claimed.import_since, until=claimed.import_until, before=claimed.import_before, now=run.now_of())


def _end(run: _Pass, claimed: store.Claimed, walk: _Walk, *, window: datetime) -> None:
    """The end of a walk (step 1) with the import it asks for (step 4)."""
    run.accepted_at = walk.accepted_at
    reason = None
    backlog = walk.accepted_at is not None and claimed.open_signature + walk.signature > MAX_MISSING
    if walk.missing > MAX_MISSING or backlog:
        reason = "missing"
    elif claimed.compared_at is not None and claimed.compared_at < window:
        reason = "window"
    now = run.now_of()
    since = walk.started_at if reason is not None else None
    before = walk.accepted_at if reason is not None and backlog else None
    with run.write() as connection:
        store.end_walk(
            connection,
            run.hook,
            through_at=walk.top_at,
            sweep=walk.sweep,
            import_reason=reason,
            import_since=since,
            import_before=before,
            first_floor=_first(claimed, walk),
            budget_unknown=run.budget_unknown,
            consumed=now - timedelta(seconds=IMPORT_SECONDS),
            now=now,
            accepted_at=walk.accepted_at,
        )
    if reason is None:
        return
    LOG.warning("deliveryledger.compare hook=%s import needed (%s, %d missing)", run.hook, reason, walk.missing)
    _import(run, since=since, until=now, before=before, now=now)


def _close(run: _Pass, after: int) -> None:
    """Close what arrived and what GitHub keeps no more (step 3), from the stored deliveries after `after`."""
    hook, now = run.hook, run.now_of()
    settled = now - timedelta(seconds=SETTLE_SECONDS)
    while True:
        with run.write() as connection:
            found = store.close_stored(connection, hook, after=after, settled=settled, now=now)
            store.count_open(connection, hook, (), found.closed, now)
            moved = found.settled_seq is not None and found.settled_seq > after
            if moved:
                assert found.settled_seq is not None
                after = found.settled_seq
                store.set_stored(connection, hook, after, now)
        if found.closed:
            asked.every()  # its arrival is one as well
        STATS.add("closed", hook, "stored", len(found.closed))
        STATS.redelivered(hook, found.redelivered)
        if found.read < store.STORED_BATCH or not moved or run.late():
            break
    window = now - timedelta(seconds=WINDOW_SECONDS)
    for reason in store.OPEN_REASONS:
        _drain(run, "expired", partial(store.close_expired, hook=hook, reason=reason, window=window, now=now), now)


def _redeliver(run: _Pass, claimed: store.Claimed, address: str | None, spent: redelivery.Spent) -> None:
    """Step 5, guarded: a failure of the redelivery is logged and counted and never stops the comparison (the lease's
    loss ends the pass as everywhere)."""
    try:
        redelivery.ask(run, claimed, address=address, spent=spent)
    except LeaseLost:
        raise
    except Exception:
        STATS.add("asked", run.hook, "error")
        LOG.exception("deliveryledger.compare hook=%s redelivery failed", run.hook)


def pass_hook(
    pool: Any,
    source: listing.Source,
    now_of: Callable[[], datetime],
    *,
    redeliver: bool = False,
    address: str | None = None,
    spent: redelivery.Spent | None = None,
    kinds: bool = False,
    rest: float | None = None,
) -> bool:
    """One pass of one hook (module docstring), with the redelivery of step 5 while `redeliver` (`address` this hub's
    webhook address, `spent` the asks of the job's run per identity, `kinds` the switch `github_hook_kinds`); False
    when another pass holds its lease, and with `rest` when one ended less than that many seconds ago."""
    holder, started = uuid4(), now_of()
    with transaction(pool) as connection:
        claimed = store.claim(
            connection,
            source.hook,
            source.kind,
            holder=holder,
            until=started + timedelta(seconds=LEASE_SECONDS),
            now=started,
            rested=None if rest is None else started - timedelta(seconds=rest),
        )
    if claimed is None:
        return False
    run = _Pass(pool, source, holder, started, now_of, kinds)
    try:
        walk, first_seq = _start(run, claimed)
        if first_seq is not None:
            with run.write() as connection:
                store.set_stored(connection, run.hook, first_seq, run.now_of())
        _resume(run, claimed)
        _walk(run, claimed, walk)
        _close(run, first_seq if first_seq is not None else claimed.stored_seq or 0)
        if redeliver:
            _redeliver(run, claimed, address, redelivery.Spent() if spent is None else spent)
    except LeaseLost:
        LOG.warning("deliveryledger.compare hook=%s lease lost, pass ended", source.hook)
    finally:
        with transaction(pool) as connection:
            store.release(connection, source.hook, holder, now_of())
    return True


def reasons_of(item: store.Health, now: datetime) -> list[str]:
    """Why a hook is not healthy, empty when it is: its list was not compared within `COMPARED_SECONDS`
    (`not_compared`), a list request failed since the last answered one (`list_failed`), `failed` gaps are open
    (`missing`), `signature` gaps are open (`signature`: the hook's secret is wrong), `unstored` gaps are open
    (`unstored`: GitHub lists an answer `2XX` for a delivery the hub does not hold), a walk asked for an import within
    `IMPORT_SECONDS` (`import`). A missing reading of the App's budget is no reason (module docstring)."""
    found = []
    if item.compared_at is None or now - item.compared_at > timedelta(seconds=COMPARED_SECONDS):
        found.append("not_compared")
    if item.error_at is not None and (item.listed_at is None or item.error_at >= item.listed_at):
        found.append("list_failed")
    if item.open_failed > 0:
        found.append("missing")
    if item.open_signature > 0:
        found.append("signature")
    if item.open_unstored > 0:
        found.append("unstored")
    if item.import_at is not None and now - item.import_at < timedelta(seconds=IMPORT_SECONDS):
        found.append("import")
    return found


REASONS = ("not_compared", "list_failed", "missing", "signature", "unstored", "import")
"""Every reason of `reasons_of`."""
UNHEALTHY_NAME = "agent_hub_github_hook_unhealthy"
AGE_NAME = "agent_hub_github_hook_compared_age_seconds"
OPEN_NAME = "agent_hub_github_hook_open_gaps"


def current_hooks(config: Any) -> frozenset[str]:
    """The hooks the job compares now: none while the switch is off, else every hook of `sources.of`."""
    if not config.features.enabled(GITHUB_DELIVERY_LEDGER):
        return frozenset()
    return frozenset(source.hook for source in sources.of(config))


def expected_hooks(config: Any) -> frozenset[str]:
    """The hooks the job should compare: none while the switch is off, else every App the hub is configured for
    (`sources.expected`), whether or not it can be compared now."""
    if not config.features.enabled(GITHUB_DELIVERY_LEDGER):
        return frozenset()
    return sources.expected(config)


def lines(connection: Any, now: datetime, hooks: frozenset[str], expected: frozenset[str] = frozenset()) -> list[str]:
    """What the monitoring textfile shows of the ledger: per hook of `hooks` (`current_hooks`) whether it is unhealthy
    for each reason of `REASONS` (1 or 0), the seconds since its list was compared and its open gaps by reason
    (`store.health`, one statement, read only with a hook to show); per hook of `hooks` or `expected` without a row of
    its own (not compared now - `expected_hooks`: its provider is refused or unverified, its installation's setting is
    incomplete - or not yet compared once) `not_compared`; a hook in neither (a former source, the switch off) shows
    nothing. Then the counts of `STATS`, every counter of a hook of `hooks` from zero on."""
    found = [
        f"# HELP {UNHEALTHY_NAME} 1 while a compared GitHub webhook is not healthy for the reason (ADR-2032 S1).",
        f"# TYPE {UNHEALTHY_NAME} gauge",
    ]
    rows = [item for item in store.health(connection) if item.hook in hooks] if hooks else []
    for item in rows:
        reasons = reasons_of(item, now)
        found += [f'{UNHEALTHY_NAME}{{hook="{item.hook}",reason="{r}"}} {int(r in reasons)}' for r in REASONS]
    for hook in sorted((hooks | expected) - {item.hook for item in rows}):
        found += [f'{UNHEALTHY_NAME}{{hook="{hook}",reason="{r}"}} {int(r == "not_compared")}' for r in REASONS]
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
            f'{OPEN_NAME}{{hook="{item.hook}",reason="unstored"}} {item.open_unstored}',
        ]
    return [*found, *STATS.lines(hooks)]


def run_job(context: Any) -> None:
    """The job `deliveryledger.compare`: one pass of every hook while the switch is on, one after another, with the
    redelivery while `github_delivery_redelivery` is on; a pass that fails is logged and the next hook's pass runs, and
    a hook another process compared less than `REST_SECONDS` ago waits for the next run (module docstring). The asks of
    every pass of one run share one count per identity (`redelivery.Spent`)."""
    config = context.config
    if not config.features.enabled(GITHUB_DELIVERY_LEDGER):
        return
    redeliver = config.features.enabled(GITHUB_DELIVERY_REDELIVERY)
    address = sources.webhook_address(config) if redeliver else None
    spent, kinds = redelivery.Spent(), config.features.enabled(GITHUB_HOOK_KINDS)
    for source in sources.of(config):
        try:
            pass_hook(
                context.pool,
                source,
                context.clock,
                redeliver=redeliver,
                address=address,
                spent=spent,
                kinds=kinds,
                rest=REST_SECONDS,
            )
        except Exception:
            LOG.exception("deliveryledger.compare hook=%s pass failed", source.hook)
