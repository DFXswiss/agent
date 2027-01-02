"""The GitHub quota over time: the share of the hourly `core` quota left, one line per identity (ADR-1914).

`GET /v1/platform/github-quota?range=<id>&after=<next_after>&to=<time>` answers the chart "GitHub quota" of the
organization's page: per GitHub identity the platform uses (an App installation, an App's own bucket, an account, a
token) the lowest share of its hourly quota that was left in each step of the window, in percent.

**The window** is the one of `RANGES` that ends with the step holding the last pass of the job `github_budgets.quota`
(`monitoring.read.range_window`), ten seconds ago at most while the job runs: the pass finds the identities the window
shows, so an answer has the window and the identities of one pass, and a step that begins before the next pass, or a job
that stands still, leaves no line without a value or a hold (`window`). Before the first pass the hub's clock counts.
Ranges up to a day are read from the minutes (`hub.github_budget_count`), longer ones from the hours
(`hub.github_budget_hour`).

**A step's value** is the lowest share left that a word of GitHub named in it, so a quota that was used up for one
minute of a six-hour step reads as 0. Four rules keep it honest:

- Only an hour that holds a word whose window touched it (`limit_live`) has a value; without one the step is null - no
  request told the platform the quota in that time -, never 0 and never 100.
- A minute has the share of the words whose window had not ended (`share_min`): an idle executor keeps reporting the
  word of a window that ended, so a quota at 0 before its reset is not at 0 after it. A minute from before that column
  (`limit_live` null) never shows more used than its hour, which leaves such words out (`store.touches`); a later word
  that reaches such a minute only ever lowers it.
- An hour in which no minute of an identity has a live word takes what the hub's own clients saw in it
  (`hub_share_min`), in every step of it, since `store.record_hub` counts per hour alone. An idle executor that repeats
  the word of an ended window neither hides that nor names a share: without a word of the hub such an hour stays null.
  An hour without any minute is the hub's alone and has its value. An hour with a live minute is read from its minutes.
- An hour keeps the lowest share left (`share_min`), not only its word with the highest consumption, so a quota that was
  used up stays 0 when GitHub raises the limit within the hour.

**The current figure** (`now`) is the executors' merged view (`store.views`) or the hub's own newest word
(`hub.github_hub_word`), whichever shows more used: the remaining of the live window and its reset; null while neither
has a live word, and from the reset of that window on. `scarcest` names the identity with the smallest current share of
all identities, before its rounding.

**The free share** (`free`) is the headline of the section: the product of the free shares of all identities with a live
word, as the one figure of a subscription is the product of what is left of its windows (ADR-091 section 3). Its factors
are the shares of the same current figures as `now` and `scarcest`, each before its rounding, and only the product is
rounded (`percent`), so the headline follows from the rows. Every identity counts alike, whatever its limit: one that is
used up makes the figure 0, and nothing else does (`product`). An identity without a live word is no factor. Beside it
stand the limits and what is left of them added up (`limit`, `remaining`), for information alone and never the source of
the share, how many identities have a live word (`live`), how many of them are usable now (`usable`: something is left
and the hub's floor of the read lane lets a read go, below which an executor holds it, `view.floors`; what background
work alone waits for makes no identity unusable) and when the scarcest one is full again.

**Held requests** (`held`) are the requests the platform kept back for the quota in the window, all lanes; over the
hours the first and the last one count whole. The minutes know only the executors' holds; what an hour holds beyond its
minutes are the hub's own, which count with that hour. `Quota.held` is the sum over all identities.

**The figures of all identities are kept, never computed per request** (E-87, ADR-1191 section 4): their number has no
bound. `held` adds the kept totals per hour and per minute (`hub.github_held_total`): the trigger
`github_budget_hour_kept` adds each change of an hour's holds, and the fold those of a report in its minute, so a
total follows a report as the hour does, within seconds. `scarcest` and `free` are what the job `github_budgets.quota`
found within the last ten seconds (`hub.github_quota_scarcest`), and so is each identity's own current figure with its
name (`hub.github_quota_row`). A request reads the rows of its page by an index and the hours and minutes of those
alone; a client sorts, adds and compares nothing (E-101).

**The order is kept in generations** (`hub.github_quota_order`, `hub.github_quota_page`): which identities each period
shows, by what is left (`scarcest`: the share before its rounding, the identity breaking a tie, those without a live
window last) and by name (`name`). A period shows an identity with a value or a held request in it, exactly
(`_seen`): the chart, the overview and the full list have the same ones. A pass writes a new generation only when one of
these orders changed, and a replaced one stays for `GENERATION_KEPT`. The first page of a read takes the newest and
`next_after` names it with the place the page ended at (`Cursor`), so every page of one read is of one order, however
long it takes and whatever is renamed, moves or joins meanwhile. A page of a generation that is gone is refused
(`Gone`), and the client starts again. A generation holds the first and the last pass that found it (`kept_at`,
`confirmed_at`), and so the windows it is the order of. The figures beside the order are the current ones on every
page.

**Whether the kept figures are the current ones** (`kept`): `as_of` is the time of the last pass and `state` one of

- `current`: a pass of the last `KEPT_FOR` found live windows and none of them has ended since. Only then the answer has
  `scarcest` and `free`;
- `none`: such a pass found no identity with a live window;
- `renewing`: a window that the kept figures count ended since the pass, so they are no longer the current ones; the
  next pass, ten seconds later at most, works them out again;
- `behind`: no pass kept them for `KEPT_FOR`: the job stands still.

The pass keeps each state with the time it ends (`hub.github_quota_phase`), and a request selects the one of its moment;
`valid_until` is that end and `then` the state that follows, both null for `behind`, which only a pass ends. So a
client never takes a figure that is no longer kept for the current one, nor for the word that no identity has a live
window. An identity's own window that ended is null in its row at once; the rows keep their order until the next pass.

**In pages** of at most `PAGE` identities in their order by name (installations, Apps, accounts, tokens); no identity is
ever left out, however many there are and whatever the others have left. `held`, `scarcest`, `free`, `kept` and
`overview` are those of all identities on every page. The next page names the window of the first one (`to`), so a pass
between two pages moves no page; a `to` its generation is not the order of is refused (`NoWindow`).

**The rows without a chart**: `overview` is the first `OVERVIEW` identities of the window, the scarcest first and those
without a live window last, and whether more follow.
`GET /v1/platform/github-quota/identities?range=<id>&sort=<order>&after=<next_after>` answers all of them in pages of
`ROWS`, in that order (`scarcest`) or by name (`name`) (`identities`).

**One snapshot**: a pass writes all of this in one transaction and a request reads it in one snapshot
(`agent_hub.db.snapshot`), so the headline, its state, the order and the rows of a first page are of one pass. A later
page has the order and the window of the first one, and the headline, its state and each identity's current figure of
the newest pass of its own snapshot: `kept` speaks of these figures alone, never of the order.

**The names** (`names`): an installation is named by its App's slug and the GitHub account it is installed on, an
account by its login, both from what the hub holds already (`hub.github_app`, `hub.gh_repo`, `hub.gh_pull`); what the
hub cannot name stays null and the client writes the kind with the ID. Nothing is read at GitHub. The job looks them up
with the current figures, no request does.

Every statement reaches its rows through a primary key, so the read of 90 days costs the hours of `core` and not those
of every resource (ADR-1191: the request and each statement within its maximum). The job's statements name at most
`CHUNK` identities or `SLICES` slices each, so more identities make a pass longer and no statement of it.
"""

