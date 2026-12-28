"""The hub's own GitHub requests in the capacity view and the defect signal (ADR-1914 section 2a).

The central executors report their budgets (`POST /v1/device/github-budgets`, `store.record`); the hub's own clients
use GitHub credentials as well and report nothing there. Each of them guards its quota itself (`RateGuard` of
`agent_hub.pulls.github_app`, ADR-1137 section 3), and a held request of theirs is a wait for a GitHub quota like any
other - a throttled pull reader makes auto-merge wait `read_throttled` (`agent_hub.automerge.reads`). The job
`github_budgets.hub_meter` writes every `FLUSH_SECONDS` into the same tables and the same defect signal as a report
(`store.record_hub`) four facts of the hub's clients, each from the one place that holds it:

- the counted requests: from the one counter of the hub's GitHub requests, ADR-2032 S0's
  `agent_hub.github_calls.CALLS` (`counted_by_budget`: outcome `counted` by identity, resource and exit), as the change
  since the last pass (`Meter.drain`); this meter counts no request itself (one counter per fact, owner's rule of
  2026-12-22). The exit gives the lane (`LANE_OF_EXIT`), and a request with the App's JWT, which S0 names under the
  resource `app`, counts for the App's own bucket under `core`, the resource GitHub names for it;
- the same requests by caller, endpoint and outcome (`counted` and `not_modified`), from the same counter
  (`told_by_caller`) as the change since the last pass, for the breakdown of the capacity view
  (`hub.github_call_hour`, ADR-1914 addendum);
- GitHub's word (`reading`): an answer's rate headers (`x-ratelimit-limit`, `-remaining`, `-reset`, `-resource`),
  limit, remaining and reset of one answer together (within a window the answer with the most used keeps it; of two
  live windows, which GitHub keeps overlapping, the one with the most used; once the kept window ended a later reset
  replaces the word; an ended earlier window, an incomplete word and a `401` change nothing);
- the holds (`held`): a request the client's guard refused (`throttled`, never sent, so S0 never sees it) or GitHub
  refused for its rate limit (`rate_limited`): one held request of the lane and the seconds until the time the guard
  waits for.

The lanes are those of ADR-1051 by the job a request is for: the pull reader and the reader over the DFX App
(`pulls.github_app.GitHubApp`, `dfx_app.reader_app.ReaderApp`), whose reads auto-merge, the outcomes and the pull
request pages wait for, the DFX App provider's own requests (`dfx_app.provider.DfxAppProvider`: the mints and the
reads of its roles), the reader of the release facts (`release.facts.Reader`) and the organization installation's own
client (`github_access._AppHttp`: its token mints and the read of the installed repositories) are `read`; the merge
writer's requests (`merging.github_writer.AppWriter`) are `write`.

The identity is the credential whose bucket GitHub's answer names, in the form of the executors' reports: a request
with an installation token is the installation's (`installation:<id>`, `identity_of`), one with the App's JWT - a token
mint, a read of `GET /app...` - is the App's own (`app:<id>`, `app_identity_of`), so the two buckets never mix in one
budget's hour or flip its limit. Each client names it on its requests (`github_calls.identified`), so S0 counts each
request under it. The resource of a reading is the one GitHub names (`x-ratelimit-resource`; `core` for a REST answer
and `graphql` for a GraphQL answer that names none). The meter holds only figures in memory, never a token, a header or
a body; a hub restart loses at most the last `FLUSH_SECONDS`. Nothing of it runs in an Agent API request: the clients
run in the hub's jobs, and the job writes one transaction per pass (ADR-1191).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from agent_hub import github_calls
from agent_hub.github_budgets import view

FLUSH_SECONDS = 10.0
"""How often the job `github_budgets.hub_meter` writes the meter, as often as an executor reports (`view.NEXT_S`)."""
READ, WRITE = "read", "write"
CORE, GRAPHQL = "core", "graphql"
COUNT_MAX = 1_000_000_000
TIMESTAMP_MAX = 4_102_444_800
"""The latest reset a reading may name (2100-01-01T00:00:00Z), the bound of a report's `reset`."""
LANE_OF_EXIT = {github_calls.MERGE_WRITER: WRITE}
"""The lane of an exit of S0 (module docstring); every other exit is `READ`."""
_RESOURCE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz_")
Counted = dict[tuple[str, str, str], int]
CALLS_PER_PASS = 100
"""The rows of the breakdown one pass writes at most, so its statement stays within the bound of ADR-1191: 400 of the
longest names took 120 to 210 ms (`test_github_hub_meter_timing.py`). The hub sends about ten requests in a pass; what
is over the bound stays in S0's counts and is written by the next passes, the most requested first (`told_calls`)."""
Told = dict[tuple[str, str, str, str, str], int]
"""The requests of S0 by `(identity, resource, kind, endpoint, outcome)` (`github_calls.Calls.told_by_caller`)."""


