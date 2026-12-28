"""The GitHub quota over time: the share of the hourly `core` quota left, one line per identity (ADR-1914).

`GET /v1/platform/github-quota?range=<id>&after=<identity>&to=<time>` answers the chart "GitHub quota" of the
organization's page: per GitHub identity the platform uses (an App installation, an App's own bucket, an account, a
token) the lowest share of its hourly quota that was left in each step of the window, in percent.

**The window** is the one of `RANGES` that ends with the step holding the hub's clock (`monitoring.read.range_window`).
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
has a live word. `scarcest` names the identity with the smallest current share of all identities, before its rounding.

**The free share** (`free`) is the headline of the section: what is left of the live windows of all identities together,
the sum of their remaining by the sum of their limits, from the same current figures as `now` and `scarcest`, so the
headline, the rows and the newest point of the chart tell one story. An identity without a live word counts neither as
free nor as used. Beside it stand how many identities have a live word (`live`), how many of them are usable now
(`usable`: something is left and the hub's floor of the read lane lets a read go, below which an executor holds it,
`view.floors`; what background work alone waits for makes no identity unusable) and when the scarcest one is full again.

**Held requests** (`held`) are the requests the platform kept back for the quota in the window, all lanes; over the
hours the first and the last one count whole. The minutes know only the executors' holds; what an hour holds beyond its
minutes are the hub's own, which count with that hour. `Quota.held` is the sum over all identities.

**The figures of all identities are kept, never computed per request** (E-87, ADR-1191 section 4): their number has no
bound. `held` adds the kept totals per hour and per minute (`hub.github_held_total`): the trigger
`github_budget_hour_kept` adds each change of an hour's holds, and the fold those of a report in its minute, so a
total follows a report as the hour does, within seconds. `scarcest` and `free` are what the job `github_budgets.quota`
found within the last ten seconds (`hub.github_quota_scarcest`). `scarcest` is null once the reset of that window
passed; `free` is a figure of many windows and lasts to the next pass, and is null once no pass wrote it for `KEPT_FOR`.
A page lists its identities from `hub.github_quota_identity` and reads the hours, minutes, words and names of those
alone.

**In pages** of at most `PAGE` identities in their order: `next_after` names the last one while more follow, and the
next page begins after it. So no identity is ever left out, however many there are and whatever the others have left.
`held`, `scarcest` and `free` are those of all identities on every page, so a client adds and compares nothing. The next
page names the window of the first one (`to`), so a step that begins between two pages moves no page (`window`).

**The names** (`names`): an installation is named by its App's slug and the GitHub account it is installed on, an
account by its login, both from what the hub holds already (`hub.github_app`, `hub.gh_repo`, `hub.gh_pull`); what the
hub cannot name stays null and the client writes the kind with the ID. Nothing is read at GitHub.

Every statement reaches its rows through a primary key per identity, so the read of 90 days costs the hours of `core`
and not those of every resource (ADR-1191: the request and each statement within 100 ms).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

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
"""The identities of one page: the read of a day costs up to 1,440 minutes each, and every request holds 100 ms with as
many (ADR-1191, `test_github_quota_read_timing`)."""

OWN_APP = dfx_app.load()
"""The platform's own App (`dfx_app.json`), read and checked once when the hub starts and never in a request: the file
is part of the hub's image (E-87)."""

_HELD = "{0}.held_write + {0}.held_read + {0}.held_background"
_LEFT = "GREATEST(LEAST({0}, 1), 0)"