from __future__ import annotations

import hashlib
import math
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple

from agent_hub.dfx_app import identity as dfx_app
from agent_hub.github_budgets import store, view
from agent_hub.monitoring.read import range_window

RESOURCE = "core"
HOUR_S = 3600
RANGES = {
    "1h": (3600, 60),
    "5h": (18_000, 300),
    "24h": (86_400, 300),
    "7d": (604_800, 3600),
    "30d": (2_592_000, 7200),
    "90d": (7_776_000, 21_600),
}
"""The ranges of the section "Model availability": id -> (length, step) in seconds. A step below an hour reads the
minutes, the others the hours; at most `MAX_STEPS` steps."""
MAX_STEPS = 360
PAGE = 16
"""The identities of one page: the read of a day costs up to 1,440 minutes each, and every request holds its maximum
with as many (ADR-1191, `test_github_quota_read_timing`)."""
OVERVIEW = 10
"""The identities of the overview: a list on a page of the organization shows ten and leads to the full one (E-39)."""
ROWS = 100
"""The identities of one page of the full list, which reads one kept row each."""
CHUNK = 200
"""The identities one statement of the job's pass names, so each statement stays within the bound (E-87)."""
SLICE = 100
"""The identities of one row of the kept order (`hub.github_quota_page`)."""
SLICES = 50
"""The rows of the kept order one statement of the job writes."""
SLICES_REMOVED = 500
"""The rows of replaced orders one statement of the job removes."""
GENERATION_KEPT = timedelta(minutes=5)
"""How long a replaced order stays for the reads that began with it: far longer than one takes, and at a pass every ten
seconds at most 31 generations of it."""
Sort = Literal["scarcest", "name"]
State = Literal["current", "none", "renewing", "behind"]
CURSOR_PATTERN = r"^[0-9]{1,16}[.][0-9]{1,9}$"
"""`next_after`: the generation and the place in it (`Cursor`)."""

OWN_APP = dfx_app.load()
"""The platform's own App (`dfx_app.json`), read and checked once when the hub starts and never in a request: the file
is part of the hub's image (E-87)."""

_HELD = "{0}.held_write + {0}.held_read + {0}.held_background"
_LEFT = "GREATEST(LEAST({0}, 1), 0)"

LISTED = (
    "SELECT identity, last_hour FROM hub.github_quota_identity"
    " WHERE resource = %s AND identity > %s ORDER BY identity LIMIT %s"
)
"""The next chunk of the identities, each with its newest hour with a live word or a held request (`last_hour`, kept by
the trigger `github_budget_hour_kept`), for the job alone."""

FIGURES = (
    "SELECT r.identity, r.app, r.account, w.rate_limit, w.remaining, w.free_percent, w.reset_at"
    " FROM unnest(%s::text[]) WITH ORDINALITY AS n(identity, position)"
    " JOIN hub.github_quota_row r ON r.resource = %s AND r.identity = n.identity"
    " LEFT JOIN LATERAL (SELECT r.rate_limit, r.remaining, r.free_percent, r.reset_at WHERE r.reset_at > %s) w ON true"
    " ORDER BY n.position"
)
"""The kept rows of the identities of a page, in its order, each with its window while that lasts."""
ROWS_UPSERT = (
    "INSERT INTO hub.github_quota_row AS k (resource, identity, app, account, rate_limit, remaining, free_percent,"
    " reset_at)"
    " SELECT %s, n.* FROM unnest(%s::text[], %s::text[], %s::text[], %s::int[], %s::int[], %s::float8[],"
    " %s::timestamptz[]) AS n"
    " ON CONFLICT (resource, identity) DO UPDATE SET app = EXCLUDED.app, account = EXCLUDED.account,"
    " rate_limit = EXCLUDED.rate_limit, remaining = EXCLUDED.remaining, free_percent = EXCLUDED.free_percent,"
    " reset_at = EXCLUDED.reset_at"
    " WHERE (k.app, k.account, k.rate_limit, k.remaining, k.free_percent, k.reset_at)"
    " IS DISTINCT FROM (EXCLUDED.app, EXCLUDED.account, EXCLUDED.rate_limit, EXCLUDED.remaining,"
    " EXCLUDED.free_percent, EXCLUDED.reset_at)"
)
"""The rows of a chunk of identities; one that did not change is not written."""
NO_WINDOW = 2.0
"""Where an identity without a live window stands by what is left: after every share, 0 to 1."""

