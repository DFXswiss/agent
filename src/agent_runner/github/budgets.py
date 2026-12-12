"""The daemon's GitHub budgets to the hub and the hub's shared view back (ADR-1051 section 2; hub side
`agent_hub.github_budgets`).

Every central executor counts against the same GitHub budget of an identity (an App installation, an account), but a
daemon only sees GitHub's answers to its own requests. On 2026-12-12 three daemons kept their own reserves of the App
installation's `core` budget on their own figures, and the budget reached GitHub's own 0.

**The report** (`report`, the daemon task `run`): every `PERIOD_S` seconds - or the period the hub's last answer named
(`next`) - `POST /v1/device/github-budgets` with every budget GitHub named to this daemon (`collect`): its identity
(`identity_of`: the rate gate's key `account:<id>`, `installation:<id>` or `app:<id>`, any other key only as a digest),
the resource, GitHub's limit, remaining and reset and the time of that word (`seen`), what the daemon counted, held
and held longest per lane since its last report (`quota.Budget.drained`) and the sessions that spent a request of
their own in the window. A report the hub did not take gives its counts back (`give_back`), so the next one carries
them.

**The answer** (`take`): the hub's view of each budget across every daemon - limit, remaining, reset, sessions and
the floors of its lanes - kept on the budget (`quota.Shared`) for `valid_for` seconds. The scheduler goes by it
(`quota.Budget.current`, `quota.Budget.floors`). A hub that does not answer, refuses (`403`: an organization's own
device; the view is the platform's) or answers something else changes nothing: once the last view has run out the
daemon goes by GitHub's word to it alone, and no request ever waits for the hub.

**Alarms** (`alarm`): the fact line and, once per identity, resource and window, the outbox audit `runner.alert` with
target `github_budget`/`<identity>.<resource>`:

- `github_person_held` (`value`: the longest hold in seconds): a request of a read or a write - a step a person waits
  for - was held for the quota. Rule `agent-hub-github-budget-person-held` alarms the operator on the same fact from
  the hub's figures.
- `github_budget_low` (`value`: the share left in percent): the hub's view says less than 30 % of the budget is left
  while the reset is more than 15 minutes away (`view.low` on the hub; rule `agent-hub-github-budget-low`).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github import client as github_client
from agent_runner.github import events, quota
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/github-budgets"
ATTRIBUTE = "github_budgets"
PERIOD_S = 10.0
"""The period of the reports while the hub named none (its answer names `next`)."""
MAX_BUDGETS = 64
MAX_SESSIONS = 200
HELD_ALERT = "github_person_held"
LOW_ALERT = "github_budget_low"
_PLAIN_RE = re.compile(r"^(account|installation|app):[0-9]{1,20}$")
_SESSION_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_IDENTITY_RE = re.compile(r"^((account|installation|app):[0-9]{1,20}|key:[0-9a-f]{32})$")


@dataclass
class Reporter:
    """The daemon's state of the reports: the alarms already raised (identity, resource, alarm, window) and the event
    that ends the pause between two reports when the daemon stops."""

    alerted: set[tuple[str, str, str, int]] = field(default_factory=set)
    wake: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True)
class Taken:
    """One budget of a report: its rate gate's key, resource and identity, the budget, and what the report took of it
    (`quota.Budget.drained`)."""

    key: str
    resource: str
    identity: str
    budget: quota.Budget
    counted: dict[str, int]
    held: dict[str, int]
    longest: dict[str, float]


def reporter_for(context: Any) -> Reporter:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Reporter):
        return found
    made = Reporter()
    setattr(context, ATTRIBUTE, made)
    return made


def identity_of(key: str) -> str:
    """The identity of a rate gate's key as the hub sees it (module docstring): the key itself when it names an
    account, an installation or an App by number, else `key:` and a digest of it (a label may name a person)."""
    if _PLAIN_RE.fullmatch(key):
        return key
    return "key:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _line(context: Any, text: str) -> None:
    context.log.write(f"{text}\n")
    context.log.flush()


def collect(settings: github_client.GitHubSettings) -> tuple[list[dict[str, object]], list[Taken]]:
    """The items of a report and what it took of each budget (module docstring), at most `MAX_BUDGETS`."""
    items: list[dict[str, object]] = []
    taken: list[Taken] = []
    for key, gate in sorted(settings.gates.items()):
        for resource, budget in sorted(gate.budgets.items()):
            if budget.limit is None or budget.remaining is None or budget.reset is None or len(items) >= MAX_BUDGETS:
                continue
            counted, held, longest = budget.drained()
            identity = identity_of(key)
            sessions = sorted(session for session in budget.spent if _SESSION_RE.fullmatch(session))
            items.append(
                {
                    "identity": identity,
                    "resource": resource,
                    "limit": budget.limit,
                    "remaining": budget.remaining,
                    "reset": int(budget.reset),
                    "seen": int(budget.seen if budget.seen is not None else budget.reset),
                    "counted": {lane: counted.get(lane, 0) for lane in quota.LANES},
                    "held": {lane: held.get(lane, 0) for lane in quota.LANES},
                    "longest": {lane: int(longest.get(lane, 0.0)) for lane in quota.LANES},
                    "sessions": sessions[:MAX_SESSIONS],
                }
            )
            taken.append(Taken(key, resource, identity, budget, counted, held, longest))
    return items, taken


def give_back(taken: list[Taken]) -> None:
    """A report the hub did not take: its counts go into the next one."""
    for item in taken:
        budget = item.budget
        for lane, count in item.counted.items():
            budget.counted[lane] = budget.counted.get(lane, 0) + count
        for lane, count in item.held.items():
            budget.held[lane] = budget.held.get(lane, 0) + count
        for lane, seconds in item.longest.items():
            budget.longest[lane] = max(budget.longest.get(lane, 0.0), seconds)


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _floors(value: object) -> dict[str, int] | None:
    if not isinstance(value, Mapping):
        return None
    found = {lane: _number(value.get(lane)) for lane in ("read", "background")}
    return (
        None if any(number is None for number in found.values()) else {k: v for k, v in found.items() if v is not None}
    )


def take(taken: list[Taken], answer: Mapping[str, Any], now: float) -> list[tuple[Taken, quota.Shared]]:
    """Keep the hub's view of each budget of the report (module docstring, "The answer"); an item that does not name
    a budget of the report or breaks the form is left out. The budgets and the views kept."""
    valid_for = _number(answer.get("valid_for"))
    listed = answer.get("budgets")
    if valid_for is None or not isinstance(listed, list):
        return []
    by_name = {(item.identity, item.resource): item for item in taken}
    kept: list[tuple[Taken, quota.Shared]] = []
    for entry in listed:
        if not isinstance(entry, Mapping):
            continue
        found = by_name.get((entry.get("identity"), entry.get("resource")))  # type: ignore[arg-type]
        numbers = [_number(entry.get(name)) for name in ("limit", "remaining", "reset", "sessions")]
        floors, following = _floors(entry.get("floors")), _floors(entry.get("following"))
        if found is None or floors is None or following is None or not isinstance(entry.get("low"), bool):
            continue
        limit, remaining, reset, sessions = numbers
        if limit is None or remaining is None or reset is None or sessions is None:
            continue
        shared = quota.Shared(
            limit=limit,
            remaining=remaining,
            reset=float(reset),
            sessions=sessions,
            floors=floors,
            low=bool(entry["low"]),
            until=now + valid_for,
            following=following,
        )
        found.budget.shared = shared
        kept.append((found, shared))
    return kept


async def _audit(context: Any, sync: Any, item: Taken, alert: str, value: int) -> None:
    """The outbox audit `runner.alert` of an alarm (module docstring); a store that cannot take it leaves the fact
    line `runner.alert <alert>_unrecorded`."""
    body = {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": "github_budget",
        "target_id": f"{item.identity}.{item.resource}",
        "detail": {"alert": alert, "value": value},
    }
    try:
        async with context.pool.connection() as conn, conn.transaction():
            await sync.enqueue(conn, "audit", body)
    except Exception as exc:
        _line(context, f"runner.alert {alert}_unrecorded error={type(exc).__name__}")


async def alarm(context: Any, sync: Any, taken: list[Taken], kept: list[tuple[Taken, quota.Shared]]) -> list[str]:
    """Raise the alarms of a report (module docstring, "Alarms"); the alarms raised, `<alert> <identity>.<resource>`."""
    reporter = reporter_for(context)
    raised: list[str] = []
    for item in taken:
        window = int(item.budget.reset or 0)
        seconds = max((item.longest.get(lane, 0.0) for lane in ("read", "write") if item.held.get(lane)), default=None)
        if seconds is None or (item.identity, item.resource, HELD_ALERT, window) in reporter.alerted:
            continue
        reporter.alerted.add((item.identity, item.resource, HELD_ALERT, window))
        lanes = ",".join(lane for lane in ("write", "read") if item.held.get(lane))
        _line(
            context,
            f"runner.alert {HELD_ALERT} identity={item.identity} resource={item.resource} lanes={lanes} "
            f"seconds={int(seconds)}",
        )
        await _audit(context, sync, item, HELD_ALERT, int(seconds))
        raised.append(f"{HELD_ALERT} {item.identity}.{item.resource}")
    for item, shared in kept:
        name = (item.identity, item.resource, LOW_ALERT, int(shared.reset))
        if not shared.low or name in reporter.alerted:
            continue
        reporter.alerted.add(name)
        percent = int(100 * shared.remaining / shared.limit) if shared.limit > 0 else 0
        _line(
            context,
            f"runner.alert {LOW_ALERT} identity={item.identity} resource={item.resource} remaining={shared.remaining} "
            f"limit={shared.limit} reset={int(shared.reset)}",
        )
        await _audit(context, sync, item, LOW_ALERT, percent)
        raised.append(f"{LOW_ALERT} {item.identity}.{item.resource}")
    return raised


async def report(context: Any) -> float:
    """One report and its answer (module docstring); the seconds until the next one."""
    settings = github_client.settings_for(context)
    sync = runtime(context)
    if sync is None:
        return PERIOD_S
    items, taken = collect(settings)
    if not items:
        return PERIOD_S
    try:
        answer = await sync.client.request("POST", TARGET, {"budgets": items})
    except HubRefusal as refused:
        give_back(taken)
        _line(context, f"runner.github_budgets report_refused status={refused.status}")
        return PERIOD_S
    except HubTransportError:
        give_back(taken)
        _line(context, "runner.github_budgets report_failed")
        return PERIOD_S
    kept = take(taken, answer, settings.wall())
    if len(kept) != len(taken):
        _line(context, f"runner.github_budgets answer_partial taken={len(taken)} kept={len(kept)}")
    await alarm(context, sync, taken, kept)
    following = _number(answer.get("next"))
    return PERIOD_S if following is None else float(min(max(following, 1), 300))


async def run(context: Any) -> None:
    """The daemon task: one report every period (module docstring)."""
    reporter = reporter_for(context)
    while not context.stopping.is_set():
        period = PERIOD_S
        try:
            period = await report(context)
        except Exception as exc:
            _line(context, f"runner.github_budgets report_crashed error={type(exc).__name__}")
        await events.until(context, reporter.wake, period)
        reporter.wake.clear()
