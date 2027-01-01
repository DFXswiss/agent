"""Cost monitoring of an organization (ADR-1010 section 7; 03-api.md section 4.11b; twin of the web pages
`/o/:org/costs`).

- `costs overview --org`: `GET /v1/orgs/{org}/costs` - the real costs (the charges booked to the organization's
  credit) and the computed costs (the USD equivalent at market prices, never money spent) of a period, side by side
  and never added: totals, the split by cost type, per model, per responsible person (`--all-people`: every person),
  the course per hour or day, the top tasks (`--all-tasks`: every task) and the rates.
- `costs person --org --user`: `GET /v1/orgs/{org}/costs/people/{user}` - one person's tasks of the period with their
  figures, 50 per page; `next_before` (the hub's `next`) is the cursor of `--before`.

Both take the period options `--period today|7d|30d|range`, `--from`, `--to` (only with `range`), `--bucket hour|day`
and `--tz`. `--from` and `--to` take any ISO-8601 instant with a time zone (`2026-12-01T00:00:00Z`,
`2026-12-01T01:00+01:00`); the tool sends it in the hub's time form, UTC with milliseconds (`instant`), and refuses
one without a zone as `invalid_argument`. Everything else goes to the hub unchanged: the hub checks it (`400
request_invalid` with the pointer of the option) and names the span it summed in `from` and `to`.

The order of a list is the hub's too: `--people-sort`, `--tasks-sort` and `--models-sort` of the overview, `--sort`
and `--models-sort` of a person (`<key>_<desc|asc>`; computed, real, the number of tasks of a person, the number of a
task or the tokens of a model; default `computed_desc`). Searching by a name or a title is no hub parameter: the hub
reads neither (names come from the member list, titles are sealed); filter the printed rows.

Every figure is the hub's, summed in SQL; the tool sums nothing and prints the answer as the hub sends it. It adds only
what a reader needs beside it: `labels` (the names of the two kinds of cost), `headline` (both totals as USD text,
display only - the amounts stay micro-USD integers) and the member name of each person (`name`, from the
organization's verified member list; null when the list does not name them or cannot be read).

The function is behind the hub's feature switch `cost_monitoring` (ADR-1010 section 6), asked like work management
(`agent_platform.work`): once per run, before the first request to a route of the feature, with the signed `GET
/v1/config`. While the hub says off - or says nothing, as a hub from before the switch does - the command ends as
`hub_refused` with `reason` `cost_monitoring_off`, and no request reaches a cost route. An answer without the form of
the contract (another organization or person, no totals, no lists) is `response_invalid`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from agent_platform import refusals
from agent_platform.account import Account, Names, unverified
from agent_platform.billing import number
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.work import CONFIG

REASON = "cost_monitoring_off"
FEATURE = "cost_monitoring"
PERIODS = ("today", "7d", "30d", "range")
BUCKETS = ("hour", "day")
KINDS = ("real", "computed")
PEOPLE_SORTS = tuple(f"{key}_{way}" for key in ("computed", "real", "tasks") for way in ("desc", "asc"))
TASK_SORTS = tuple(f"{key}_{way}" for key in ("computed", "real", "number") for way in ("desc", "asc"))
MODEL_SORTS = tuple(f"{key}_{way}" for key in ("computed", "real", "tokens") for way in ("desc", "asc"))
"""The orders the hub offers (03-api.md section 4.11b): `people_sort`, `tasks_sort` / `sort` and `models_sort`."""
LABELS = {"real": "Real costs (charged)", "computed": "Computed costs (equivalent at market prices)"}
"""The names of the two kinds of cost (ADR-1010 section 1), as the web page shows them."""
Work = Callable[[Account, Any, Any], dict[str, Any]]


def switched_off() -> PlatformError:
    """The refusal every cost command ends with on a hub that does not serve the feature."""
    return PlatformError("hub_refused", reason=REASON)


def enabled(account: Account, feature: str = FEATURE) -> bool:
    """Whether the hub has a feature switched on, cost monitoring unless named (the AI value overview names
    `ai_value`): `features.<feature>` of its signed `GET /v1/config` is true. Anything else is off; a failure of the
    request stays what it is (an unreachable hub is not a switched-off one)."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(feature) is True


def require(account: Account) -> None:
    """Ends with `switched_off` unless the hub has cost monitoring on."""
    if not enabled(account):
        raise switched_off()


