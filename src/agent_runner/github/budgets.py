"""The daemon's GitHub budgets to the hub and the hub's shared view back (ADR-1051 section 2; hub side
`agent_hub.github_budgets`).

Every central executor counts against the same GitHub budget of an identity (an App installation, an account), but a
daemon only sees GitHub's answers to its own requests. On 2026-12-12 three daemons kept their own reserves of the App
installation's `core` budget on their own figures, and the budget reached GitHub's own 0.

**The report** (`report`, the daemon task `run`): every `PERIOD_S` seconds - or the period the hub's last answer named
(`next`) - `POST /v1/device/github-budgets` with every budget GitHub named to this daemon (`collect`): its identity
(`identity_of`: the rate gate's key `account:<id>`, `installation:<id>` or `app:<id>`, any other key only as a digest),
the resource, GitHub's limit, remaining and reset and the time of that word (`seen`), what the daemon counted, held
and held longest per lane since its last report (`quota.Budget.drained`) and the sessions that spent a read of
their own in the window (neither background work nor writes count, `quota.Budget.spend`). A report the hub surely did
not take (never sent, refused) gives its counts back (`give_back`), so the next one carries them; one that went out
without an answer that verifies may have been counted and gives nothing back (`Unconfirmed`).

**The answer** (`take`): the hub's view of each budget across every daemon - limit, remaining, reset, sessions, the
floors of its lanes and, from a hub that names it, the floor of the fair share (`fair`) - kept on the budget
(`quota.Shared`) for `valid_for` seconds. The scheduler goes by it (`quota.Budget.basis`). A
hub that does not answer, refuses (`403`: an organization's own device; the view is the platform's) or answers
something else changes nothing: once the last view has run out the daemon goes by GitHub's word to it alone, and no
request ever waits for the hub. After a `403` the hub is not asked again for `events.REFUSED_S`
(`Reporter.refused_until`, the back-off of the event feed's `403`).

**The breakdown** (ADR-1914): once the hub's answer names `breakdown: true`, each budget item also carries the
requests of that identity and resource since the last report by type of work (`quota.CALLER`: an operation type,
`keeper`, `outcomes`, `auto_merge`, `auto_merge_attempt`, `other`), endpoint (`quota.endpoint_of`, a fixed set) and
outcome (`quota.OUTCOMES`: `counted` asked GitHub, the others were answered without a request) - `calls`, at most
`MAX_CALLS` - and the counted ones per session (`session_calls`); the client counts them on the budget
(`quota.Budget.tally`). Before such an answer every collect drops them, so the first report that carries them names
only its own interval. The daemon only counts and reports; the hub keeps and shows them.

**The CI controller** (`agent_runner.ci`): a fourth consumer of the same App installation, with rate gates of its
own. It collects its budgets the same way (`collect`) and hands its report over the local socket to the CI area of
this daemon (`ci.area.Area.budgets`), which sends it through `exchange` and answers the hub's view; the controller
keeps it (`take`).

**Webhook alarms** (ADR-1051 section 5; the hub decides, `agent_hub.github_budgets.view`): at its start and every
`APPS_S` the daemon reads the events of every App it acted through (`GET /app` with the App's JWT, `read_apps`;
`client.GitHubSettings.apps`) and reports them (`apps`); the CI controller reports its own App's and the open pull
requests per GitHub owner of the repositories it follows (`owners`). The hub answers the events an App lacks and the
owners whose active hook has had no delivery for 30 minutes while they have open pull requests.

**Alarms** (`alarm`): the fact line `runner.alert <alert> ...` and the outbox audit `runner.alert`, once per target and
window:

- `github_person_held` (target `github_budget`/`<identity>.<resource>`, `value`: the longest hold in seconds; per window
  of the budget): a request of a read or a write - a step a person waits for - was held for the quota. Rule
  `agent-hub-github-quota-wait` alarms the operator on the same fact from the hub's counter (ADR-1914).
- `github_budget_low` (same target, `value`: the share left in percent): the hub's view says less than 30 % of the
  budget is left while the reset is more than 15 minutes away (rule `agent-hub-github-budget-low`).
- `github_app_events` (target `github_app`/`<slug>`, `value`: the events missing; per hour): the App's webhook does not
  send every event the platform routes (rule `agent-hub-github-app-events-missing`).
- `github_webhook_silent` (target `github_hook`/`<owner>`, `value`: seconds since the last delivery; per hour): the
  owner's hook has been silent for 30 minutes while it has open pull requests (rule `agent-hub-github-hook-silent`).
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
APPS_S = 3600.0
"""How often the daemon reads the events of its Apps (`GET /app`) after the first time."""
MAX_BUDGETS = 64
MAX_SESSIONS = 200
MAX_APPS = 20
MAX_EVENTS = 100
MAX_OWNERS = 100
MAX_CALLS = 400
"""The breakdown items a report carries at most in all its budgets together (the hub's `routes.MAX_CALLS`, which
refuses a report with more): the hub writes them in one statement within its maximum. The first ones in the report's
order go; the rest stays on its budget for the next report (`_within`), and the hub ranks them (E-76)."""
MAX_SESSION_CALLS = 200
"""The session counts a report carries at most in all its budgets together (the hub's `routes.MAX_SESSION_CALLS`)."""
HELD_ALERT = "github_person_held"
LOW_ALERT = "github_budget_low"
APP_ALERT = "github_app_events"
SILENT_ALERT = "github_webhook_silent"
BUDGET, APP, HOOK = "github_budget", "github_app", "github_hook"
"""The audit targets of the alarms."""
_PLAIN_RE = re.compile(r"^(account|installation|app):[0-9]{1,20}$")
_SESSION_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,33}$")
_EVENT_RE = re.compile(r"^[a-z_]{1,64}$")
_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}$")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_ENDPOINT_RE = re.compile(r"^(GET|POST|PATCH|PUT|DELETE|HEAD) /[A-Za-z0-9_./{}*-]{0,200}$")


