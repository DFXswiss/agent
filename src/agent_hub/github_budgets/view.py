"""One view of a GitHub budget across the central executors, and the floors of its lanes (ADR-1051 sections 2-4).

Every central executor (a platform device, ADR-538) acts through the same GitHub identities, and GitHub counts the
requests of an identity against one budget per resource (`core`, `graphql`, ...), whichever daemon sent them. A daemon
only sees GitHub's answers to its own requests. On 2026-12-12 three daemons each kept their own reserve of the App
installation's `core` budget (6 750 per hour) on their own figures; the budget reached GitHub's own 0 35 minutes into
the hour and every step - a Review 1 comment among them - waited for the reset.

**Reports** (`agent_hub.github_budgets.store`): each daemon reports every `NEXT_S` seconds, per identity and resource,
GitHub's last word to it (`Word`: limit, remaining, reset) and what it counted and held per lane since its last report;
the hub adds those up per minute (`Count`).

**The view** (`merge`): of each daemon's newest word - younger than `FRESH_S` and of a window that has not ended - the
window of the word GitHub gave last wins (`window_of`, by `Word.seen`; among equally new words the earliest reset)
and, of the words of that window, the limit and remaining of the one that shows the most used (`limit_and_remaining`:
the lowest remaining while the limit stays); the sessions are those of every daemon
in the window. The rates per lane are the requests counted by all daemons in the last `RATE_S`, per hour.

**The answer to a daemon** (`window_for`): the view of the window its own scheduler goes by. A daemon compares its own
word with the hub's view and goes by the one that shows more used (`goes_by_own`, as
`agent_runner.github.quota.Budget.basis`); when that is its own word of another window than the newest one, the hub
answers the view of that window - its most used, its sessions, its floors and the floors that follow it - so the
remaining the daemon compares and the floors it compares it with come from one window. Every other reader of the view
(the platform's view, the monitoring) goes by the newest word's window.

**The floors** (`floors`, decided here, carried out by the daemons): a request of a lane waits while the remaining is
below the floor of its lane.

- `write` (ADR-1051 addendum of 2027-01-02): `WRITE_FLOOR`, only for the hourly budgets of an App installation
  (`has_reserve`), and no other floor is below it: a session's write stops before it spends what the hub keeps for the
  requests a merge or a Ready waits for (`agent_hub.pulls.github_app.writer_class`). Without it a write never waits.
- `read`: the write reserve - what the write lane needs until the reset at its measured rate, plus a margin for what
  the rate does not foresee (a burst of writes, the operations held to a reset): `WRITE_RESERVE_SHARE` (15 %) of the
  limit at the start of the window, falling with the time left to `WRITE_RESERVE_END_SHARE` (5 %) at the reset. Reads
  never use it, so writes never meet GitHub's 0.
- `fair`: the read floor plus what the reads need until the reset at their measured rate, times
  `FAIR_DEMAND_FACTOR` (ADR-1051 addendum of 2026-12-23). Below it a session that spent more than its even part of
  the window waits (the fair share, `agent_runner.github.quota.Budget.hold`); above it the reads' own demand until the
  reset is covered, so no session waits for another one. It is never below `read` and equals it while no read was
  measured; it falls with the time left like the read floor.
- `background`: the read floor plus what the reads need until the reset at their measured rate, at least
  `BACKGROUND_SHARE` (40 %) of the limit. Background work (the conflict watch, the outcome reads) only uses what the
  steps a person waits for leave over in the window, and it is paced: once what it counted in the window reached
  `BACKGROUND_PACE_SHARE` (25 %) of the limit times the part of the window that has passed, its floor is the limit
  until the window has passed further.

`following` are the floors of the next window from its start: the operations held to the reset go on all at once, before
a daemon's next report brings the new window's view.

**The alarm** (`low`): less than `LOW_SHARE` (30 %) of the limit is left while the reset is more than `LOW_BEFORE_S`
(15 minutes) away. A hold of a read or a write in the last `HELD_S` (`View.person_held`) is the hard alarm: a person
waited.

**Webhook alarms** (ADR-1051 section 5): the floors of ADR-798 A1 assume GitHub's webhooks are live; on 2026-12-10 the
DFX App's webhook lost its events and nothing noticed. An executor reads its Apps' `events` (`GET /app`) at its start
and hourly and reports them; an App that does not send every event of `WANTED_EVENTS` is alarmed (`missing_events`). An
executor that follows open pull requests (the CI controller) reports how many each GitHub owner has; an owner with an
active hook and open pull requests whose hook has had no delivery for `HOOK_SILENT_S` (30 minutes) is alarmed
(`silent`).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from agent_hub.webhooks import deliveries

LANES = ("write", "read", "background")
PERSON_LANES = ("write", "read")
BACKGROUND_SHARE = 0.4
WRITE_RESERVE_SHARE = 0.15
WRITE_RESERVE_END_SHARE = 0.05
LOW_SHARE = 0.3
LOW_BEFORE_S = 900.0
FRESH_S = 120.0
"""How long a daemon's newest word counts for the view (a daemon that stopped reporting drops out)."""
VALID_FOR_S = 60
"""How long a daemon goes by a view of the hub; without a newer one it goes by GitHub's word to it alone."""
NEXT_S = 10
"""The period of a daemon's reports."""
RATE_S = 3600.0
"""The time over which the rates of the lanes are measured: a whole window, so the operations held to a reset and
sent all at once count as the demand they are, without making a short burst the rate of the hour."""
BACKGROUND_PACE_SHARE = 0.25
"""Background work spends at most this share of the limit per window, paced over the window (`floors`): on
2026-12-22 it took 1 852 and 2 679 requests within five minutes at the turn of a window, before the reads held to the
reset got theirs."""
WRITE_FLOOR = 300
"""The remaining below which a session's write waits, in points of an installation's window (`floors`, `write`): the
writer's reserve of 200 (`agent_hub.pulls.github_app.PAUSE_BELOW`, where its size is explained) and 100 for what the
executors still send after the budget passed this floor - a step that began writing finishes, and a daemon goes by a
view of up to `NEXT_S`. The sessions spent at most 2 679 points in five minutes (2026-12-22), about 90 in ten
seconds."""
FAIR_DEMAND_FACTOR = 1.25
"""The reads' demand until the reset that the `fair` floor keeps (`floors`), as a multiple of their measured rate. The
rate is measured over the last hour (`RATE_S`) and counts only the reads that were sent: a read the scheduler held is
no demand of the rate until it goes. In the hour from 11:00 UTC on 2026-12-23 (DFX App installation, `core`, 7 850)
365 reads were held next to about 2 300 sent, about 16 % on top of the rate; a quarter (575 on 2 300) covers that and
leaves about 9 % of the rate (about 210 an hour) for a burst."""
HELD_S = 900.0
"""The time over which holds are shown and alarmed."""
BUCKET_S = 60.0
"""The counts are added up per minute."""
HOUR_S = 3600.0
WANTED_EVENTS = deliveries.EVENTS - {"ping"}
"""The events a GitHub App's webhook must send (`agent_hub.webhooks.deliveries.EVENTS`, `ping` is GitHub's test)."""
APP_FRESH_S = 7200.0
"""How long an executor's word on an App's events counts (it reads them at its start and hourly)."""
HOOK_SILENT_S = 1800.0
"""An active hook without a delivery for this long, while its owner has open pull requests, is silent."""