def command(work: Work) -> Work:
    """A cost command's work: the hub is asked once, before the work runs."""

    def run(account: Account, args: Any, context: Any) -> dict[str, Any]:
        require(account)
        return work(account, args, context)

    return run


def usd(micro: object) -> str | None:
    """Micro-USD as USD text for display (`1234567` -> `"USD 1.234567"`, `1200000` -> `"USD 1.20"`): exact, at least
    two decimals; None for anything that is no finite number."""
    value = number(micro)
    if value is None:
        return None
    text = f"{Decimal(str(value)).scaleb(-6):f}"
    whole, _dot, fraction = text.partition(".")
    fraction = fraction.rstrip("0").ljust(2, "0")
    return f"USD {whole}.{fraction}"


def instant(text: str | None) -> str | None:
    """An ISO-8601 instant with a time zone in the hub's time form (`2026-12-01T00:00:00Z` ->
    `2026-12-01T00:00:00.000Z`; UTC, milliseconds, a finer fraction cut); `invalid_argument` for a text that is no
    instant or names no zone. None stays None."""
    if text is None:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise PlatformError("invalid_argument") from None
    if moment.utcoffset() is None:
        raise PlatformError("invalid_argument")
    try:
        utc = moment.astimezone(UTC)
    except OverflowError:  # an instant at the edge of the calendar has no UTC time (0001-01-01T00:00+05:00)
        raise PlatformError("invalid_argument") from None
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def period_query(args: Any) -> dict[str, str]:
    """The period options as the hub's query parameters; an option not given is left out (the hub's default)."""
    given = {
        "period": args.period,
        "from": instant(args.from_),
        "to": instant(args.to),
        "bucket": args.bucket,
        "tz": args.tz,
    }
    return {key: value for key, value in given.items() if value is not None}


def _path(base: str, query: dict[str, str]) -> str:
    return f"{base}?{urlencode(query)}" if query else base


def _totals(answer: dict[str, Any]) -> dict[str, Any]:
    """The answer's totals with both amounts (`response_invalid` otherwise)."""
    totals = answer.get("totals")
    if not isinstance(totals, dict) or any(number(totals.get(f"{kind}_micro_usd")) is None for kind in KINDS):
        raise unverified("response_invalid")
    return totals


def _rows(value: object) -> list[dict[str, Any]]:
    """A list of the answer whose items are all objects (`response_invalid` otherwise)."""
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise unverified("response_invalid")
    return value


def _headline(totals: dict[str, Any]) -> dict[str, str]:
    return {kind: f"{LABELS[kind]}: {usd(totals[f'{kind}_micro_usd'])}" for kind in KINDS}


class _People:
    """The names of one organization, its members' and its own, read once and only when one is asked for; an
    organization whose names cannot be read names nobody."""

    def __init__(self, account: Account, org: str) -> None:
        self.account = account
        self.org = org
        self.found: Names | None = None

    def _names(self) -> Names:
        if self.found is None:
            try:
                self.found = self.account.names(self.org)
            except PlatformError as error:
                refusals.not_read("names", error, org_id=self.org)
                self.found = Names()
            except (KeyError, TypeError):
                refusals.not_read("names", unverified("response_invalid"), org_id=self.org)
                self.found = Names()
        return self.found

    def name(self, user: object) -> str | None:
        names = self._names()
        return names.members.get(user) if isinstance(user, str) else None

    def owner(self, owner: object) -> str | None:
        """The name of a record's owner: the organization's own when it holds the record itself, else the member's."""
        return self._names().org if owner == self.org else self.name(owner)


def overview(account: Account, org: str, query: dict[str, str], all_people: bool, all_tasks: bool) -> dict[str, Any]:
    """`costs overview` (module docstring); `query` holds the period and the orders."""
    org = uuid_argument(org)
    query = {**query, **({"people": "all"} if all_people else {}), **({"tasks": "all"} if all_tasks else {})}
    answer = account.call("GET", _path(f"/v1/orgs/{segment(org)}/costs", query))
    totals = _totals(answer)
    people, tasks = _rows(answer.get("by_person")), _rows(answer.get("top_tasks"))
    if answer.get("org_id") != org:
        raise unverified("response_invalid")
    names = _People(account, org)
    return {
        **answer,
        "labels": LABELS,
        "headline": _headline(totals),
        "by_person": [{**row, "name": names.name(row.get("user_id"))} for row in people],
        "top_tasks": [{**row, "responsible": names.name(row.get("responsible_id"))} for row in tasks],
    }