@dataclass
class Reporter:
    """The daemon's state of the reports: the alarms already raised (key, key, alarm, window), the event that ends the
    pause between two reports when the daemon stops, the events of its Apps by slug and when they were last read."""

    alerted: set[tuple[str, str, str, int]] = field(default_factory=set)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    events: dict[str, list[str]] = field(default_factory=dict)
    apps_read: float = float("-inf")
    refused_until: float = float("-inf")
    """Until when the hub is not asked after it refused the device (`403`, `events.REFUSED_S`)."""
    breakdown: bool = False
    """The hub's last answer named `breakdown: true`: it takes the breakdown of a budget (ADR-1914), so the next report
    carries it; a hub that does not name it gets reports without (its contract refuses unknown fields)."""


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
    calls: dict[tuple[str, str, str], int] = field(default_factory=dict)
    session_calls: dict[str, int] = field(default_factory=dict)


def _calls(found: Mapping[tuple[str, str, str], int]) -> dict[tuple[str, str, str], int]:
    """The breakdown labels of a budget in the contract's form (module docstring, "The breakdown"), in the order the
    client counted them; a label outside the form is left out (`give_back` keeps nothing of it either). The device
    neither orders nor picks them: the hub ranks (E-76, ADR-820)."""
    return {
        (kind, endpoint, outcome): count
        for (kind, endpoint, outcome), count in found.items()
        if count > 0 and _KIND_RE.fullmatch(kind) and _ENDPOINT_RE.fullmatch(endpoint) and outcome in quota.OUTCOMES
    }


def _session_calls(found: Mapping[str, int]) -> dict[str, int]:
    """The counted requests per session in the contract's form, in the order the client counted them."""
    return {session: count for session, count in found.items() if count > 0 and _SESSION_RE.fullmatch(session)}


def _within(found: dict[Any, int], room: int, carried: dict[Any, int]) -> dict[Any, int]:
    """The first `room` entries of `found` in its order - a plain cut to the contract's bound per report, no ranking -
    and the rest added to `carried` (the budget's own counts), so the next report carries it and nothing is lost."""
    kept: dict[Any, int] = {}
    for key, count in found.items():
        if len(kept) < room:
            kept[key] = count
        else:
            carried[key] = carried.get(key, 0) + count
    return kept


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


