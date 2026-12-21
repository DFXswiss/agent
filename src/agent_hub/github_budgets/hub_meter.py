"""The hub's own GitHub requests in the capacity view and the defect signal (ADR-1914 section 2a).

The central executors report their budgets (`POST /v1/device/github-budgets`, `store.record`); the hub's own clients
use GitHub credentials as well and report nothing there. Each of them guards its quota itself (`RateGuard` of
`agent_hub.pulls.github_app`, ADR-1137 section 3), and a held request of theirs is a wait for a GitHub quota like any
other - a throttled pull reader makes auto-merge wait `read_throttled` (`agent_hub.automerge.reads`). So every such
client measures into this one meter of the hub process, and the job `github_budgets.hub_meter` writes it every
`FLUSH_SECONDS` into the same tables and the same defect signal as a report (`store.record_hub`):

- `reading`: one answer of GitHub with its rate headers (`x-ratelimit-limit`, `-remaining`, `-reset`, `-resource`):
  the newest word of the window (a later reset replaces it, the same window keeps the lowest remaining, as
  `RateGuard.observe` does) and, for an answer that cost a request of the quota, one counted request of the lane.
- `held`: a request the client's guard refused (`throttled`) or GitHub refused for its rate limit (`rate_limited`):
  one held request of the lane and the seconds until the time the guard waits for.

The lanes are those of ADR-1051 by the job a request is for: the pull reader and the reader over the DFX App
(`pulls.github_app.GitHubApp`, `dfx_app.reader_app.ReaderApp`), whose reads auto-merge, the outcomes and the pull
request pages wait for, the DFX App provider's own requests (`dfx_app.provider.DfxAppProvider`: the mints and the
reads of its roles), the reader of the release facts (`release.facts.Reader`) and the organization installation's own
client (`github_access._AppHttp`: its token mints and the read of the installed repositories) are `read`; the merge
writer's requests (`merging.github_writer.AppWriter`) are `write`.

The identity is the credential whose bucket GitHub's answer names, in the form of the executors' reports: an answer to
a request with an installation token is the installation's (`installation:<id>`, `identity_of`), an answer to a request
with the App's JWT - a token mint, a read of `GET /app...` - is the App's own (`app:<id>`, `app_identity_of`), so the
two buckets never mix in one budget's hour or flip its limit. The resource is the one GitHub names
(`x-ratelimit-resource`; `core` for a REST answer and `graphql` for a GraphQL answer that names none). The meter
holds only figures in memory, never a token, a header or a body; a hub restart loses at most the last
`FLUSH_SECONDS`. Nothing of it runs in an Agent API request: the clients run in the hub's jobs, and the job writes one
transaction per pass (ADR-1191).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field

from agent_hub.github_budgets import view

FLUSH_SECONDS = 10.0
"""How often the job `github_budgets.hub_meter` writes the meter, as often as an executor reports (`view.NEXT_S`)."""
READ, WRITE = "read", "write"
CORE, GRAPHQL = "core", "graphql"
COUNT_MAX = 1_000_000_000
TIMESTAMP_MAX = 4_102_444_800
"""The latest reset a reading may name (2100-01-01T00:00:00Z), the bound of a report's `reset`."""
_RESOURCE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz_")


@dataclass
class _Budget:
    """What the meter holds of one identity and resource since the last `drain`."""

    limit: int | None = None
    remaining: int | None = None
    reset: int | None = None
    counted: dict[str, int] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    longest: dict[str, int] = field(default_factory=dict)
    fresh: bool = False
    read: bool = False


@dataclass(frozen=True)
class Taken:
    """One identity and resource as `drain` hands it to the store: the newest word (None before GitHub named one) and
    the counted and held requests and the longest hold per lane since the last drain; `read` whether an answer of
    GitHub came since (a hold alone names no new word, so it changes no limit, `store._add`)."""

    identity: str
    resource: str
    limit: int | None
    remaining: int | None
    reset: int | None
    counted: Mapping[str, int]
    held: Mapping[str, int]
    longest: Mapping[str, int]
    read: bool = False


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


class Meter:
    """The meter of the hub process (module docstring); safe for the hub's threads and its event loop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._budgets: dict[tuple[str, str], _Budget] = {}
        self._known: set[tuple[str, str]] = set()

    def reading(
        self,
        identity: str | None,
        resource: str,
        *,
        limit: int | None,
        remaining: int | None,
        reset: int | None,
        lane: str,
        counted: bool,
    ) -> None:
        """One answer of GitHub (module docstring); nothing without an identity."""
        if identity is None or lane not in view.LANES:
            return
        with self._lock:
            budget = self._budgets.setdefault((identity, resource), _Budget())
            self._known.add((identity, resource))
            budget.fresh = budget.read = True
            if limit is not None and 0 < limit <= COUNT_MAX:
                budget.limit = limit
            if remaining is not None and reset is not None and 0 <= remaining <= COUNT_MAX and reset <= TIMESTAMP_MAX:
                if budget.reset is None or reset > budget.reset:
                    budget.remaining, budget.reset = remaining, reset
                elif reset == budget.reset:
                    budget.remaining = remaining if budget.remaining is None else min(budget.remaining, remaining)
            if counted:
                budget.counted[lane] = min(budget.counted.get(lane, 0) + 1, COUNT_MAX)

    def headers(
        self, identity: str | None, headers: Mapping[str, str], *, lane: str, counted: bool, default: str
    ) -> None:
        """`reading` from an answer's rate headers (`x-ratelimit-*`); `default` is the resource of an answer that names
        none."""
        self.reading(
            identity,
            resource_of(headers.get("x-ratelimit-resource"), default),
            limit=_number(headers.get("x-ratelimit-limit")),
            remaining=_number(headers.get("x-ratelimit-remaining")),
            reset=_number(headers.get("x-ratelimit-reset")),
            lane=lane,
            counted=counted,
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
        """Everything measured since the last drain, ordered by identity and resource; the newest word stays for the
        next pass, the counts start again at zero."""
        with self._lock:
            taken = [
                Taken(
                    identity,
                    resource,
                    budget.limit,
                    budget.remaining,
                    budget.reset,
                    dict(budget.counted),
                    dict(budget.held),
                    dict(budget.longest),
                    budget.read,
                )
                for (identity, resource), budget in sorted(self._budgets.items())
                if budget.fresh
            ]
            for budget in self._budgets.values():
                budget.counted, budget.held, budget.longest = {}, {}, {}
                budget.fresh = budget.read = False
            return taken

    def restore(self, taken: list[Taken]) -> None:
        """Put back what a failed write took (`drain`), so the next pass writes it."""
        with self._lock:
            for item in taken:
                budget = self._budgets.setdefault((item.identity, item.resource), _Budget())
                budget.fresh = True
                budget.read = budget.read or item.read
                for lane, value in item.counted.items():
                    budget.counted[lane] = min(budget.counted.get(lane, 0) + value, COUNT_MAX)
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
    """One answer of a synchronous hub client into the meter (module docstring): its rate headers and one counted
    request (a `304` none), and a held request when GitHub refused it for its rate limit (`limited`, or `rate_limited`
    for a GraphQL `RATE_LIMITED` the caller read from the body). The clients without a guard of their own use it: the
    merge writer, the release reader (`release.facts.Reader`) and the installation's own client
    (`github_access._AppHttp`)."""
    METER.headers(identity, headers, lane=lane, counted=status != 304, default=resource)
    if rate_limited or limited(status, headers):
        named = resource_of(headers.get("x-ratelimit-resource"), resource)
        METER.held(identity, named, lane=lane, seconds=wait_of(headers, now))