IDENTITIES = (
    "SELECT identity FROM hub.github_quota_identity"
    " WHERE resource = %s AND identity > %s AND last_hour >= %s ORDER BY identity LIMIT %s"
)
"""The identities of a page and the one after them: those whose newest hour with a live word or a held request
(`last_hour`, kept by the trigger `github_budget_hour_kept`) reaches the window, by the primary key from `after` on."""
ACTIVE = "SELECT identity FROM hub.github_quota_identity WHERE resource = %s AND last_hour >= %s"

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
    "SELECT identity, reset_at, written_at, rate_limit, remaining, free_percent, usable, live"
    " FROM hub.github_quota_scarcest WHERE resource = %s"
)
KEPT_UPSERT = (
    "INSERT INTO hub.github_quota_scarcest"
    " (resource, identity, reset_at, written_at, rate_limit, remaining, free_percent, usable, live)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (resource) DO UPDATE SET identity = EXCLUDED.identity, reset_at = EXCLUDED.reset_at,"
    " written_at = EXCLUDED.written_at, rate_limit = EXCLUDED.rate_limit, remaining = EXCLUDED.remaining,"
    " free_percent = EXCLUDED.free_percent, usable = EXCLUDED.usable, live = EXCLUDED.live"
)
"""The current figures of all identities, one row, written by every pass: `written_at` tells whether they are kept."""
KEPT_FOR = timedelta(seconds=view.VALID_FOR_S)
"""How long the free share of a pass is shown while no newer one follows: as long as an executor goes by a view."""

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
    """The live window of an identity: GitHub's limit, what is left of it, the share in percent, the reset and whether a
    read may use it now (module docstring, "The free share")."""

    limit: int
    remaining: int
    percent: float
    reset: datetime
    usable: bool

    @property
    def left(self) -> int:
        """What is left of the limit, never more than the limit."""
        return min(self.remaining, self.limit)


@dataclass(frozen=True)
class Free:
    """What is left of the live windows of all identities together (module docstring): the sums, their share in percent,
    how many identities are usable of how many with a live word, and the reset of the scarcest one."""

    limit: int
    remaining: int
    percent: float
    usable: int
    live: int
    reset: datetime


@dataclass(frozen=True)
class Line:
    """One identity: its name, its current figure, its held requests and its value per step in percent."""

    identity: str
    name: Name
    now: Now | None
    held: int
    values: list[float | None]


@dataclass(frozen=True)
class Quota:
    """The answer of the route (module docstring)."""

    start: datetime
    end: datetime
    step: int
    lines: list[Line]
    held: int = 0
    """The held requests of all identities, those of the other pages included."""
    scarcest: str | None = None
    """The identity with the smallest current share of all, the first of equal ones, as the job kept it; null while none
    has a live word."""
    free: Free | None = None
    """The free share of all identities, as the job kept it; null while none has a live word or no pass keeps it."""
    next_after: str | None = None
    """The last identity of the page while more follow it."""

    @property
    def times(self) -> list[int]:
        """The start of every step in Unix seconds."""
        begun = int(self.start.timestamp())
        return list(range(begun, int(self.end.timestamp()), self.step))


def percent(share: float) -> float:
    """A share in percent with one decimal; one that is not used up never reads as 0, so 0 always means none left."""
    found = round(share * 100, 1)
    return 0.1 if found == 0 and share > 0 else found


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


