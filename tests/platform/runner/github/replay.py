"""A deterministic replay of the hour 14:07:16-15:07:16 UTC of 2026-12-12 (ADR-1051, "Replay").

The DFX organization's GitHub operations of that hour (the platform's operation journal, by type) run on three
central executors and the CI controller against one GitHub budget of the App installation. Each consumer schedules its
requests with the real `quota.Budget` of the runner; the hub's view and floors are the real
`agent_hub.github_budgets.view.merge`, fed with the reports every `view.NEXT_S` seconds exactly as
`agent_runner.github.budgets` sends them - the CI controller's through the runner of its device, so its word takes that
runner's row (`CI_SHARES_ROW`). GitHub is a counter: `limit` requests per window of an hour, refused at 0 until the
reset.

**What an operation costs** (`Cost`): the counted `core` requests per operation of a type - `read` the requests of a
type that only reads, `write` those of a type that writes (`quota.WRITE_KINDS`, all in the write lane) - the
background requests per hour (the branch keeper, the conflict watch, the outcome reads and the CI controller's polls,
`CI_SHARE` of them; the controller's polls are sent as reads of its own session since the addendum of 2026-12-15, in
the lane `quota.lane_of` names) and the CI controller's status and check-run writes per pushed head (`ci_writes`).
`CALIBRATED`
is calibrated to the hour, not measured by type: only the operations per type (the journal) and the total are
measured - GitHub's 6 750 used up 35 minutes into the hour, about 11 550 an hour extrapolated. Its requests per type,
the background total, `CI_SHARE` and `ci_writes` are estimates from the code paths, chosen so that 1 343 operations at
about 5.2 counted requests each and 8.6 with the background work give that total. `at_mean` scales its profile of the
types and its background work to another mean cost per operation: `BEFORE` (5, 6 and 7 counted requests per
operation, the code before #1052) and `AFTER` (2, 2.5 and 3, after it); `CUT` is #1052's
request's measured cut of 59 % of the counted requests on a test load (ADR-1051, "Options").

**The run** (`replay`): three windows - the two hours before warm the hub's rates up, the third is measured. Operations
arrive evenly over the hour, type by type, spread round robin over the executors and `SESSIONS` sessions; their
requests are sent one after the other, and a request the scheduler (or GitHub's 0) holds makes its operation wait for
the hold and go on (the pipeline's hold). A held background request is skipped (the keeper or the CI controller skips
its round). `Result.waits` is the longest wait of an operation a person waits for, per lane of the operation (`write`
for a type of `quota.WRITE_KINDS`, else `read`), of the operations of the measured hour, and `ci` the longest wait of
a status write of the CI controller.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from agent_hub.github_budgets import view
from agent_runner.ci.github import CI_KIND, CI_SESSION
from agent_runner.github import quota

HOUR = 3600
WARM = 2
"""Hours of the same load before the measured one: the hub's rates and the held operations settle."""
DEVICES = 3
"""The central executors; the CI controller is the consumer `CI` after them."""
CI = DEVICES
CI_SHARES_ROW = 0
"""The executor whose runner carries the CI controller's report to the hub (`ci.area.Area.budgets`)."""
CI_SHARE = 0.25
"""The CI controller's share of the background requests: it polls every repository every minute (open pull requests,
the newest comments, the Review 1 comments) - an estimate, the hub's rates by lane replace it after the release."""
SESSIONS = 55
LIMIT = 6750
HOLDS_KEPT = 20

COUNTS: dict[str, int] = {
    "github.get_pull_request": 302,
    "github.bundle": 146,
    "github.commit": 135,
    "github.push": 122,
    "github.checkout": 110,
    "github.comment": 111,
    "github.get_checks": 75,
    "github.update_pull_request": 75,
    "github.get_issue": 61,
    "github.list_commits": 35,
    "github.merge_base": 45,
    "github.list_pull_requests": 126,
}
"""Operations per type in the hour (the journal); `others` (about 126) are counted as reads of a list."""


OPERATIONS = sum(COUNTS.values())


