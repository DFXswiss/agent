"""The AI value overview of an organization (ADR-1164 section 7; 03-api.md section 4.11b; twin of the web page
`/o/:org/costs/value`).

- `costs value --org`: `GET /v1/orgs/{org}/costs/value` - the tokens of a period valued twice, as the API value (the
  list-price value the platform records, without work-VM compute) and as the subscription value (the subscription cost
  of the period spread over every token of it): totals, both prices per million tokens, the factor (`factor_reason`:
  the hub's code of why it is null, printed as it comes), the tiers with
  their prices, the course per bucket, the tasks (`--all-tasks`: up to 1000), the people (`--all-people`: every
  person), the models, the caps and the assumptions as codes. Nothing is charged; both are comparison values and never
  added. The period options and their forms are those of `costs overview` (`agent_platform.costs`); the orders are
  `--tasks-sort`, `--people-sort` and `--models-sort` (`api`, `subscription`, `tokens`; tasks also `number`, people
  also `tasks`; each `_desc` or `_asc`; default `api_desc`).
- `costs value-settings --org`: `GET /v1/orgs/{org}/costs/value/settings` (admins) - the stored settings: the newest
  monthly price of every tier that has one and the newest tier of every subscription that has one.
- `costs value-settings --org [--price TIER=USD|none]... [--tier SUBSCRIPTION=TIER|none]...`: `PUT
  /v1/orgs/{org}/costs/value/settings` (admins) - the monthly price of a subscription tier (USD with at most six
  decimals, converted to micro-USD exactly; `none`: no price from now on) and the tier of a subscription (`none`: no
  tier). Each tier and each subscription at most once; the entries are checked by their form here
  (`invalid_argument`, `reason` `ai_value_setting_invalid`, `option` the entry), the tier names by the hub. The hub
  answers the settings after the write with the rows it added (`written`), printed as they come. A member who is no
  admin gets `not_admin` for the read and the write (the write also anyone else of a known organization, the hub's
  `403`); a reader who is no member, or an unknown organization, gets the hub's `not_found`; an entry the hub refuses
  (`400 request_invalid` with its pointer: an unknown tier, a subscription the organization does not count, a tier that
  is no plan of the subscription's provider (`offered_tiers` of `costs value`), an amount above the hub's bound) is
  `hub_refused`, `reason` `ai_value_setting_refused`, with the hub's `pointers` and the command-line entries they name
  (`options`).

Every figure, share and order is the hub's; the tool computes nothing. It adds only what a reader needs beside it:
`labels` (the names of the two values), `headline` (both values as USD text, display only - the amounts stay micro-USD
integers), the member name of each person (`name` of a person, `responsible` of a task, `set_by_name` of a setting,
`owner_name` of a subscription's `owner_id`, which is the organization's own name when the organization itself holds
the subscription; from the organization's verified names, null when they do not name them or cannot be read, or the hub
names no owner) and the `title` of a subscription (its address, else its ID,
`subscriptions.OwnNames.title`). Each subscription names its `provider` as the hub sends it: `claude`, `openai` or, in
the settings, null for a record that no longer exists. The assumption codes (`assumptions`) are printed as the hub
sends them.

The function is behind the hub's feature switch `ai_value` (ADR-1164 section 6), independent of `cost_monitoring`:
asked once per run, before the first request to a route of the feature, with the signed `GET /v1/config`. While the
hub says off - or says nothing, as a hub from before the switch does - the command ends as `hub_refused` with `reason`
`ai_value_off`, and no request reaches a route of the feature. An answer without the form of the contract (another
organization, no totals or values, no lists) is `response_invalid`.
"""

from __future__ import annotations

import re
from typing import Any

from agent_platform import costs
from agent_platform.account import Account, unverified
from agent_platform.billing import number
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.subscriptions import OwnNames

FEATURE = "ai_value"
REASON = "ai_value_off"
INVALID = "ai_value_setting_invalid"
REFUSED = "ai_value_setting_refused"
VIEWS = ("api", "subscription")
TASK_SORTS = tuple(f"{key}_{way}" for key in ("api", "subscription", "tokens", "number") for way in ("desc", "asc"))
PEOPLE_SORTS = tuple(f"{key}_{way}" for key in ("api", "subscription", "tokens", "tasks") for way in ("desc", "asc"))
MODEL_SORTS = tuple(f"{key}_{way}" for key in ("api", "subscription", "tokens") for way in ("desc", "asc"))
"""The orders the hub offers (`contracts/api/org-costs-value.request.json`)."""
LABELS = {
    "api": "API value (the tokens at API list prices)",
    "subscription": "Subscription value (the subscription cost spread over the tokens)",
}
"""The names of the two values (ADR-1164 section 1), as the web page shows them."""
NONE = "none"
AMOUNT = re.compile(r"([0-9]{1,13})(?:\.([0-9]{1,6}))?")
"""A monthly price in USD: ASCII digits, at most six decimals (a micro-USD); the hub bounds the amount."""