def missing_events(events: Iterable[str]) -> list[str]:
    """The wanted events an App does not send (module docstring, "Webhook alarms")."""
    return sorted(WANTED_EVENTS - set(events))


def silent(last: float, now: float) -> bool:
    """A hook whose last delivery (or, without one, its creation) is more than `HOOK_SILENT_S` ago."""
    return now - last > HOOK_SILENT_S


@dataclass(frozen=True)
class Word:
    """A daemon's newest word on one budget: GitHub's limit, remaining and reset as of its last answer, received by
    the hub at `at` (Unix seconds of the hub's clock)."""

    device: str
    at: float
    limit: int
    remaining: int
    reset: float
    seen: float | None = None
    """When GitHub gave the word (the daemon's `seen`), None while unknown: a daemon repeats its last word in every
    report, so `at` tells when the hub heard it, `seen` how old it is (`merge`)."""


@dataclass(frozen=True)
class Count:
    """What every daemon counted, held and held longest per lane in the minute that starts at `at`, or in several
    minutes from `at` on that `merge` treats alike (`agent_hub.github_budgets.store.VIEW_COUNTS`)."""

    at: float
    counted: Mapping[str, int] = field(default_factory=dict)
    held: Mapping[str, int] = field(default_factory=dict)
    longest: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class View:
    """The merged view of one identity and resource (module docstring)."""

    identity: str
    resource: str
    limit: int
    remaining: int
    reset: float
    sessions: int
    devices: int
    rates: dict[str, float]
    floors: dict[str, int]
    following: dict[str, int]
    low: bool
    held: dict[str, int]
    longest: dict[str, float]

    @property
    def person_held(self) -> bool:
        """A read or a write was held in the last `HELD_S`: the hard alarm."""
        return any(self.held.get(lane, 0) > 0 for lane in PERSON_LANES)

    def answer(self) -> dict[str, object]:
        """The view as the device route answers it (`contracts/api/device-github-budgets.response.json`)."""
        return {
            "identity": self.identity,
            "resource": self.resource,
            "limit": self.limit,
            "remaining": self.remaining,
            "reset": int(self.reset),
            "sessions": self.sessions,
            "floors": dict(self.floors),
            "following": dict(self.following),
            "low": self.low,
        }