def person(account: Account, org: str, user: str, query: dict[str, str], before: str | None) -> dict[str, Any]:
    """`costs person` (module docstring)."""
    org, user = uuid_argument(org), uuid_argument(user)
    query = {**query, **({"before": before} if before is not None else {})}
    answer = account.call("GET", _path(f"/v1/orgs/{segment(org)}/costs/people/{segment(user)}", query))
    totals = _totals(answer)
    tasks = _rows(answer.get("tasks"))
    following = answer.get("next")
    paged = following is None or isinstance(following, str)
    if answer.get("org_id") != org or answer.get("user_id") != user or not paged:
        raise unverified("response_invalid")
    shown = {key: value for key, value in answer.items() if key != "next"}
    return {
        **shown,
        "name": _People(account, org).name(user),
        "labels": LABELS,
        "headline": _headline(totals),
        "tasks": tasks,
        "next_before": following or None,
    }


def _given(**options: str | None) -> dict[str, str]:
    return {key: value for key, value in options.items() if value is not None}


def _overview(account: Account, args: Any, context: Context) -> dict[str, Any]:
    orders = _given(people_sort=args.people_sort, tasks_sort=args.tasks_sort, models_sort=args.models_sort)
    query = {**period_query(args), **orders}
    return overview(account, args.org, query, args.all_people, args.all_tasks)


def _person(account: Account, args: Any, context: Context) -> dict[str, Any]:
    query = {**period_query(args), **_given(sort=args.sort, models_sort=args.models_sort)}
    return person(account, args.org, args.user, query, args.before)


def _period_options(sub: Any) -> None:
    sub.add_argument("--org", required=True)
    sub.add_argument("--period", choices=PERIODS, help="today (default), 7d, 30d or range (with --from and --to)")
    sub.add_argument(
        "--from", dest="from_", help="start of a range: ISO-8601 with a time zone, e.g. 2026-12-01T00:00:00Z"
    )
    sub.add_argument("--to", help="end of a range, excluded (ISO-8601 with a time zone; default now)")
    sub.add_argument("--bucket", choices=BUCKETS, help="hour (spans of at most 7 days) or day")
    sub.add_argument("--tz", help="time zone of today and the day buckets (default UTC)")


def register(tree: Tree) -> None:
    group = tree.group("costs", "cost monitoring of an organization: real and computed costs per person and type")
    words = (
        "kosten kostenübersicht monitoring mitarbeiter person personen kostenart cpu ram speicher token modell verlauf "
        "echte berechnete gegenwert costs cost overview people person type vcpu memory disk egress mac tokens model "
        "real computed charged equivalent spend who"
    )
    sub = tree.command(
        group,
        "overview",
        command(_overview),
        "an org's real and computed costs of a period: by type, model and person, the course and the top tasks",
        example="agent-platform costs overview --org <org_id> --period 7d",
        words=words,
        then="agent-platform costs person --org <org_id> --user <user_id>",
        trim="first",
    )
    _period_options(sub)
    sub.add_argument("--all-people", action="store_true", help="every person instead of the top 10")
    sub.add_argument("--all-tasks", action="store_true", help="up to 1000 tasks instead of the top 10")
    sub.add_argument("--people-sort", choices=PEOPLE_SORTS, help="order of the people (default computed_desc)")
    sub.add_argument("--tasks-sort", choices=TASK_SORTS, help="order of the tasks (default computed_desc)")
    sub.add_argument("--models-sort", choices=MODEL_SORTS, help="order of the models (default computed_desc)")
    sub = tree.command(
        group,
        "person",
        command(_person),
        "one person's tasks with their real and computed costs of a period (50 per page)",
        example="agent-platform costs person --org <org_id> --user <user_id> --period 30d",
        words=words,
        then="agent-platform task usage --task <task_id>",
        trim="first",
    )
    _period_options(sub)
    sub.add_argument("--user", required=True)
    sub.add_argument("--before", help="the next_before of the previous page (with the same --sort)")
    sub.add_argument("--sort", choices=TASK_SORTS, help="order of the tasks (default computed_desc)")
    sub.add_argument("--models-sort", choices=MODEL_SORTS, help="order of the models (default computed_desc)")