NEWEST = (
    "SELECT generation, kept_at, confirmed_at, digest FROM hub.github_quota_order"
    " WHERE resource = %s ORDER BY generation DESC LIMIT 1"
)
"""The newest generation of the kept order."""
PINNED = "SELECT generation, kept_at, confirmed_at FROM hub.github_quota_order WHERE resource = %s AND generation = %s"
"""The generation a page names, none when it is gone."""
PAGES = (
    "SELECT identities FROM hub.github_quota_page"
    " WHERE resource = %s AND generation = %s AND range_id = %s AND sort = %s AND page BETWEEN %s AND %s ORDER BY page"
)
"""The slices of the kept order that hold a page, two at most."""
REPLACED = "UPDATE hub.github_quota_order SET replaced_at = %s WHERE resource = %s AND generation = %s"
CONFIRMED = "UPDATE hub.github_quota_order SET confirmed_at = %s WHERE resource = %s AND generation = %s"
"""A pass that found the newest generation again."""
ORDER_INSERT = (
    "INSERT INTO hub.github_quota_order (resource, generation, digest, kept_at, confirmed_at)"
    " VALUES (%s, %s, %s, %s, %s)"
)
PAGES_INSERT = (
    "INSERT INTO hub.github_quota_page (resource, generation, range_id, sort, page, identities)"
    " SELECT %s, %s, n.range_id, n.sort, n.page, string_to_array(n.listed, ' ')"
    " FROM unnest(%s::text[], %s::text[], %s::int[], %s::text[]) AS n(range_id, sort, page, listed)"
)
"""Slices of a new generation; an identity holds no space."""
ORDERS_REMOVED = "DELETE FROM hub.github_quota_order WHERE resource = %s AND replaced_at < %s"
"""The generations no read may hold any more; from then on a page that names one is refused."""
PAGES_REMOVED = (
    "DELETE FROM hub.github_quota_page WHERE ctid = ANY(ARRAY(SELECT ctid FROM hub.github_quota_page"
    " WHERE resource = %s AND generation < (SELECT min(generation) FROM hub.github_quota_order WHERE resource = %s)"
    " ORDER BY resource, generation, range_id, sort, page LIMIT %s))"
)
"""The slices older than every kept generation, at most `SLICES_REMOVED` of them."""

HOURS = (
    "SELECT n.position, floor(extract(epoch FROM h.hour - %s) / %s)::int AS step,"
    # LEAST passes over NULL: an hour from before `share_min` has its kept word alone
    " min(LEAST(h.share_min, " + _LEFT.format("h.remaining_min::float8 / h.rate_limit") + "))"
    " FILTER (WHERE h.limit_live),"
    " sum(" + _HELD.format("h") + ")::bigint, min(h.hub_share_min)"
    " FROM unnest(%s::text[]) WITH ORDINALITY AS n(identity, position)"
    " JOIN hub.github_budget_hour h ON h.identity = n.identity AND h.resource = %s AND h.hour >= %s AND h.hour < %s"
    " GROUP BY 1, 2"
)
"""Per identity and step the lowest share left of its hours, their held requests and the lowest share the hub's own
clients saw, by the primary key."""

MINUTES = (
    "SELECT n.position, floor(extract(epoch FROM c.minute - %s) / %s)::int AS step,"
    # a row from before `share_min` shows no more used than the word its hour keeps (module docstring); LEAST passes
    # over NULL: the words that reached such a row later have their share in `share_min`
    " min(CASE WHEN c.limit_live IS NOT NULL THEN c.share_min ELSE LEAST(c.share_min, CASE WHEN h.limit_live THEN "
    + _LEFT.format("1 - LEAST(c.rate_limit - c.remaining_min, h.rate_limit - h.remaining_min)::float8 / c.rate_limit")
    + " END) END),"
    " sum(" + _HELD.format("c") + ")::bigint, NULL"
    " FROM unnest(%s::text[]) WITH ORDINALITY AS n(identity, position)"
    " JOIN hub.github_budget_count c ON c.identity = n.identity AND c.resource = %s"
    " AND c.minute >= %s AND c.minute < %s"
    " LEFT JOIN hub.github_budget_hour h ON h.identity = c.identity AND h.resource = c.resource"
    " AND h.hour = date_trunc('hour', c.minute, 'UTC')"
    " GROUP BY 1, 2"
)
"""As `HOURS`, from the minutes, each beside its hour; the hub writes no minute."""