@dataclass(frozen=True)
class Cost:
    """Counted `core` requests per operation of each type, background requests per hour and the CI controller's
    writes per pushed head (module docstring)."""

    per_operation: Mapping[str, float]
    background: float
    ci_writes: float = 2.0
    """A pending and a final status (or check run) of the CI controller per pushed head - an estimate."""

    def scaled(self, factor: float) -> Cost:
        """Every type's requests per operation times `factor` (the background work as well; the CI controller's
        status writes per head stay)."""
        return Cost(
            {kind: value * factor for kind, value in self.per_operation.items()},
            self.background * factor,
            self.ci_writes,
        )

    @property
    def mean(self) -> float:
        """The counted requests per operation of the hour's operations, on average."""
        return sum(COUNTS[kind] * self.per_operation[kind] for kind in COUNTS) / OPERATIONS


CALIBRATED = Cost(
    {
        "github.get_pull_request": 6,
        "github.bundle": 4,
        "github.commit": 7,
        "github.push": 5,
        "github.checkout": 4,
        "github.comment": 8,
        "github.get_checks": 4,
        "github.update_pull_request": 4,
        "github.get_issue": 3,
        "github.list_commits": 2,
        "github.merge_base": 8,
        "github.list_pull_requests": 4,
    },
    background=4310,
)
"""The hour calibrated to GitHub's total (module docstring): an estimated split of 6 996 requests of operations, 4 310
of background work and 244 status writes of the CI controller into the 11 550 an hour extrapolated from the measured
6 750 in 35 minutes. Only that total and the operations per type are measured; the requests per type, the background
total, `CI_SHARE` and `ci_writes` are estimates (ADR-1051, follow-up 3)."""


def at_mean(mean: float) -> Cost:
    """`CALIBRATED`'s profile of the types and its background work scaled to `mean` counted requests per operation."""
    return CALIBRATED.scaled(mean / CALIBRATED.mean)


CUT_SHARE = 0.59
"""#1052's measured cut of the counted requests on a test load."""
CUT = at_mean(CALIBRATED.mean * (1 - CUT_SHARE))
BEFORE = (5.0, 6.0, 7.0)
"""Counted requests per operation before #1052."""
AFTER = (2.0, 2.5, 3.0)
"""Counted requests per operation after it."""
LOADS = (1, 2, 3)


def per_hour(cost: Cost, load: float = 1.0) -> dict[str, float]:
    """The counted requests per hour of the lanes of operations (`write`, `read`, with the CI controller's status
    writes in `write`) and of the background work."""
    found = {"write": COUNTS["github.push"] * load * cost.ci_writes, "read": 0.0, "background": cost.background * load}
    for kind, count in COUNTS.items():
        lane = "write" if kind in quota.WRITE_KINDS else "read"
        found[lane] += count * load * cost.per_operation[kind]
    return found


@dataclass
class Result:
    """What a replay found in the measured hour (module docstring)."""

    waits: dict[str, float] = field(default_factory=lambda: {"write": 0.0, "read": 0.0, "ci": 0.0})
    waited: dict[str, int] = field(default_factory=lambda: {"write": 0, "read": 0, "ci": 0})
    operations: dict[str, int] = field(default_factory=lambda: {"write": 0, "read": 0, "ci": 0})
    background_skipped: int = 0
    background_sent: int = 0
    refused: int = 0
    lowest: int = LIMIT
    reasons: dict[str, int] = field(default_factory=dict)
    """Holds of the measured hour by lane and cause: `floor` (below the lane's floor: until the reset, or until the
    hub's view that named the floor runs out, or below the daemon's own floor at most `quota.OWN_FLOOR_RECHECK_S`,
    `quota.Budget.recheck`), `fair` (the fair share), `gate`."""
    holds: list[tuple[object, ...]] = field(default_factory=list)
    """The first holds of a read or a write in the measured hour: second, lane, cause, wait, the executor's view."""
    trace: list[tuple[object, ...]] = field(default_factory=list)
    """Every five minutes of the measured hour: the second, GitHub's remaining and what the first executor goes by
    (`quota.Budget.current`)."""


@dataclass
class _Operation:
    kind: str
    session: str | None
    device: int
    group: str
    """`write`, `read` (an operation a person waits for) or `ci` (a status write of the CI controller)."""
    lane: str
    arrived: float
    requests: int
    measured: bool
    waited: float = 0.0
    seen: bool = False