@dataclass(frozen=True)
class Low:
    """The answer since the last pass that left the lowest share of its limit, its window live when it came, and the
    time it came (`seen`): the kept word is the one with the most used, which can have requests left although an answer
    before it had none (GitHub raised the limit, or the other window is used up)."""

    limit: int
    remaining: int
    reset: int
    seen: float

    @property
    def share(self) -> float:
        return self.remaining / self.limit


@dataclass
class _Budget:
    """What the meter holds of one identity and resource since the last `drain`."""

    limit: int | None = None
    remaining: int | None = None
    reset: int | None = None
    held: dict[str, int] = field(default_factory=dict)
    longest: dict[str, int] = field(default_factory=dict)
    fresh: bool = False
    read: bool = False
    low: Low | None = None

    def lower(self, found: Low | None) -> None:
        """Keep `found` when it leaves a lower share than the one kept."""
        if found is not None and (self.low is None or found.share < self.low.share):
            self.low = found

    def told_low(self, now: float) -> Low | None:
        """`low` when the kept word does not tell it: it leaves a lower share, or came in an earlier hour than `now`."""
        if self.low is None or self.limit is None or self.remaining is None:
            return None
        beside = self.low.share < self.remaining / self.limit or self.low.seen // 3600 != now // 3600
        return self.low if beside else None


@dataclass(frozen=True)
class Taken:
    """One identity and resource as `drain` hands it to the store: the newest word (None before GitHub named one), the
    counted requests per lane since the last pass (from S0's counter) and the held requests and the longest hold per
    lane; `read` whether an answer of GitHub came since (a hold alone names no new word, so it changes no limit,
    `store._add`); `calls` the requests since the last pass as `(kind, endpoint, outcome, count)`, the form of a
    report's breakdown (`store.Item.calls`); `low` the answer since then with the lowest share left, when the newest
    word does not tell it (`_Budget.told_low`)."""

    identity: str
    resource: str
    limit: int | None
    remaining: int | None
    reset: int | None
    counted: Mapping[str, int]
    held: Mapping[str, int]
    longest: Mapping[str, int]
    read: bool = False
    calls: tuple[tuple[str, str, str, int], ...] = ()
    low: Low | None = None


def _numbered(kind: str, value: object) -> str | None:
    text = str(value)
    return f"{kind}:{text}" if text.isdigit() and 0 < len(text) <= 20 and text[0] != "0" else None


def identity_of(installation_id: object) -> str | None:
    """`installation:<id>` for an installation's ID, None for anything else (the form of `routes.Identity`)."""
    return _numbered("installation", installation_id)


def app_identity_of(app_id: object) -> str | None:
    """`app:<id>` for an App's ID, None for anything else: the App's own bucket, which every answer to a request with
    the App's JWT carries (its `GET /app...` reads and the token mints, module docstring)."""
    return _numbered("app", app_id)


def resource_of(value: str | None, default: str) -> str:
    """The resource GitHub named, `default` when it named none or one outside `^[a-z_]{1,32}$`."""
    if value is None or not 0 < len(value) <= 32 or not set(value) <= _RESOURCE_CHARS:
        return default
    return value


def _number(value: str | None) -> int | None:
    return int(value) if value is not None and value.isdigit() and len(value) <= 15 else None


def counted_lanes(now: Counted, before: Counted) -> dict[tuple[str, str], dict[str, int]]:
    """The counted requests of S0 since `before` by `(identity, resource)` and lane (module docstring): the exit gives
    the lane, S0's resource `app` is the App's own bucket under `core`."""
    found: dict[tuple[str, str], dict[str, int]] = {}
    for (identity, resource, exit_name), count in sorted(now.items()):
        added = count - before.get((identity, resource, exit_name), 0)
        if added <= 0:
            continue
        lane = LANE_OF_EXIT.get(exit_name, READ)
        lanes = found.setdefault((identity, CORE if resource == github_calls.APP else resource), {})
        lanes[lane] = min(lanes.get(lane, 0) + added, COUNT_MAX)
    return found