SEEN = (
    "SELECT n.identity, h.hour,"
    # the hub's own holds, or its word (without a minute the hour's) where no minute has a live one: the whole hour
    " CASE WHEN h.held > COALESCE(m.held, 0) OR (m.live IS NULL"
    " AND (h.hub_share_min IS NOT NULL OR (h.limit_live AND m.held IS NULL)))"
    " THEN h.hour + interval '59 minutes' ELSE m.shown END"
    " FROM unnest(%s::text[], %s::timestamptz[]) AS n(identity, before)"
    " JOIN LATERAL (SELECT b.hour, b.limit_live, b.hub_share_min, " + _HELD.format("b") + " AS held"
    " FROM hub.github_budget_hour b WHERE b.identity = n.identity AND b.resource = %s AND b.hour >= %s"
    " AND b.hour < n.before AND (b.limit_live OR " + _HELD.format("b") + " > 0) ORDER BY b.hour DESC LIMIT 1) h ON true"
    " LEFT JOIN LATERAL (SELECT max(c.minute) FILTER (WHERE c.live) AS live,"
    " max(c.minute) FILTER (WHERE c.live OR c.held > 0) AS shown, sum(c.held) AS held"
    " FROM (SELECT a.minute, " + _HELD.format("a") + " AS held,"
    " a.share_min IS NOT NULL OR (a.limit_live IS NULL AND h.limit_live) AS live"
    " FROM hub.github_budget_count a WHERE a.identity = n.identity AND a.resource = %s"
    " AND a.minute >= h.hour AND a.minute < h.hour + interval '1 hour') c) m ON true"
)
"""Per identity its newest hour before a time with a live word or a held request, and the newest minute in it that a
range read from the minutes shows (`MINUTES` and `_by_minutes`), null when such a range shows nothing of the hour."""

HELD_BY_HOURS = (
    "SELECT COALESCE(sum(held), 0)::bigint FROM hub.github_held_total"
    " WHERE resource = %(resource)s AND seconds = 3600 AND start >= %(start)s AND start < %(end)s"
)
"""The held requests of all identities over the hours of the window: at most 2,160 kept totals for 90 days, whatever
the number of identities."""
HELD_BY_MINUTES = (
    "WITH m AS (SELECT date_trunc('hour', start, 'UTC') AS hour, sum(held) AS known,"
    " COALESCE(sum(held) FILTER (WHERE start >= %(start)s AND start < %(end)s), 0) AS inside"
    " FROM hub.github_held_total WHERE resource = %(resource)s AND seconds = 60"
    " AND start >= %(begun)s AND start < %(over)s GROUP BY 1)"
    " SELECT COALESCE(sum(COALESCE(m.inside, 0) + h.held - COALESCE(m.known, 0)), 0)::bigint"
    " FROM hub.github_held_total h LEFT JOIN m ON m.hour = h.start"
    " WHERE h.resource = %(resource)s AND h.seconds = 3600 AND h.start >= %(begun)s AND h.start < %(end)s"
)
"""The held requests of all identities in a window read from the minutes, as the lines count theirs (`_by_minutes`):
those of the minutes inside it and, whole, what each of its hours holds beyond its minutes, the hub's own. An hour's
total and its minutes' are written in one transaction, so an hour never has less than its minutes. At most 1,500 kept
totals for a day, whatever the number of identities."""

KEPT = (
    "SELECT s.written_at, p.state, p.ends_at, p.follows, s.identity, s.rate_limit, s.remaining, s.free_percent,"
    " s.usable, s.live, s.reset_at FROM hub.github_quota_scarcest s LEFT JOIN LATERAL (SELECT f.state, f.ends_at,"
    " lead(f.state) OVER (ORDER BY f.ends_at) AS follows"
    " FROM hub.github_quota_phase f WHERE f.resource = s.resource AND (f.ends_at > %s OR f.ends_at IS NULL)"
    " ORDER BY f.ends_at LIMIT 1) p ON true WHERE s.resource = %s"
)
"""The figures of all identities as the last pass kept them, with the state of the moment, its end and the state after
it: the kept one that ends first after the moment, and the next."""
KEPT_UPSERT = (
    "INSERT INTO hub.github_quota_scarcest"
    " (resource, identity, reset_at, written_at, rate_limit, remaining, free_percent, usable, live)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (resource) DO UPDATE SET identity = EXCLUDED.identity, reset_at = EXCLUDED.reset_at,"
    " written_at = EXCLUDED.written_at, rate_limit = EXCLUDED.rate_limit, remaining = EXCLUDED.remaining,"
    " free_percent = EXCLUDED.free_percent, usable = EXCLUDED.usable, live = EXCLUDED.live"
)
"""The current figures of all identities, one row, written by every pass."""
PHASES_REMOVED = "DELETE FROM hub.github_quota_phase WHERE resource = %s"
PHASES_INSERT = (
    "INSERT INTO hub.github_quota_phase (resource, state, ends_at)"
    " SELECT %s, n.state, n.ends_at FROM unnest(%s::text[], %s::timestamptz[]) AS n(state, ends_at)"
)
"""The states of the kept figures from a pass on, each with its end."""
KEPT_FOR = timedelta(seconds=view.VALID_FOR_S)
"""How long the figures of a pass stand while no newer one follows: as long as an executor goes by a view."""

APPS = (
    "SELECT a.slug, a.app_id, i.installation_id, i.account_id FROM hub.github_app a"
    " LEFT JOIN LATERAL ("
    " SELECT a.installation_id, a.account_id"
    " UNION ALL SELECT a.head_read_installation_id, a.head_read_account_id"
    " UNION ALL SELECT (f ->> 'installation_id')::bigint, (f ->> 'account_id')::bigint"
    " FROM jsonb_array_elements(a.further_installations) f) i ON true"
    " WHERE a.app_id = ANY(%s::bigint[]) OR i.installation_id = ANY(%s::bigint[])"
)
"""The Apps and installations of the organizations' company records (one row per App) that the window names."""

LOGINS = (
    "SELECT n.id, COALESCE("
    "(SELECT r.owner_login FROM hub.gh_repo r WHERE r.owner_id = n.id ORDER BY r.as_of DESC LIMIT 1),"
    " (SELECT p.author_login FROM hub.gh_pull p WHERE p.author_id = n.id ORDER BY p.id DESC LIMIT 1))"
    " FROM unnest(%s::bigint[]) AS n(id)"
)
"""The login of a GitHub account: as the owner of a repository of the mirror, else as the author of its newest pull
request (`gh_pull_author`)."""