def switched_off() -> PlatformError:
    """The refusal every AI value command ends with on a hub that does not serve the feature."""
    return PlatformError("hub_refused", reason=REASON)


def require(account: Account) -> None:
    """Ends with `switched_off` unless `features.ai_value` of the hub's signed `GET /v1/config` is true; a failure of
    the request stays what it is (an unreachable hub is not a switched-off one)."""
    if not costs.enabled(account, FEATURE):
        raise switched_off()


def micro_usd(text: str) -> int | None:
    """A monthly price in USD as integer micro-USD, exact (`"20"` -> 20000000, `"0.000001"` -> 1); None for `none`.
    `ValueError` for anything else: a sign, an exponent, more than six decimals."""
    if text == NONE:
        return None
    found = AMOUNT.fullmatch(text)
    if found is None:
        raise ValueError(f"no amount in USD: {text!r}")
    whole, fraction = found.group(1), found.group(2) or ""
    return int(whole) * 1_000_000 + int(fraction.ljust(6, "0"))


def _invalid(option: str) -> PlatformError:
    return PlatformError("invalid_argument", reason=INVALID, option=option)


def _pair(option: str, text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key or not value:
        raise _invalid(f"{option} {text}")
    return key, value


def settings_body(prices: list[str], tiers: list[str]) -> tuple[dict[str, Any], dict[str, str]]:
    """The body of the `PUT` from `--price` and `--tier` (at least one of them), and the command-line entry of each
    pointer of the body (to name the entry a refusal of the hub points at)."""
    entries: dict[str, str] = {}
    body: dict[str, Any] = {}
    seen: set[str] = set()
    for index, text in enumerate(prices):
        tier, amount = _pair("--price", text)
        try:
            micro = micro_usd(amount)
        except ValueError:
            raise _invalid(f"--price {text}") from None
        if tier in seen:
            raise _invalid(f"--price {text}")
        seen.add(tier)
        body.setdefault("prices", []).append({"tier": tier, "monthly_price_micro_usd": micro})
        entries[f"/prices/{index}"] = f"--price {text}"
    seen = set()
    for index, text in enumerate(tiers):
        subscription, tier = _pair("--tier", text)
        try:
            subscription = uuid_argument(subscription)
        except PlatformError:
            raise _invalid(f"--tier {text}") from None
        if subscription in seen:
            raise _invalid(f"--tier {text}")
        seen.add(subscription)
        assignment = {"subscription_id": subscription, "tier": None if tier == NONE else tier}
        body.setdefault("assignments", []).append(assignment)
        entries[f"/assignments/{index}"] = f"--tier {text}"
    return body, entries


def _refusal(error: PlatformError, entries: dict[str, str]) -> PlatformError:
    """The hub's refusal of the settings in the tool's words (module docstring), else as it came."""
    code = error.fields.get("hub_error")
    if code == "forbidden":
        return PlatformError("not_admin", **error.fields)
    pointers = error.detail.get("pointers")
    if code == "request_invalid" and isinstance(pointers, list) and pointers:
        named = [
            entry
            for key, entry in entries.items()
            if any(isinstance(p, str) and (p == key or p.startswith(f"{key}/")) for p in pointers)
        ]
        fields = {**error.fields, "reason": REFUSED, "pointers": pointers, "options": named}
        return PlatformError("hub_refused", **fields)
    return error


def _value_query(args: Any) -> dict[str, str]:
    return {
        **costs.period_query(args),
        **({"people": "all"} if args.all_people else {}),
        **({"tasks": "all"} if args.all_tasks else {}),
        **costs._given(tasks_sort=args.tasks_sort, people_sort=args.people_sort, models_sort=args.models_sort),
    }


def _rows(answer: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """The list `name` of the answer, its items all objects (`agent_platform.costs._rows`: `response_invalid`)."""
    return costs._rows(answer.get(name))


def _views(answer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Both views with their value (`response_invalid` otherwise)."""
    found: dict[str, Any] = {view: answer.get(view) for view in VIEWS}
    for view in found.values():
        if not isinstance(view, dict) or number(view.get("value_micro_usd")) is None:
            raise unverified("response_invalid")
    return found


def value(account: Account, org: str, query: dict[str, str]) -> dict[str, Any]:
    """`costs value` (module docstring)."""
    org = uuid_argument(org)
    require(account)
    answer = account.call("GET", costs._path(f"/v1/orgs/{segment(org)}/costs/value", query))
    views = _views(answer)
    tasks, people, models = (_rows(answer, name) for name in ("tasks", "people", "models"))
    if answer.get("org_id") != org or not isinstance(answer.get("totals"), dict):
        raise unverified("response_invalid")
    subscriptions = answer.get("subscriptions")
    if subscriptions is not None:
        subscriptions = _rows(answer, "subscriptions")
    names = costs._People(account, org)
    shown = {
        **answer,
        "labels": LABELS,
        "headline": {view: f"{LABELS[view]}: {costs.usd(views[view]['value_micro_usd'])}" for view in VIEWS},
        "tasks": [{**row, "responsible": names.name(row.get("responsible_id"))} for row in tasks],
        "people": [{**row, "name": names.name(row.get("user_id"))} for row in people],
        "models": models,
    }
    if subscriptions is not None:
        titles = OwnNames(account)
        shown["subscriptions"] = [_subscription(row, names, titles) for row in subscriptions]
    return shown


def _subscription(row: dict[str, Any], names: costs._People, titles: OwnNames) -> dict[str, Any]:
    """A subscription row with its `title` (its address) and the name of its owner (`owner_name`: a member
    or the organization)."""
    record = row.get("subscription_id")
    title = titles.addressed(record, row)["title"] if isinstance(record, str) else None
    shown = {key: value for key, value in row.items() if key != "address"}  # sealed: opened for the title
    return {**shown, "title": title, "owner_name": names.owner(row.get("owner_id"))}


def settings(account: Account, org: str, prices: list[str], tiers: list[str]) -> dict[str, Any]:
    """`costs value-settings` (module docstring): without an entry the stored settings (`GET`), else the write
    (`PUT`); both answers are shown alike, the write's with `written`."""
    org = uuid_argument(org)
    path = f"/v1/orgs/{segment(org)}/costs/value/settings"
    body, entries = settings_body(prices, tiers) if prices or tiers else (None, {})
    require(account)
    try:
        answer = account.call("GET", path) if body is None else account.call("PUT", path, body)
    except PlatformError as error:
        raise _refusal(error, entries) from None
    stored_prices, assignments = _rows(answer, "prices"), _rows(answer, "assignments")
    written = body is None or isinstance(answer.get("written"), dict)
    if answer.get("org_id") != org or not written:
        raise unverified("response_invalid")
    names = costs._People(account, org)
    titles = OwnNames(account)
    return {
        **answer,
        "prices": [{**row, "set_by_name": names.name(row.get("set_by"))} for row in stored_prices],
        "assignments": [
            {**_subscription(row, names, titles), "set_by_name": names.name(row.get("set_by"))} for row in assignments
        ],
    }


def _value(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return value(account, args.org, _value_query(args))


def _settings(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return settings(account, args.org, args.price or [], args.tier or [])


def register(tree: Tree) -> None:
    group = tree.group("costs", "cost monitoring of an organization: real and computed costs per person and type")
    words = (
        "ki wert ai value abo abonnement subscription api listenpreis list price vergleich comparison faktor factor "
        "pro million token tier stufe preis price monatlich monthly gegenwert worth sparen savings"
    )
    sub = tree.command(
        group,
        "value",
        _value,
        "an org's tokens of a period as API value and subscription value: per million, factor, tiers, tasks, people",
        example="agent-platform costs value --org <org_id> --period 30d",
        words=words,
        then="agent-platform costs value-settings --org <org_id> --price max_20x=200",
        trim="first",
    )
    costs._period_options(sub)
    sub.add_argument("--all-people", action="store_true", help="every person instead of the top 10")
    sub.add_argument("--all-tasks", action="store_true", help="up to 1000 tasks instead of the top 10")
    sub.add_argument("--tasks-sort", choices=TASK_SORTS, help="order of the tasks (default api_desc)")
    sub.add_argument("--people-sort", choices=PEOPLE_SORTS, help="order of the people (default api_desc)")
    sub.add_argument("--models-sort", choices=MODEL_SORTS, help="order of the models (default api_desc)")
    sub = tree.command(
        group,
        "value-settings",
        _settings,
        "the AI value's monthly price per subscription tier and tier of each subscription; --price/--tier set them"
        " (admins)",
        writes=True,
        example="agent-platform costs value-settings --org <org_id>",
        words=words,
        then="agent-platform costs value --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument(
        "--price",
        action="append",
        metavar="TIER=USD",
        help="monthly price of a tier in USD (at most 6 decimals) or none; tiers: pro, max_5x, max_20x, "
        "team_standard, team_premium, enterprise, openai_plus, openai_pro_100, openai_pro_200, openai_pro_500, "
        "openai_business_standard, openai_business_premium, openai_enterprise, openai_edu; repeatable",
    )
    sub.add_argument(
        "--tier",
        action="append",
        metavar="SUBSCRIPTION=TIER",
        help="the tier of a subscription (its ID), a plan of its provider (offered_tiers of costs value), or none; "
        "repeatable",
    )