def held_lines(context: Any, gates: Mapping[str, Any]) -> None:
    """The line `runner.github_budgets floor_held` of each floor that held a request of a budget since the last report,
    at most one per budget, floor and minute (`quota.Budget.held_facts`): which floor held it (`read`, `fair`,
    `background`), the remaining, the floor, the limit, the end of the daemon's own window and the view's."""
    for key, gate in sorted(gates.items()):
        identity = identity_of(key)
        for resource, budget in sorted(gate.budgets.items()):
            for facts in budget.held_facts():
                _line(context, f"runner.github_budgets floor_held identity={identity} resource={resource} {facts}")


def collect(gates: Mapping[str, Any], *, breakdown: bool = False) -> tuple[list[dict[str, Any]], list[Taken]]:
    """The budget items of a report from rate gates by key (`client.RateGate`) and what it took of each budget (module
    docstring), at most `MAX_BUDGETS`; with `breakdown` (the hub's last answer took it) each item also carries the
    requests by type, endpoint and outcome and the counted ones per session since the last report (ADR-1914). Those
    are drained on every collect and dropped without `breakdown`, also for a budget the report leaves out: the first
    report that carries them names only its own interval, never everything since the process started."""
    items: list[dict[str, Any]] = []
    taken: list[Taken] = []
    room_calls, room_sessions = MAX_CALLS, MAX_SESSION_CALLS
    for key, gate in sorted(gates.items()):
        for resource, budget in sorted(gate.budgets.items()):
            if budget.limit is None or budget.remaining is None or budget.reset is None or len(items) >= MAX_BUDGETS:
                budget.drained_calls()  # nobody takes them: dropped, so they never pile up
                continue
            counted, held, longest = budget.drained()
            identity = identity_of(key)
            own = budget.spent.get(budget.reset, {})  # the sessions of the window of the reported word
            sessions = sorted(session for session in own if _SESSION_RE.fullmatch(session))
            item: dict[str, Any] = {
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
            calls: dict[tuple[str, str, str], int] = {}
            per_session: dict[str, int] = {}
            drained = budget.drained_calls()
            if breakdown:
                calls = _within(_calls(drained[0]), room_calls, budget.calls)
                per_session = _within(_session_calls(drained[1]), room_sessions, budget.session_calls)
                room_calls, room_sessions = room_calls - len(calls), room_sessions - len(per_session)
                item["calls"] = [
                    {"kind": kind, "endpoint": endpoint, "outcome": outcome, "count": count}
                    for (kind, endpoint, outcome), count in calls.items()
                ]
                item["session_calls"] = [{"session": session, "count": count} for session, count in per_session.items()]
            items.append(item)
            taken.append(Taken(key, resource, identity, budget, counted, held, longest, calls, per_session))
    return items, taken


def give_back(taken: list[Taken]) -> None:
    """A report the hub surely did not take (`exchange`): its counts go into the next one. Never for a report the hub
    may have counted (`Unconfirmed`): the next report would carry them again and the hub would add them twice."""
    for item in taken:
        budget = item.budget
        for lane, count in item.counted.items():
            budget.counted[lane] = budget.counted.get(lane, 0) + count
        for lane, count in item.held.items():
            budget.held[lane] = budget.held.get(lane, 0) + count
        for lane, seconds in item.longest.items():
            budget.longest[lane] = max(budget.longest.get(lane, 0.0), seconds)
        for key, count in item.calls.items():
            budget.calls[key] = budget.calls.get(key, 0) + count
        for session, count in item.session_calls.items():
            budget.session_calls[session] = budget.session_calls.get(session, 0) + count


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _floors(value: object) -> dict[str, int] | None:
    """The floors of the lanes (`read`, `background`, both required), the floor of the fair share (`fair`) and the one of
    the writes (`write`), each of these two kept only when the hub named it as a number: an older hub names none, and
    the scheduler then holds as before."""
    if not isinstance(value, Mapping):
        return None
    found = {lane: _number(value.get(lane)) for lane in ("read", "background")}
    if any(number is None for number in found.values()):
        return None
    kept = {k: v for k, v in found.items() if v is not None}
    for name in ("fair", "write"):
        number = _number(value.get(name))
        if number is not None:
            kept[name] = number
    return kept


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


def period_of(answer: Mapping[str, Any]) -> float:
    """The seconds to the next report the hub named (`next`, 1 to 300), else `PERIOD_S`."""
    following = _number(answer.get("next"))
    return PERIOD_S if following is None else float(min(max(following, 1), 300))


def app_events(answer: Any) -> tuple[str, list[str]] | None:
    """`(slug, events)` of GitHub's answer to `GET /app`, None when it does not have that form."""
    data = answer.data if isinstance(answer.data, dict) else {}
    slug, events = data.get("slug"), data.get("events")
    if not isinstance(slug, str) or _SLUG_RE.fullmatch(slug) is None or not isinstance(events, list):
        return None
    if not all(isinstance(event, str) and _EVENT_RE.fullmatch(event) for event in events):
        return None
    return slug, sorted(set(events))[:MAX_EVENTS]


async def read_apps(context: Any, now: float) -> None:
    """At the daemon's start and every `APPS_S`: the events of every App the daemon acted through (`GET /app` with the
    App's JWT, `client.GitHubSettings.apps`; module docstring, "Webhook alarms"). A read that fails is logged and asked
    again at the next report."""
    from agent_runner.github import ops  # noqa: PLC0415 - ops imports the identity area, which needs this module late

    reporter = reporter_for(context)
    settings = github_client.settings_for(context)
    if not settings.apps or now - reporter.apps_read < APPS_S:
        return
    complete = True
    for found in list(settings.apps.values())[:MAX_APPS]:
        try:
            async with ops.jwt_client(context, found) as client:
                named = app_events(await client.request("GET", "/app"))
        except Exception as exc:  # a key that does not sign, GitHub out of reach: asked again next time
            _line(context, f"runner.github_budgets app_unread app_id={found.app_id} error={type(exc).__name__}")
            complete = False
            continue
        if named is None:
            _line(context, f"runner.github_budgets app_invalid app_id={found.app_id}")
            complete = False
            continue
        reporter.events[named[0]] = named[1]
    if complete:
        reporter.apps_read = now


async def _audit(context: Any, sync: Any, target: tuple[str, str], alert: str, value: int) -> None:
    """The outbox audit `runner.alert` of an alarm (module docstring); a store that cannot take it leaves the fact
    line `runner.alert <alert>_unrecorded`."""
    body = {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": target[0],
        "target_id": target[1],
        "detail": {"alert": alert, "value": value},
    }
    try:
        async with context.pool.connection() as conn, conn.transaction():
            await sync.enqueue(conn, "audit", body)
    except Exception as exc:
        _line(context, f"runner.alert {alert}_unrecorded error={type(exc).__name__}")


def _entries(answer: Mapping[str, Any], name: str) -> list[Mapping[str, Any]]:
    found = answer.get(name)
    return [entry for entry in found if isinstance(entry, Mapping)] if isinstance(found, list) else []


async def alarm(context: Any, sync: Any, body: Mapping[str, Any], answer: Mapping[str, Any], now: float) -> list[str]:
    """Raise the alarms of a report and the hub's answer (module docstring, "Alarms"), each once per its window; the
    alarms raised, `<alert> <target>`."""
    reporter = reporter_for(context)
    raised: list[str] = []

    async def once(key: tuple[str, str, str, int], target: tuple[str, str], value: int, facts: str) -> None:
        if key in reporter.alerted:
            return
        reporter.alerted.add(key)
        _line(context, f"runner.alert {key[2]} {facts}")
        await _audit(context, sync, target, key[2], value)
        raised.append(f"{key[2]} {target[1]}")

    for item in body.get("budgets", []):
        identity, resource, held, longest = item["identity"], item["resource"], item["held"], item["longest"]
        lanes = [lane for lane in ("write", "read") if held.get(lane)]
        if lanes:
            seconds = max(int(longest.get(lane, 0)) for lane in lanes)
            facts = f"identity={identity} resource={resource} lanes={','.join(lanes)} seconds={seconds}"
            await once(
                (identity, resource, HELD_ALERT, int(item["reset"])), (BUDGET, f"{identity}.{resource}"), seconds, facts
            )
    for entry in _entries(answer, "budgets"):
        limit, remaining, reset = (_number(entry.get(name)) for name in ("limit", "remaining", "reset"))
        if entry.get("low") is not True or limit is None or remaining is None or reset is None:
            continue
        identity, resource = str(entry.get("identity")), str(entry.get("resource"))
        percent = int(100 * remaining / limit) if limit > 0 else 0
        facts = f"identity={identity} resource={resource} remaining={remaining} limit={limit} reset={reset}"
        await once((identity, resource, LOW_ALERT, reset), (BUDGET, f"{identity}.{resource}"), percent, facts)
    hour = int(now // 3600)
    for entry in _entries(answer, "apps"):
        slug, missing = entry.get("slug"), entry.get("missing")
        if (
            not isinstance(slug, str)
            or _SLUG_RE.fullmatch(slug) is None
            or not isinstance(missing, list)
            or not missing
        ):
            continue
        names = ",".join(str(name) for name in missing)
        await once((slug, "", APP_ALERT, hour), (APP, slug), len(missing), f"app={slug} missing={names}")
    for entry in _entries(answer, "owners"):
        owner, quiet = entry.get("owner"), _number(entry.get("silent_s"))
        if entry.get("silent") is not True or not isinstance(owner, str) or _OWNER_RE.fullmatch(owner) is None:
            continue
        value = quiet or 0
        await once((owner, "", SILENT_ALERT, hour), (HOOK, owner), value, f"owner={owner} silent_s={value}")
    return raised


class Unconfirmed(Exception):
    """A report that went out to the hub without an answer that verifies (`exchange`): the hub may have counted it."""


async def exchange(context: Any, body: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """One report to the hub (`POST /v1/device/github-budgets`) and its alarms; the hub's answer, None when the hub
    surely did not take it (no hub runtime, a verified refusal, the request never went out), `Unconfirmed` when it went
    out and no answer verifies (a lost or broken answer, a deadline after it went out): the hub adds every report's
    counts to its minutes (`agent_hub.github_budgets.store.record`), so the counts of such a report are not given back
    (`give_back`) - sent again, they would count twice. The daemon's own report and the CI controller's
    (`agent_runner.ci.area.Area.budgets`) both go through it."""
    sync = runtime(context)
    if sync is None:
        return None
    reporter = reporter_for(context)
    now = github_client.settings_for(context).wall()
    if now < reporter.refused_until:  # a hub that refused the device (`403`) is not asked again for a while
        return None
    try:
        answer = await sync.client.request("POST", TARGET, dict(body))
    except HubRefusal as refused:
        if refused.status == 403:  # an organization's own device: the view is the platform's (as `events.pull`)
            reporter.refused_until = now + events.REFUSED_S
        _line(context, f"runner.github_budgets report_refused status={refused.status}")
        return None
    except HubTransportError as failed:
        if failed.reason == "hub_unreachable" and failed.sent is not True:
            _line(context, "runner.github_budgets report_failed")
            return None
        _line(context, f"runner.github_budgets report_unconfirmed reason={failed.reason}")
        raise Unconfirmed(failed.reason) from None
    await alarm(context, sync, body, answer, github_client.settings_for(context).wall())
    return answer


async def report(context: Any) -> float:
    """One report of the daemon and its answer (module docstring); the seconds until the next one."""
    settings = github_client.settings_for(context)
    reporter = reporter_for(context)
    await read_apps(context, settings.wall())
    items, taken = collect(settings.gates, breakdown=reporter.breakdown)
    held_lines(context, settings.gates)
    apps = [{"slug": slug, "events": events} for slug, events in sorted(reporter.events.items())]
    if not items and not apps:
        return PERIOD_S
    try:
        answer = await exchange(context, {"budgets": items, "apps": apps, "owners": []})
    except Unconfirmed:  # the hub may have counted it: its counts are not sent again
        return PERIOD_S
    if answer is None:
        give_back(taken)
        return PERIOD_S
    reporter.breakdown = answer.get("breakdown") is True
    kept = take(taken, answer, settings.wall())
    if len(kept) != len(taken):
        _line(context, f"runner.github_budgets answer_partial taken={len(taken)} kept={len(kept)}")
    return period_of(answer)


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