def floors(
    limit: int,
    reset: float,
    rates: Mapping[str, float],
    now: float,
    *,
    background_spent: int | None = None,
    reserved: bool = False,
) -> dict[str, int]:
    """The floors of the read and the background lane and the floor of the fair share (`fair`; module docstring).
    `reserved` (`has_reserve`): the floor of a session's writes as well (`write`), and no other floor is below it.
    `background_spent` is what background work counted in this window so far, the minute the window turned in counted
    in full: once it reached its paced share (`BACKGROUND_PACE_SHARE` of the limit times the part of the window that
    has passed, at least a minute's), background waits (its floor is the limit) until the window has passed further, so
    it never takes the budget at the turn of a window before the reads held to the reset. Arithmetic only: no
    statement."""
    left = min(max(reset - now, 0.0) / HOUR_S, 1.0)
    margin = WRITE_RESERVE_END_SHARE + (WRITE_RESERVE_SHARE - WRITE_RESERVE_END_SHARE) * left
    read = math.ceil(limit * margin) + math.ceil(rates.get("write", 0.0) * left)
    reads = rates.get("read", 0.0) * left
    fair = read + math.ceil(reads * FAIR_DEMAND_FACTOR)
    background = max(math.ceil(limit * BACKGROUND_SHARE), read + math.ceil(reads))
    if background_spent is not None:
        passed = max(1.0 - left, BUCKET_S / HOUR_S)
        if background_spent >= math.ceil(limit * BACKGROUND_PACE_SHARE * passed):
            background = max(background, limit)
    found = {"read": read, "fair": fair, "background": background}
    if not reserved:
        return found
    return {"write": WRITE_FLOOR, **{lane: max(floor, WRITE_FLOOR) for lane, floor in found.items()}}


def has_reserve(identity: str, resource: str) -> bool:
    """Whether the hub's merges and Readies spend this budget, so it has the writer's reserve: the two hourly ones of an
    App installation. Never an account, whose token writes no merge of the hub, nor a budget of a few points a minute
    such as `search`."""
    return identity.startswith("installation:") and resource in ("core", "graphql")


def low(limit: int, remaining: int, reset: float, now: float) -> bool:
    """The alarm of a budget that runs low early in its window (module docstring)."""
    return remaining < limit * LOW_SHARE and reset - now > LOW_BEFORE_S


def rates(counts: Sequence[Count], now: float) -> dict[str, float]:
    """The requests per hour of each lane in the last `RATE_S`, over the time the counts cover (at least a minute)."""
    recent = [item for item in counts if 0 <= now - item.at < RATE_S]
    span = min(max(now - min((item.at for item in recent), default=now), BUCKET_S), RATE_S)
    return {lane: sum(item.counted.get(lane, 0) for item in recent) * HOUR_S / span for lane in LANES}


def window_of(words: Sequence[Word]) -> float:
    """The reset of the window the view goes by: the window of the word GitHub gave last (`Word.seen`). GitHub keeps two
    overlapping windows of one budget (observed, not documented by GitHub; on 2026-12-22 resets 16:19 and 16:57 of the
    same installation were reported at once, and on 2026-12-24 the windows reset at about :20 and :58 of the hour); both
    count the same calls, and the one that binds is the one with the most used. A daemon keeps the word of the binding
    window (`agent_runner.github.quota.Budget.note`) and is answered the view of the window it goes by (`window_for`).
    A `Word` built without `seen` counts as given when the hub heard it (every report and
    `hub.github_budget_word.seen_at` carry it); among equally new words the earliest reset wins, as before."""
    newest = max(words, key=lambda item: (item.seen if item.seen is not None else item.at, -item.reset))
    return newest.reset