def told_calls(now: Told, before: Told) -> tuple[dict[tuple[str, str], tuple[tuple[str, str, str, int], ...]], Told]:
    """The requests of S0 since `before` by `(identity, resource)`, each `(kind, endpoint, outcome, count)`, of the
    `CALLS_PER_PASS` rows with the most requests, and the counts as of now for these rows, as `before` for the others;
    S0's resource `app` is the App's own bucket under `core`, as in `counted_lanes`."""
    added = {key: count - before.get(key, 0) for key, count in now.items() if count > before.get(key, 0)}
    found: dict[tuple[str, str], dict[tuple[str, str, str], int]] = {}
    written = dict(before)
    for key in sorted(added, key=lambda key: (-added[key], key))[:CALLS_PER_PASS]:
        identity, resource, *label = key
        calls = found.setdefault((identity, CORE if resource == github_calls.APP else resource), {})
        kind, endpoint, outcome = label
        calls[(kind, endpoint, outcome)] = calls.get((kind, endpoint, outcome), 0) + added[key]
        written[key] = now[key]
    rows = {key: tuple((*label, count) for label, count in sorted(calls.items())) for key, calls in found.items()}
    return rows, written


class Meter:
    """The meter of the hub process (module docstring); safe for the hub's threads and its event loop."""

    def __init__(self, calls: github_calls.Calls | None = None, wall: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._wall = wall
        """The wall clock that tells whether the window of a kept word has ended (`reading`)."""
        self._budgets: dict[tuple[str, str], _Budget] = {}
        self._known: set[tuple[str, str]] = set()
        self._calls = github_calls.CALLS if calls is None else calls
        self._written: Counted = self._calls.counted_by_budget()
        """S0's counted requests by identity, resource and exit as of the last pass that wrote (`drain`); a meter
        counts from its start."""
        self._before: Counted = dict(self._written)
        """`_written` before the last `drain`, put back by `restore` when that pass did not write."""
        self._told: Told = self._calls.told_by_caller()
        """S0's requests by caller and endpoint as far as the passes wrote them (`told_calls`), like `_written`."""
        self._told_before: Told = dict(self._told)
        """`_told` before the last `drain`, like `_before`."""

    def reading(
        self,
        identity: str | None,
        resource: str,
        *,
        limit: int | None,
        remaining: int | None,
        reset: int | None,
    ) -> None:
        """GitHub's word of one answer (module docstring); nothing without an identity. Limit, remaining and reset are
        one answer's and stay together, as an hour keeps its word with the highest consumption (`store._PEAK`): within
        the same window the answer that shows the most used (`limit - remaining`, the lowest remaining while the limit
        stays) keeps it, and an answer without a whole word changes nothing - so an hour's `used` never takes the limit
        of one answer and the remaining of another (Review 2 of 0070dd5). GitHub keeps two overlapping windows of one
        budget (observed, not documented by GitHub), both count the same calls, and its answers name either in turn; the
        one that binds is the one with the most used. So while the kept word's window is live, a word of the other
        window, earlier or later, replaces it only when that window is live too and shows more used (or as much with a
        higher limit); once the kept word's window ended, a later window replaces it and an earlier one changes
        nothing, as before. Whichever word stays, the answer of a live window that left the lowest share since the last
        pass is kept beside it (`Low`)."""
        if identity is None:
            return
        with self._lock:
            budget = self._budgets.setdefault((identity, resource), _Budget())
            self._known.add((identity, resource))
            budget.fresh = budget.read = True
            if limit is None or remaining is None or reset is None:
                return  # no whole word
            if not (0 < limit <= COUNT_MAX and 0 <= remaining <= COUNT_MAX and reset <= TIMESTAMP_MAX):
                return
            now = self._wall()
            if reset > now:
                budget.lower(Low(limit, remaining, reset, now))
            if budget.reset is None or budget.limit is None or budget.remaining is None:
                budget.limit, budget.remaining, budget.reset = limit, remaining, reset
            elif reset == budget.reset:
                if limit - remaining >= budget.limit - budget.remaining:
                    budget.limit, budget.remaining = limit, remaining
            elif budget.reset > now:  # the kept window is live: the other one only when it binds
                used, before = limit - remaining, budget.limit - budget.remaining
                if reset > now and (used > before or (used == before and limit > budget.limit)):
                    budget.limit, budget.remaining, budget.reset = limit, remaining, reset
            elif reset > budget.reset:
                budget.limit, budget.remaining, budget.reset = limit, remaining, reset

    def headers(
        self, identity: str | None, headers: Mapping[str, str], *, default: str, status: int | None = None
    ) -> None:
        """`reading` from an answer's rate headers (`x-ratelimit-*`); `default` is the resource of an answer that names
        none. A `401` names no word of the credential - GitHub did not accept it, and its headers may be another
        bucket's (the per-address one) - so it is left out."""
        if status == 401:
            return
        self.reading(
            identity,
            resource_of(headers.get("x-ratelimit-resource"), default),
            limit=_number(headers.get("x-ratelimit-limit")),
            remaining=_number(headers.get("x-ratelimit-remaining")),
            reset=_number(headers.get("x-ratelimit-reset")),
        )

    def held(self, identity: str | None, resource: str, *, lane: str, seconds: float) -> None:
        """One request held for the quota (module docstring); nothing without an identity."""
        if identity is None or lane not in view.LANES:
            return
        wait = min(max(int(seconds), 0), 2_147_483_647)
        with self._lock:
            budget = self._budgets.setdefault((identity, resource), _Budget())
            self._known.add((identity, resource))
            budget.fresh = True
            budget.held[lane] = min(budget.held.get(lane, 0) + 1, COUNT_MAX)
            budget.longest[lane] = max(budget.longest.get(lane, 0), wait)

    def drain(self) -> list[Taken]:
        """Everything since the last pass that wrote, ordered by identity and resource: the counted requests from S0's
        counter, the newest word and the holds; the newest word stays for the next pass, the holds start again at
        zero."""
        now = self._calls.counted_by_budget()
        told = self._calls.told_by_caller()
        with self._lock:
            counted = counted_lanes(now, self._written)
            calls, written = told_calls(told, self._told)
            self._before, self._written = self._written, now
            self._told_before, self._told = self._told, written
            for key in counted.keys() | calls.keys():
                self._budgets.setdefault(key, _Budget())
                self._known.add(key)
            taken = [
                Taken(
                    identity,
                    resource,
                    budget.limit,
                    budget.remaining,
                    budget.reset,
                    counted.get((identity, resource), {}),
                    dict(budget.held),
                    dict(budget.longest),
                    budget.read,
                    calls.get((identity, resource), ()),
                    budget.told_low(self._wall()),
                )
                for (identity, resource), budget in sorted(self._budgets.items())
                if budget.fresh or (identity, resource) in counted or (identity, resource) in calls
            ]
            for budget in self._budgets.values():
                budget.held, budget.longest = {}, {}
                budget.fresh = budget.read = False
                budget.low = None
            return taken

    def restore(self, taken: list[Taken]) -> None:
        """Put back what a failed write took (`drain`), so the next pass writes it: the holds, the lowest share and
        whether GitHub answered, and the counted requests by going back to the counts as of the last pass that wrote."""
        with self._lock:
            self._written, self._told = self._before, self._told_before
            for item in taken:
                budget = self._budgets.setdefault((item.identity, item.resource), _Budget())
                budget.fresh = True
                budget.read = budget.read or item.read
                budget.lower(item.low)
                for lane, value in item.held.items():
                    budget.held[lane] = min(budget.held.get(lane, 0) + value, COUNT_MAX)
                for lane, value in item.longest.items():
                    budget.longest[lane] = max(budget.longest.get(lane, 0), value)

    def known(self) -> list[tuple[str, str]]:
        """Every identity and resource the meter measured in this process, for the zero lines of the textfile's
        counter (`defects.totals`)."""
        with self._lock:
            return sorted(self._known)


METER = Meter()
"""The one meter of the hub process."""


def wait_of(headers: Mapping[str, str], now: float) -> float:
    """The seconds GitHub names for its rate limit (`retry-after`, else until `x-ratelimit-reset`), 0 when it names
    none."""
    for name, base in (("retry-after", 0.0), ("x-ratelimit-reset", now)):
        value = _number(headers.get(name))
        if value is not None:
            return max(float(value) - base, 0.0)
    return 0.0


def limited(status: int, headers: Mapping[str, str]) -> bool:
    """A `403` or `429` of GitHub's primary or secondary rate limit (`x-ratelimit-remaining: 0` or `retry-after`)."""
    return status in (403, 429) and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers)


def measure(
    identity: str | None,
    status: int,
    headers: Mapping[str, str],
    *,
    lane: str,
    resource: str,
    now: float,
    rate_limited: bool = False,
) -> None:
    """One answer of a synchronous hub client into the meter (module docstring): its rate headers, and a held request
    when GitHub refused it for its rate limit (`limited`, or `rate_limited` for a GraphQL `RATE_LIMITED` the caller read
    from the body); the request itself S0 counts (`github_calls`). The clients without a guard of their own use it: the
    merge writer, the release reader (`release.facts.Reader`) and the installation's own client
    (`github_access._AppHttp`)."""
    METER.headers(identity, headers, default=resource, status=status)
    if rate_limited or limited(status, headers):
        named = resource_of(headers.get("x-ratelimit-resource"), resource)
        METER.held(identity, named, lane=lane, seconds=wait_of(headers, now))