def _order(line: Line) -> tuple[int, str, str, str]:
    """Installations, Apps, accounts, tokens, each by name: a line keeps its place and colour from read to read."""
    return (_ORDER[line.name.kind], line.name.account or "~", line.name.app or "~", line.identity)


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
    them, and to the end of the last one, which a page of a window that has moved on may cut (`window`); the steps
    outside the window are left out at the end."""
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
        live, heard = ({index // per_hour for index in steps} for steps in (told.shares, told.held))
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


def _now(connection: Any, now: datetime, identities: Iterable[str]) -> Mapping[str, Now]:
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
        identity: Now(
            limit,
            remaining,
            percent(max(min(remaining / limit, 1.0), 0.0)),
            reset,
            usable=remaining >= max(floors.get(identity, 0), 1),
        )
        for identity, (limit, remaining, reset) in found.items()
    }


def window(range_id: str, now: datetime, to: datetime | None = None) -> tuple[datetime, datetime, int] | None:
    """`(from, to, step)` of the range as of `now`, or the one that ended at `to`, the window of the page before; None
    for a `to` that is no end of a step or none of the last hour (or step), within which the pages of one read follow
    each other."""
    start, end, step = range_window(range_id, now, RANGES)
    if to is None or to == end:
        return start, end, step
    if to > end or to < end - timedelta(seconds=max(step, HOUR_S)) or to.timestamp() % step:
        return None
    return to - (end - start), to, step


def _held(connection: Any, start: datetime, end: datetime, step: int) -> int:
    values: dict[str, Any] = {"resource": RESOURCE, "start": start, "end": end}
    if step >= HOUR_S:
        row = connection.execute(HELD_BY_HOURS, values).fetchone()
    else:
        over = _hour(end - timedelta(seconds=1)) + timedelta(hours=1)
        row = connection.execute(HELD_BY_MINUTES, {**values, "begun": _hour(start), "over": over}).fetchone()
    return int(row[0])


def keep_scarcest(connection: Any, now: datetime) -> str | None:
    """One pass of the job `github_budgets.quota`: the identity with the smallest current share of all, before its
    rounding and the first of equal ones, with the reset of its window, and the free share of all of them, kept for the
    requests (`hub.github_quota_scarcest`); none while no identity has a live word."""
    active = [str(row[0]) for row in connection.execute(ACTIVE, (RESOURCE, _hour(now - timedelta(hours=1)))).fetchall()]
    current = _now(connection, now, active) if active else {}
    found = min(current, key=lambda name: (current[name].remaining / current[name].limit, name), default=None)
    free: tuple[object, ...] = (None,) * 5
    if found is not None:
        limit = sum(one.limit for one in current.values())
        left = sum(one.left for one in current.values())
        usable = sum(one.usable for one in current.values())
        free = (limit, left, percent(left / limit), usable, len(current))
    reset = None if found is None else current[found].reset
    connection.execute(KEPT_UPSERT, (RESOURCE, found, reset, now, *free))
    return found


def _kept(connection: Any, now: datetime) -> tuple[str | None, Free | None]:
    """The scarcest identity and the free share as the job kept them, each only while it holds (module docstring)."""
    row = connection.execute(KEPT, (RESOURCE,)).fetchone()
    if row is None or row[0] is None:
        return None, None
    identity, reset, written, limit, remaining, share, usable, live = row
    scarcest = str(identity) if reset > now else None
    if live is None or now - written > KEPT_FOR:
        return scarcest, None
    return scarcest, Free(int(limit), int(remaining), float(share), int(usable), int(live), reset)


def read(connection: Any, found_window: tuple[datetime, datetime, int], now: datetime, after: str = "") -> Quota:
    """A page of the quota in the window: the identities after `after` with a word of GitHub or a held request in it,
    and the kept figures of all of them (module docstring)."""
    start, end, step = found_window
    listed = connection.execute(IDENTITIES, (RESOURCE, after, _hour(start), PAGE + 1)).fetchall()
    identities = [str(row[0]) for row in listed[:PAGE]]
    next_after = identities[-1] if len(listed) > PAGE else None
    held = _held(connection, start, end, step)
    scarcest, free = _kept(connection, now)
    if not identities:
        return Quota(start, end, step, [], held, scarcest, free)
    if step < HOUR_S:
        found = _by_minutes(connection, identities, start, end, step)
    else:
        found = _steps(connection, HOURS, identities, start=start, end=end, step=step)
    found = {identity: steps for identity, steps in found.items() if steps.shares or steps.held_sum}
    shown = [identity for identity in identities if identity in found]
    current = _now(connection, now, shown)
    named = names(connection, shown)
    count = int((end - start).total_seconds()) // step
    lines = []
    for identity in shown:
        shares = found[identity].shares
        values = [percent(shares[index]) if index in shares else None for index in range(count)]
        lines.append(Line(identity, named[identity], current.get(identity), found[identity].held_sum, values))
    return Quota(start, end, step, sorted(lines, key=_order), held, scarcest, free, next_after)