def limit_and_remaining(window: Sequence[Word]) -> tuple[int, int]:
    """GitHub's limit and remaining of one window's words, both of the word that shows the most used (`limit -
    remaining`; of equally used ones the newer reading, `Word.seen` or else the hub's receipt, and then the higher
    limit: a 304 counts nothing, so the first answer after a raise shows the same used as the last word before it, and
    that older word must not win). What was used in a window only grows, also when the limit
    changes: an App installation's limit grows with its repositories and users, GitHub keeps what was used and answers
    the new limit less it. So the word with the most used is the newest reading, and its limit and remaining belong to
    one answer of GitHub. Pairing the highest limit of one word with the lowest remaining of another took the remaining
    of the old limit for the new one (5 000 with 200 left next to 7 850 with 3 040 left: 7 850 with 200), and the floors
    held every read. While the limit stays, this is the lowest remaining."""
    newest = max(
        window,
        key=lambda item: (item.limit - item.remaining, item.seen if item.seen is not None else item.at, item.limit),
    )
    return newest.limit, newest.remaining


def goes_by_own(own: Word, limit: int, remaining: int, now: float) -> bool:
    """Whether a daemon's scheduler goes by its own word `own` rather than by a view of the hub with `limit` and
    `remaining`, as `agent_runner.github.quota.Budget.basis` decides when the view has just arrived (nothing spent
    since): its own word counts while its window has not ended and its limit is not 0 (its condition on the own word),
    and the view's figures win only when they show more used, or as much with a higher limit (its comparison of the
    two). A test pins both against one table of cases (`tests/platform/hub/test_github_budgets_one_window.py`)."""
    if own.limit <= 0 or own.reset <= now:
        return False
    used, mine = limit - remaining, own.limit - own.remaining
    return not (used > mine or (used == mine and limit > own.limit))


def fresh(words: Sequence[Word], now: float) -> list[Word]:
    """The words a view goes by: received within `FRESH_S`, of a window that has not ended and with a limit."""
    return [item for item in words if 0 <= now - item.at <= FRESH_S and item.reset > now and item.limit > 0]


def window_for(words: Sequence[Word], now: float, own: Word | None = None) -> float | None:
    """The window of the view answered to a daemon whose own word is `own` (ADR-1051 addendum of 2026-12-24): the
    window of the newest word (`window_of`), unless the daemon's scheduler would go by its own word of another window
    against that view (`goes_by_own`) - then the window of its own word, so the remaining and the floors it compares
    come from one window. None while no word is `fresh`; without `own` always the newest word's window."""
    current = fresh(words, now)
    if not current:
        return None
    newest = window_of(current)
    if own is None or own.reset == newest:
        return newest
    limit, remaining = limit_and_remaining([item for item in current if item.reset == newest])
    return own.reset if goes_by_own(own, limit, remaining, now) else newest


def spent_after(reset: float) -> float:
    """The time after which a minute counts in the window that ends at `reset`. Every minute that overlaps the window
    counts in full: a window turns at any second, the minute it turns in too."""
    return reset - HOUR_S - BUCKET_S


def merge(
    identity: str,
    resource: str,
    words: Sequence[Word],
    counts: Sequence[Count],
    *,
    sessions: int,
    now: float,
    own: Word | None = None,
) -> View | None:
    """The view of one identity and resource (module docstring) from the daemons' newest words and the counts of the
    last `max(RATE_S, HELD_S)`; None while no daemon named a window that has not ended within `FRESH_S`.
    `own`: the word of the daemon the view is answered to (`window_for`); in its own window it counts with the other
    words of that window, so the view carries the most used any daemon named there (`limit_and_remaining`)."""
    current = fresh(words, now)
    reset = window_for(current, now, own)
    if reset is None:
        return None
    window = [item for item in current if item.reset == reset]
    if own is not None and own.reset == reset and own.limit > 0:
        window.append(own)  # always counted in its window: the device's row may hold its other reporter's later word
    limit, remaining = limit_and_remaining(window)
    measured = rates(counts, now)
    spent = sum(item.counted.get("background", 0) for item in counts if spent_after(reset) < item.at <= now)
    shown = [item for item in counts if 0 <= now - item.at < HELD_S]
    held = {lane: sum(item.held.get(lane, 0) for item in shown) for lane in LANES}
    longest = {lane: max((float(item.longest.get(lane, 0.0)) for item in shown), default=0.0) for lane in LANES}
    reserved = has_reserve(identity, resource)
    return View(
        identity=identity,
        resource=resource,
        limit=limit,
        remaining=remaining,
        reset=reset,
        sessions=sessions,
        devices=len({item.device for item in current}),
        rates=measured,
        floors=floors(limit, reset, measured, now, background_spent=spent, reserved=reserved),
        following=floors(limit, reset + HOUR_S, measured, reset, background_spent=0, reserved=reserved),
        low=low(limit, remaining, reset, now),
        held=held,
        longest=longest,
    )