@dataclass(frozen=True)
class Name:
    """What the hub knows an identity by: `kind` (`installation`, `app`, `account`, `key`), the App's slug and the
    login of the GitHub account, each null when unknown."""

    kind: str
    app: str | None = None
    account: str | None = None


@dataclass(frozen=True)
class Now:
    """The live window of an identity: GitHub's limit, what is left of it, the share in percent and the reset."""

    limit: int
    remaining: int
    percent: float
    reset: datetime


@dataclass(frozen=True)
class Word(Now):
    """A live window as the job finds it, with whether a read may use it now (module docstring, "The free share")."""

    usable: bool

    @property
    def left(self) -> int:
        """What is left of the limit, never more than the limit."""
        return min(self.remaining, self.limit)

    @property
    def share(self) -> float:
        """The share left before its rounding, 0 to 1."""
        return max(self.left / self.limit, 0.0)


@dataclass(frozen=True)
class Free:
    """The free share of all identities with a live word (module docstring): `percent` is the product of their shares,
    `limit` and `remaining` are plain sums for information and not its source; how many identities are usable of how
    many with a live word, and the reset of the scarcest one."""

    limit: int
    remaining: int
    percent: float
    usable: int
    live: int
    reset: datetime


@dataclass(frozen=True)
class Kept:
    """Whether the kept figures are the current ones, when a pass last wrote them, until when the state holds and which
    one follows it (module docstring)."""

    state: State
    as_of: datetime | None
    until: datetime | None
    then: State | None


class Gone(Exception):
    """The generation of the order a page names is no longer kept: the read starts again."""


class NoWindow(Exception):
    """The time a page names as the end of its window is none its order was found for."""


class Cursor(NamedTuple):
    """The place a page begins at: a generation of the kept order and the number of identities before it."""

    generation: int
    position: int

    @classmethod
    def of(cls, text: str) -> Cursor:
        """The cursor of a `next_after` (`CURSOR_PATTERN`)."""
        generation, _, position = text.partition(".")
        return cls(int(generation), int(position))

    def __str__(self) -> str:
        return f"{self.generation}.{self.position}"


class Order(NamedTuple):
    """The place a page begins at in a kept generation, and the first and the last pass that found this generation."""

    begins: Cursor
    kept: datetime
    confirmed: datetime


@dataclass(frozen=True)
class Row:
    """One identity as the job kept it: its name and its current figure, null once that window ended."""

    identity: str
    name: Name
    now: Now | None


@dataclass(frozen=True)
class Line:
    """One identity of the chart: its row, its held requests and its value per step in percent."""

    row: Row
    held: int
    values: list[float | None]


@dataclass(frozen=True)
class Rows:
    """Identities in a kept order, `following` the place of the next ones while others follow them, and whether the
    figures are the current ones."""

    kept: Kept
    rows: list[Row]
    following: Cursor | None


@dataclass(frozen=True)
class Quota:
    """The answer of the route (module docstring)."""

    start: datetime
    end: datetime
    step: int
    lines: list[Line]
    held: int
    """The held requests of all identities, those of the other pages included."""
    scarcest: str | None
    """The identity with the smallest current share of all, the first of equal ones, as the job kept it; null unless
    `overview.kept` is `current`."""
    free: Free | None
    """The free share of all identities, as the job kept it; null unless `overview.kept` is `current`."""
    overview: Rows
    """The first `OVERVIEW` identities of the window, the scarcest first."""
    following: Cursor | None
    """The place of the next page while more identities follow."""

    @property
    def times(self) -> list[int]:
        """The start of every step in Unix seconds."""
        begun = int(self.start.timestamp())
        return list(range(begun, int(self.end.timestamp()), self.step))


def percent(share: float) -> float:
    """A share in percent with one decimal; one that is not used up never reads as 0, so 0 always means none left."""
    found = round(share * 100, 1)
    return 0.1 if found == 0 and share > 0 else found


def product(shares: Iterable[float]) -> float:
    """The product of shares from 0 to 1, 0 exactly when one of them is: with very many of them it is smaller than a
    float can hold, and then it is the smallest one instead."""
    factors = list(shares)
    return max(math.prod(factors), sys.float_info.min) if all(factors) else 0.0


def names(connection: Any, identities: Iterable[str]) -> dict[str, Name]:
    """The name of each identity (module docstring), at most two statements."""
    listed = list(identities)
    numbers: dict[str, list[int]] = {"installation": [], "app": [], "account": []}
    for identity in listed:
        kind, _, number = identity.partition(":")
        if kind in numbers and int(number) < 2**63:
            numbers[kind].append(int(number))
    slugs: dict[int, str] = {}
    installed: dict[int, tuple[str, int | None]] = {}
    if numbers["app"] or numbers["installation"]:
        slugs[OWN_APP.app_id] = OWN_APP.slug
        rows = connection.execute(APPS, (numbers["app"], numbers["installation"])).fetchall()
        for slug, app_id, installation, account in rows:
            slugs[int(app_id)] = str(slug)
            if installation is not None:
                installed[int(installation)] = (str(slug), None if account is None else int(account))
    accounts = {*numbers["account"], *(account for _slug, account in installed.values() if account is not None)}
    logins: dict[int, str | None] = {}
    if accounts:
        logins = {int(row[0]): row[1] for row in connection.execute(LOGINS, (sorted(accounts),)).fetchall()}
    found: dict[str, Name] = {}
    for identity in listed:
        kind, _, number = identity.partition(":")
        if kind == "installation":
            app, account = installed.get(int(number), (None, None))
            found[identity] = Name(kind, app, None if account is None else logins.get(account))
        elif kind == "app":
            found[identity] = Name(kind, slugs.get(int(number)))
        elif kind == "account":
            found[identity] = Name(kind, account=logins.get(int(number)))
        else:
            found[identity] = Name(kind)
    return found