class _GitHub:
    """GitHub's budget of one identity: `limit` per window of an hour, refused at 0."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.window = -1
        self.remaining = limit

    def reset(self, now: float) -> float:
        return float((math.floor(now / HOUR) + 1) * HOUR)

    def take(self, now: float) -> bool:
        window = math.floor(now / HOUR)
        if window != self.window:
            self.window, self.remaining = window, self.limit
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


def _requests(cost: float, index: int) -> int:
    """The whole requests of the `index`-th operation of a type that costs `cost` on average."""
    return math.floor((index + 1) * cost) - math.floor(index * cost)


class _Replay:
    """One run (`replay`): the budgets of the executors and the CI controller, the hub's store, GitHub and the queue
    of operations."""

    def __init__(self, cost: Cost, load: float, limit: int) -> None:
        self.limit = limit
        self.github = _GitHub(limit)
        self.budgets = [quota.Budget() for _ in range(DEVICES + 1)]
        self.words: dict[int, view.Word] = {}
        self.counts: dict[float, tuple[dict[str, int], dict[str, int], dict[str, float]]] = {}
        self.sessions: dict[float, set[str]] = {}
        self.queue: list[tuple[float, int, _Operation]] = []
        self.result = Result(lowest=limit)
        self.measured, self.end = WARM * HOUR, (WARM + 1) * HOUR
        order = 0
        kinds = sorted(COUNTS)
        for window in range(0, self.end, HOUR):
            measured = window == self.measured
            for position, kind in enumerate(kinds):
                count = round(COUNTS[kind] * load)
                group = "write" if kind in quota.WRITE_KINDS else "read"
                lane = quota.lane_of("GET", kind)
                for index in range(count):
                    at = window + (index + position / len(kinds)) * HOUR / count
                    requests = _requests(cost.per_operation[kind], index)
                    session = f"s{order % SESSIONS}"
                    item = _Operation(kind, session, order % DEVICES, group, lane, at, requests, measured)
                    heapq.heappush(self.queue, (at, order, item))
                    order += 1
                    if kind != "github.push":
                        continue
                    status = _Operation("ci", None, CI, "ci", "write", at, _requests(cost.ci_writes, index), measured)
                    heapq.heappush(self.queue, (at + 1, order, status))  # the controller sees the pushed head
                    order += 1
        background = cost.background * load
        never = float(self.end + 1)
        self.spacing = HOUR / (background * (1 - CI_SHARE)) if background * (1 - CI_SHARE) > 0 else never
        self.polling = HOUR / (background * CI_SHARE) if background * CI_SHARE > 0 else never

    def answer(self, device: int, now: float) -> None:
        """The report of `device` and the hub's answer, as `agent_runner.github.budgets` and the hub's store do; the
        CI controller's report takes the row of the runner that carries it (`CI_SHARES_ROW`)."""
        budget = self.budgets[device]
        counted, held, longest = budget.drained()
        if budget.limit is None or budget.remaining is None or budget.reset is None:
            return
        row = CI_SHARES_ROW if device == CI else device
        self.words[row] = view.Word(str(row), now, budget.limit, budget.remaining, budget.reset)
        bucket = self.counts.setdefault(math.floor(now / view.BUCKET_S) * view.BUCKET_S, ({}, {}, {}))
        for lane in view.LANES:
            bucket[0][lane] = bucket[0].get(lane, 0) + counted.get(lane, 0)
            bucket[1][lane] = bucket[1].get(lane, 0) + held.get(lane, 0)
            bucket[2][lane] = max(bucket[2].get(lane, 0.0), longest.get(lane, 0.0))
        for minute in [minute for minute in self.counts if now - minute >= view.RATE_S]:
            del self.counts[minute]
        self.sessions.setdefault(budget.reset, set()).update(budget.spent)
        found = [view.Count(minute, *values) for minute, values in self.counts.items()]
        sessions = len(self.sessions.get(budget.reset, ()))
        merged = view.merge("installation:1", "core", list(self.words.values()), found, sessions=sessions, now=now)
        if merged is not None:
            budget.shared = quota.Shared(
                limit=merged.limit,
                remaining=merged.remaining,
                reset=merged.reset,
                sessions=merged.sessions,
                floors=dict(merged.floors),
                low=merged.low,
                until=now + view.VALID_FOR_S,
                following=dict(merged.following),
            )

    def held(self, budget: quota.Budget, lane: str, session: str | None, now: float) -> float | None:
        """The seconds the scheduler or the rate gate holds a request (None: it goes), counted by cause."""
        wait = budget.hold(lane, session, now)
        reason = "fair"
        current = budget.current(now)
        if current is not None and current[1] < budget.floors(current[0], now).get(lane, -1):
            reason = "floor"  # below its floor: until the reset or the hub's view's end, own floor 60 s (`recheck`)
        if wait is None and lane != "write" and budget.blocked_until > now:
            wait, reason = budget.blocked_until - now, "gate"
        if wait is None:
            return None
        budget.waited(lane, wait)
        if now >= self.measured:
            key = f"{lane}:{reason}"
            self.result.reasons[key] = self.result.reasons.get(key, 0) + 1
            if lane != "background" and len(self.result.holds) < HOLDS_KEPT:
                self.result.holds.append((now - self.measured, lane, reason, round(wait), budget.current(now)))
        return max(wait, 1.0)

    def send(self, device: int, kind: str, session: str | None, lane: str, now: float) -> float | None:
        """One request: None when it was sent, else the seconds it is held."""
        budget = self.budgets[device]
        wait = self.held(budget, lane, session, now)
        if wait is not None:
            return wait
        reset = self.github.reset(now)
        if not self.github.take(now):
            budget.blocked_until = reset
            budget.limit, budget.remaining, budget.reset = self.limit, 0, reset
            self.result.refused += now >= self.measured
            budget.waited(lane, reset - now)
            return max(reset - now, 1.0)
        budget.limit, budget.remaining, budget.reset = self.limit, self.github.remaining, reset
        budget.opened(budget.reset)
        budget.spend(kind, session, lane)
        if now >= self.measured:
            self.result.lowest = min(self.result.lowest, self.github.remaining)
        return None

    def operate(self, now: float) -> None:
        """The operations due in this second: their requests one after the other, until one is held."""
        while self.queue and self.queue[0][0] < now + 1:
            _, number, item = heapq.heappop(self.queue)
            group = item.group
            if item.measured and not item.seen:
                self.result.operations[group] += 1
                item.seen = True
            while item.requests > 0:
                wait = self.send(item.device, item.kind, item.session, item.lane, now)
                if wait is not None:
                    if item.measured:
                        self.result.waited[group] += item.waited == 0
                        self.result.waits[group] = max(self.result.waits[group], item.waited + wait)
                    item.waited += wait
                    heapq.heappush(self.queue, (now + wait, number, item))
                    break
                item.requests -= 1

    def background(self, device: int, kind: str, session: str | None, now: float, lane: str = "background") -> None:
        """One request the keeper or the controller makes in its round; a held one is skipped (it skips its round). The
        controller's polls are reads of its own session (`ci.github.CI_SESSION`, ADR-1051 addendum of 2026-12-15)."""
        held = self.send(device, kind, session, lane, now)
        if now >= self.measured:
            self.result.background_skipped += held is not None
            self.result.background_sent += held is None

    def run(self, hub: bool) -> Result:
        reported = [device * view.NEXT_S / (DEVICES + 1) for device in range(DEVICES + 1)]
        following, polled, count = 0.0, 0.0, 0
        for second in range(self.end):
            now = float(second)
            if second % 300 == 0 and second >= self.measured:
                budget = self.budgets[0]
                floors = budget.floors(budget.limit or self.limit, now)
                self.result.trace.append((second - self.measured, self.github.remaining, budget.current(now), floors))
            for device in range(DEVICES + 1):
                if hub and now >= reported[device]:
                    self.answer(device, now)
                    reported[device] += view.NEXT_S
            while following < now + 1:
                self.background(count % DEVICES, "keeper", f"s{count % SESSIONS}", now)
                count += 1
                following += self.spacing
            while polled < now + 1:
                self.background(CI, CI_KIND, CI_SESSION, now, quota.lane_of("GET", CI_KIND))
                polled += self.polling
            self.operate(now)
        return self.result


def replay(cost: Cost, *, load: float = 1.0, limit: int = LIMIT, hub: bool = True) -> Result:
    """One replay (module docstring): `load` times the hour's operations, a budget of `limit`, with or without the
    hub's view (`hub` False: the hub is out of reach, every executor goes by its own word)."""
    return _Replay(cost, load, limit).run(hub)