_ORDER = {"installation": 0, "app": 1, "account": 2, "key": 3}


def place(identity: str, name: Name) -> str:
    """The place by name: installations, Apps, accounts, tokens, each by the account and the App, one without a name
    last. A line keeps its place and colour from read to read. The space is below every character of a name, so the
    text, compared byte by byte, orders as its parts do."""
    return f"{_ORDER[name.kind]} {name.account or '~'} {name.app or '~'} {identity}"


@dataclass
class _Steps:
    """The shares and the held requests of one identity by step: `held` has every step with a row, `shares` only those
    with a live word, `own` the hours with a word of the hub's own clients."""

    shares: dict[int, float] = field(default_factory=dict)
    held: dict[int, int] = field(default_factory=dict)
    own: dict[int, float] = field(default_factory=dict)

    @property
    def held_sum(self) -> int:
        return sum(self.held.values())


def _steps(
    connection: Any, statement: str, identities: Sequence[str], *, start: datetime, end: datetime, step: int
) -> dict[str, _Steps]:
    found: dict[str, _Steps] = {}
    rows = connection.execute(statement, (start, step, list(identities), RESOURCE, start, end)).fetchall()
    for position, index, share, held, own in rows:
        steps = found.setdefault(identities[int(position) - 1], _Steps())
        steps.held[int(index)] = int(held)
        if share is not None:
            steps.shares[int(index)] = float(share)
        if own is not None:
            steps.own[int(index)] = float(own)
    return found


def _by_minutes(
    connection: Any, identities: Sequence[str], start: datetime, end: datetime, step: int
) -> dict[str, _Steps]:
    """The steps of a range below an hour's step: from the minutes, and in an hour without a live minute of the identity
    from what the hub saw in the hour, or from the hour itself when it has no minute at all (module docstring). Both are
    read from the start of the first hour, so an hour whose live minutes all lie before the window counts as told by
    them, and to the end of the last one, which the window may cut (`window`); the steps outside the window are left out
    at the end. A live minute after the window tells nothing of it: what the hub saw stays, as the pass found it."""
    begun = _hour(start)
    before, per_hour = int((start - begun).total_seconds()) // step, HOUR_S // step
    count = int((end - begun).total_seconds()) // step
    minutes = _steps(
        connection,
        MINUTES,
        identities,
        start=begun,
        end=_hour(end - timedelta(seconds=1)) + timedelta(hours=1),
        step=step,
    )
    hours = _steps(connection, HOURS, identities, start=begun, end=end, step=HOUR_S)
    found: dict[str, _Steps] = {}
    for identity in identities:
        told, whole = minutes.get(identity, _Steps()), hours.get(identity, _Steps())
        live = {index // per_hour for index in told.shares if index < count}
        heard = {index // per_hour for index in told.held}
        shares = {index - before: share for index, share in told.shares.items() if before <= index < count}
        for hour in whole.held.keys() - live:
            share = whole.own.get(hour, None if hour in heard else whole.shares.get(hour))
            if share is not None:
                for index in range(max(hour * per_hour, before), min((hour + 1) * per_hour, count)):
                    shares[index - before] = share
        held = {index - before: number for index, number in told.held.items() if before <= index < count}
        for hour, number in whole.held.items():  # the hub's own holds, at the first step of the hour in the window
            by_minutes = sum(told.held.get(index, 0) for index in range(hour * per_hour, (hour + 1) * per_hour))
            first = max(hour * per_hour - before, 0)
            held[first] = held.get(first, 0) + max(number - by_minutes, 0)
        found[identity] = _Steps(shares, held)
    return found


def _hour(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


def _now(connection: Any, now: datetime, identities: Iterable[str]) -> Mapping[str, Word]:
    """The current figure of each identity with a live word (module docstring)."""
    listed = list(identities)
    merged = store.views(connection, now, [(identity, RESOURCE) for identity in listed])
    found = {one.identity: (one.limit, one.remaining, datetime.fromtimestamp(one.reset, UTC)) for one in merged}
    # the floor below which an executor holds a read; an identity the hub alone uses has none
    floors = {one.identity: one.floors["read"] for one in merged}
    for identity, limit, remaining, reset in connection.execute(store.HUB_WORDS, (listed, RESOURCE, now)).fetchall():
        kept = found.get(identity)
        if kept is None or limit - remaining > kept[0] - kept[1]:
            found[identity] = (int(limit), int(remaining), reset)
    return {
        identity: Word(
            limit,
            remaining,
            percent(max(min(remaining / limit, 1.0), 0.0)),
            reset,
            usable=remaining >= max(floors.get(identity, 0), 1),
        )
        for identity, (limit, remaining, reset) in found.items()
    }


def window(
    range_id: str, confirmed: datetime, to: datetime | None = None, kept: datetime | None = None
) -> tuple[datetime, datetime, int]:
    """`(from, to, step)` of the range as of the pass `confirmed`, or the one that ended at `to`, the window of the page
    before. The passes from `kept` to `confirmed` found one order, so it is the order of each window from the one's to
    the other's. Raises `NoWindow` for a `to` that is none of their ends, or none of the last hour (or step) before the
    newest, within which the pages of one read follow each other."""
    start, end, step = range_window(range_id, confirmed, RANGES)
    if to is None or to == end:
        return start, end, step
    first = end if kept is None else range_window(range_id, kept, RANGES)[1]
    if not max(first, end - timedelta(seconds=max(step, HOUR_S))) <= to < end or to.timestamp() % step:
        raise NoWindow
    return to - (end - start), to, step


def _held(connection: Any, start: datetime, end: datetime, step: int) -> int:
    values: dict[str, Any] = {"resource": RESOURCE, "start": start, "end": end}
    if step >= HOUR_S:
        row = connection.execute(HELD_BY_HOURS, values).fetchone()
    else:
        over = _hour(end - timedelta(seconds=1)) + timedelta(hours=1)
        row = connection.execute(HELD_BY_MINUTES, {**values, "begun": _hour(start), "over": over}).fetchone()
    return int(row[0])


@dataclass(frozen=True)
class _Member:
    """An identity as a pass orders it: its place by name, by what is left (`NO_WINDOW` without a live window) and the
    ranges that show it."""

    identity: str
    place: str
    scarcity: float
    ranges: frozenset[str]


def keep_scarcest(connection: Any, now: datetime) -> str | None:
    """One pass of the job `github_budgets.quota`: the current figure and the name of every identity a range shows
    (`hub.github_quota_row`), of all of them together the one with the smallest current share, before its rounding and
    the first of equal ones, and the free share, the product of all shares (`hub.github_quota_scarcest`), how long these
    are the current ones (`hub.github_quota_phase`) and the order of the identities (`_keep_order`); returns that
    identity, none while no identity has a live word."""
    starts = {range_id: range_window(range_id, now, RANGES)[0] for range_id in RANGES}
    active = _hour(now - timedelta(hours=1))
    current: dict[str, Word] = {}
    members: list[_Member] = []
    after = ""
    while found := connection.execute(LISTED, (RESOURCE, after, CHUNK)).fetchall():
        after = str(found[-1][0])
        chunk = {str(identity): last_hour for identity, last_hour in found if last_hour >= min(starts.values())}
        if not chunk:
            continue
        live = [identity for identity, last_hour in chunk.items() if last_hour >= active]
        words = _now(connection, now, live) if live else {}
        current.update(words)
        members += _keep_rows(connection, _shown_in(connection, chunk, starts, now), words)
    scarcest = min(current, key=lambda identity: (current[identity].share, identity), default=None)
    free: tuple[object, ...] = (None,) * 5
    reset: datetime | None = None
    overdue = now + KEPT_FOR
    phases: list[tuple[State, datetime | None]] = [("none", overdue)]
    if scarcest is not None:
        reset = current[scarcest].reset
        limit = sum(one.limit for one in current.values())
        left = sum(one.left for one in current.values())
        share = percent(product(one.share for one in current.values()))
        free = (limit, left, share, sum(one.usable for one in current.values()), len(current))
        first = min(one.reset for one in current.values())
        phases = [("current", first), ("renewing", overdue)] if first < overdue else [("current", overdue)]
    phases.append(("behind", None))
    connection.execute(KEPT_UPSERT, (RESOURCE, scarcest, reset, now, *free))
    connection.execute(PHASES_REMOVED, (RESOURCE,))
    connection.execute(PHASES_INSERT, (RESOURCE, [state for state, _end in phases], [end for _state, end in phases]))
    _keep_order(connection, now, members)
    return scarcest


def _shown_in(
    connection: Any, listed: Mapping[str, datetime], starts: Mapping[str, datetime], now: datetime
) -> dict[str, frozenset[str]]:
    """The ranges that show each of `listed`, given with its newest hour: one read from the hours when that hour lies in
    it, one read from the minutes when the newest minute it would show does."""
    begun = _hour(min(start for range_id, start in starts.items() if RANGES[range_id][1] < HOUR_S))
    minutes: dict[str, datetime] = {}
    # hour by hour back, for the few whose newest hour shows nothing by the minute
    before = {identity: now + timedelta(hours=1) for identity, last_hour in listed.items() if last_hour >= begun}
    while before:
        asked = (list(before), list(before.values()), RESOURCE, begun, RESOURCE)
        before = {}
        for identity, hour, minute in connection.execute(SEEN, asked).fetchall():
            if minute is None:
                before[str(identity)] = hour
            else:
                minutes[str(identity)] = minute
    found: dict[str, frozenset[str]] = {}
    for identity, last_hour in listed.items():
        newest = {True: minutes.get(identity), False: last_hour}
        shown = {range_id: newest[RANGES[range_id][1] < HOUR_S] for range_id in starts}
        found[identity] = frozenset(
            range_id for range_id, at in shown.items() if at is not None and at >= starts[range_id]
        )
    return found


def _keep_rows(connection: Any, listed: Mapping[str, frozenset[str]], current: Mapping[str, Word]) -> Iterable[_Member]:
    """The rows of `listed` as the pass found them, and their places in both orders."""
    named = names(connection, listed)
    rows: list[tuple[object, ...]] = []
    members: list[_Member] = []
    for identity, ranges in listed.items():
        name, word = named[identity], current.get(identity)
        window: tuple[object, ...] = (None,) * 4
        if word is not None:
            window = (word.limit, word.remaining, word.percent, word.reset)
        rows.append((identity, name.app, name.account, *window))
        members.append(_Member(identity, place(identity, name), NO_WINDOW if word is None else word.share, ranges))
    connection.execute(ROWS_UPSERT, (RESOURCE, *(list(column) for column in zip(*rows, strict=True))))
    return members


def _keep_order(connection: Any, now: datetime, members: Iterable[_Member]) -> None:
    """The identities of every range in both orders, as a new generation when any of it changed, and the end of the
    generations no read may hold any more (module docstring)."""
    listed = list(members)
    orders: dict[Sort, list[_Member]] = {
        "scarcest": sorted(listed, key=lambda one: (one.scarcity, one.identity)),
        "name": sorted(listed, key=lambda one: one.place),
    }
    slices: list[tuple[str, str, int, str]] = []
    for range_id in RANGES:
        for sort, order in orders.items():
            shown = [one.identity for one in order if range_id in one.ranges]
            slices += [
                (range_id, sort, begun // SLICE, " ".join(shown[begun : begun + SLICE]))
                for begun in range(0, len(shown), SLICE)
            ]
    digest = hashlib.sha256("\n".join(" ".join(map(str, one)) for one in slices).encode()).digest()
    newest = connection.execute(NEWEST, (RESOURCE,)).fetchone()
    if newest is not None and bytes(newest[3]) == digest:
        connection.execute(CONFIRMED, (now, RESOURCE, newest[0]))
    else:
        # by the clock, so a hub restored without these tables names no generation a second time
        generation = int(now.timestamp() * 1000)
        if newest is not None:
            generation = max(generation, int(newest[0]) + 1)
            connection.execute(REPLACED, (now, RESOURCE, newest[0]))
        connection.execute(ORDER_INSERT, (RESOURCE, generation, digest, now, now))
        for begun in range(0, len(slices), SLICES):
            columns = zip(*slices[begun : begun + SLICES], strict=True)
            connection.execute(PAGES_INSERT, (RESOURCE, generation, *(list(column) for column in columns)))
    if connection.execute(ORDERS_REMOVED, (RESOURCE, now - GENERATION_KEPT)).rowcount:
        while connection.execute(PAGES_REMOVED, (RESOURCE, RESOURCE, SLICES_REMOVED)).rowcount == SLICES_REMOVED:
            pass


def _kept(connection: Any, now: datetime) -> tuple[Kept, str | None, Free | None]:
    """The state of the kept figures as the job kept it and, only while they are the current ones, the scarcest identity
    and the free share (module docstring)."""
    row = connection.execute(KEPT, (now, RESOURCE)).fetchone()
    if row is None:
        return Kept("behind", None, None, None), None, None
    written, state, until, then, identity, *figures, reset = row
    if state is None or (state == "current" and (identity is None or None in figures)):
        # no state, or figures a hub before this one wrote beside it: no pass of this hub kept them
        return Kept("behind", written, None, None), None, None
    kept = Kept(state, written, until, then)
    if state != "current":
        return kept, None, None
    limit, remaining, share, usable, live = figures
    return kept, str(identity), Free(int(limit), int(remaining), float(share), int(usable), int(live), reset)


def _generation(connection: Any, at: Cursor | None) -> Order | None:
    """The order of a page and the place it begins at: `at`, or the start of the newest generation, None before the
    first pass. Raises `Gone` for a generation that is no longer kept."""
    if at is None:
        found = connection.execute(NEWEST, (RESOURCE,)).fetchone()
        return None if found is None else Order(Cursor(int(found[0]), 0), found[1], found[2])
    found = connection.execute(PINNED, (RESOURCE, at.generation)).fetchone()
    if found is None:
        raise Gone
    return Order(at, found[1], found[2])


def _row(found: Sequence[Any]) -> Row:
    identity, app, account, limit, remaining, share, reset = found
    live = None if reset is None else Now(int(limit), int(remaining), float(share), reset)
    return Row(str(identity), Name(str(identity).partition(":")[0], app, account), live)


def _page(
    connection: Any, now: datetime, at: Cursor | None, order: tuple[str, Sort], count: int
) -> tuple[list[Row], Cursor | None]:
    """At most `count` rows of the range in the kept order (`order`: both) from `at` on, and the place of the next ones
    while more follow."""
    if at is None:
        return [], None
    first, end = at.position // SLICE, at.position + count
    slices = connection.execute(PAGES, (RESOURCE, at.generation, *order, first, end // SLICE)).fetchall()
    listed = [identity for row in slices for identity in row[0]][at.position - first * SLICE :]
    if not listed:
        return [], None
    rows = connection.execute(FIGURES, (listed[:count], RESOURCE, now)).fetchall()
    return [_row(row) for row in rows], Cursor(at.generation, end) if len(listed) > count else None


def identities(connection: Any, range_id: str, now: datetime, sort: Sort, at: Cursor | None = None) -> Rows:
    """A page of all identities of the range as the job kept them (module docstring); raises `Gone`."""
    kept, _scarcest, _free = _kept(connection, now)
    order = _generation(connection, at)
    return Rows(kept, *_page(connection, now, None if order is None else order.begins, (range_id, sort), ROWS))


def read(connection: Any, range_id: str, now: datetime, at: Cursor | None = None, to: datetime | None = None) -> Quota:
    """A page of the quota in the window of the range its order was found for, the one that ends at `to` for a page
    after the first: the identities from `at` on that the window shows, and the kept figures of all of them (module
    docstring); raises `Gone` and `NoWindow`."""
    kept, scarcest, free = _kept(connection, now)
    order = _generation(connection, at)
    begins: Cursor | None = None
    whole: Cursor | None = None
    if order is None:
        start, end, step = window(range_id, now, to)
    else:
        start, end, step = window(range_id, order.confirmed, to, order.kept)
        begins, whole = order.begins, Cursor(order.begins.generation, 0)
    rows, following = _page(connection, now, begins, (range_id, "name"), PAGE)
    held = _held(connection, start, end, step)
    overview = Rows(kept, *_page(connection, now, whole, (range_id, "scarcest"), OVERVIEW))
    on_page = [row.identity for row in rows]
    if not on_page:
        found: dict[str, _Steps] = {}
    elif step < HOUR_S:
        found = _by_minutes(connection, on_page, start, end, step)
    else:
        found = _steps(connection, HOURS, on_page, start=start, end=end, step=step)
    count = int((end - start).total_seconds()) // step
    lines = []
    for row in rows:
        steps = found.get(row.identity, _Steps())
        values = [percent(steps.shares[index]) if index in steps.shares else None for index in range(count)]
        lines.append(Line(row, steps.held_sum, values))
    return Quota(start, end, step, lines, held, scarcest, free, overview, following)
