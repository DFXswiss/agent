"""The AI value overview (ADR-1164; 03-api.md section 4.11b): the tokens of an organization valued twice.

`overview(...)` is `GET /v1/orgs/{org}/costs/value`, `put_settings(...)` is `PUT /v1/orgs/{org}/costs/value/settings`.
The caller checked the right and runs the read in one `REPEATABLE READ` transaction, so every statement sees the same
commits; the clients compute nothing (CONTRIBUTING "The frontend shows what the database holds").

- **API value**: the `value_micro_usd` of the organization's `hub.cost_hour` token rows whose hour starts in the span
  (the computed token costs of ADR-1010), without work-VM compute.
- **Subscription value**: the subscription cost of the span spread over its tokens at one price per token.
  The subscriptions an organization counts are the live subscription records of both programs (`PLANS`) that it owns,
  that the one rule of the shared subscriptions releases for it (`agent_hub.subscriptions.shared.released_in`: a
  further record whose use mirror names it while its owner is an active member of it, or that the operator's pool
  reaches it through) or that served one of its sessions in the span (`subscription_usage`), created before the end of
  their active time; a subscription is active from its record's creation (or the span's start) to the span's end (or
  the hub's clock, when the span reaches past it). The rule is applied as it stands at the read, also to a span in the
  past. Its cost is the sum over the prices of its tier in force in its active time of `price x time / 30 days`,
  rounded once per subscription, half-even; the tier is the newest assignment of the organization's admin
  (`hub.subscription_tier_assignment`), the prices are `hub.subscription_tier_price` (a tier's first price also applies
  before it).
- A part (task, person, model, bucket) is valued `tokens(part) x cost / tokens`, rounded half-even per part in whole
  numbers (`Whole.subscription`); an order by it computes the same value in SQL (`_spread`), so it is exact.

Every sum is SQL over the base relations `tok` (the token rows the request reads itself, with their bucket), `tt`, `tb`
and `tm` (the sums per task, bucket and model, from the sums the hub keeps per UTC day, `agent_hub.costs.kept`, and
`tok`, or all from `tok` in one pass, `tg`: `agent_hub.costs.read.grouped`), `whole` (the sum of all) and `tf` (the
tasks with a consumption - tokens or an API value above 0 - with the task's responsible person,
`agent_hub.costs.attribution.responsible`). An answer reads all its token figures in one statement
(`agent_hub.costs.read.gather`), so the token rows are read and summed once (ADR-1191: every request and
statement within its maximum). The counted subscriptions are read once, all of them, and summed per tier here; a page of
them reads no token row.

`limit` shortens the lists of the answer; `page(...)` is one page of one list alone (`agent_hub.costs.pages`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Literal, get_args
from uuid import UUID

from agent_hub.attention.read import readable_workgroups
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.costs import kept, pages
from agent_hub.costs.attribution import responsible
from agent_hub.costs.periods import Span
from agent_hub.costs.read import (
    BASES,
    DIRECTIONS,
    MODELS_MAX,
    PEOPLE_MAX,
    PEOPLE_OVERVIEW,
    TASKS_MAX,
    TASKS_OVERVIEW,
    Connection,
    gather,
    grouped,
    recorded_since,
    share,
    span_params,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.models.names import label_sql
from agent_hub.orgs import rights
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import addresses
from agent_hub.subscriptions.outcomes import COSTED, LISTED
from agent_hub.subscriptions.shared import OWNER_IN_ORG, released_in
from agent_hub.subscriptions.store import IS_SUBSCRIPTION, provider_of

ClaudePlan = Literal["pro", "max_5x", "max_20x", "team_standard", "team_premium", "enterprise"]
OpenaiPlan = Literal[
    "openai_plus",
    "openai_pro_100",
    "openai_pro_200",
    "openai_pro_500",
    "openai_business_standard",
    "openai_business_premium",
    "openai_enterprise",
    "openai_edu",
]
Tier = Literal[ClaudePlan, OpenaiPlan]
TIERS: tuple[str, ...] = get_args(Tier)
"""The subscription tiers in their order (ADR-1164 section 3): the plans of the first provider, then those of the
second one."""
PLANS: Mapping[str, tuple[str, ...]] = {
    "claude_subscription": get_args(ClaudePlan),
    "openai_subscription": get_args(OpenaiPlan),
}
"""**The counted kinds, once**: every kind of a subscription record (`hub.credential.kind`) the overview counts, with
the plans of its provider, the only ones a record of the kind is assigned to. Every kind is counted, priced and
assigned by the same statements and rules; nothing else here names a kind."""
MONTH_US = 30 * 86_400 * 1_000_000
"""The month of a monthly price in microseconds (`month_is_30_days`)."""
DAY_US = 86_400 * 1_000_000
MILLION = 1_000_000
# The caps of the lists are those of the cost monitoring (ADR-1164 section 5, "as ADR-1010"): `TASKS_OVERVIEW` and
# `PEOPLE_OVERVIEW` in the answer, up to `TASKS_MAX` and `PEOPLE_MAX` with `tasks=all` and `people=all`, `MODELS_MAX`.
SUBSCRIPTIONS_MAX = 1000
"""Subscriptions in an admin's answer."""
AUDIT = "org.ai_value_settings"
ALWAYS = (
    "active_until_span_end",
    "all_tokens_denominator",
    "api_value_excludes_compute",
    "month_is_30_days",
    "pool_token_files_not_counted",
    "removed_subscriptions_not_counted",
    "rounding_per_part",
    "shared_subscription_full_cost",
    "subscription_value_spread_by_tokens",
    "tier_assigned_by_admin",
    "view_only_not_counted",
)
"""The assumptions of the method, named in every answer (ADR-1164 section 5)."""

TASK_SORTS = {"api": "tf.api", "subscription": "{sub}", "tokens": "tf.tokens", "number": "tf.number"}
"""The orders of the tasks (`tasks_sort`); `{sub}` is the task's subscription value (`_spread`)."""
PEOPLE_SORTS = {"api": "sum(api)", "subscription": "{sub}", "tokens": "sum(tokens)", "tasks": "count(*)"}
MODEL_SORTS = {"api": "tm.api", "subscription": "{sub}", "tokens": "tm.tokens"}
DEFAULT_SORT = ("api", "desc")
"""The order without a sort parameter (`agent_hub.costs.read.parse_sort` with this default)."""


def _spread(tokens: str) -> str:
    """SQL: the subscription value of `tokens` (an SQL expression), `tokens x cost / total` rounded half-even, 0 without
    tokens in the span (the parameter `cost` and the tokens of the relation `whole`): the sort value of an order by it,
    `Whole.subscription` in SQL."""
    n = f"({tokens})::numeric * %(cost)s::numeric"
    total = "(SELECT tokens FROM whole)"
    q, r = f"div({n}, {total})", f"mod({n}, {total})"
    return (
        f"(CASE WHEN {total} = 0 THEN 0 ELSE {q} + CASE WHEN 2 * {r} > {total}"
        f" OR (2 * {r} = {total} AND mod({q}, 2) = 1) THEN 1 ELSE 0 END END)"
    )


_SETS = {"task": ("task_id",), "bucket": ("b",), "model": ("model_id",), "whole": ("all_rows",)}
"""The keys the token rows are summed by (`agent_hub.costs.read.grouped`)."""
_SUMS = (
    f"{kept.SUM}(quantity) AS tokens, {kept.SUM}(amount) AS api,"
    f" {kept.SUM}(quantity) FILTER (WHERE spread) AS spread_tokens,"
    f" {kept.SUM}(amount) FILTER (WHERE spread) AS spread_api"
)


def _base(source: str, *sets: str) -> str:
    """The base relations of a token statement (module docstring), summed by the named keys of `_SETS`, the tokens
    read from `source` (`kept.source`): of the hour rows in one pass by every key (`tg`), of the kept sums from the
    table kept by each key. The person is looked up once per task, after the sums."""
    if source == kept.HOURS:
        keys = {"task": ("tt", "task_id"), "bucket": ("tb", "b"), "model": ("tm", "model_id")}
        whole = "tg WHERE by = 'whole'"
        sums = f" tg AS ({grouped('tok', _SETS, sets, _SUMS)})," + "".join(
            f" {name} AS (SELECT {column}, tokens, api FROM tg WHERE by = '{key}' AND (tokens > 0 OR api > 0)),"
            for key, (name, column) in keys.items()
            if key in sets
        )
    else:
        whole = "tb"
        sums = f" tb AS ({kept.token_buckets('tok')})," + "".join(
            f" {name} AS (SELECT {column}, tokens, value AS api FROM ({tokens}) s),"
            for key, name, column, tokens in (
                ("task", "tt", "task_id", kept.tokens_per_task("tok")),
                ("model", "tm", "model_id", kept.tokens_per_model("tok")),
            )
            if key in sets
        )
    tasks = ", tf AS " + responsible(
        "tt s JOIN hub.task t ON t.id = s.task_id",
        "s.task_id, t.number, t.wg_id, s.tokens::bigint AS tokens, s.api::bigint AS api",
    )
    return (
        f"WITH tok AS (SELECT r.*, 1 AS all_rows FROM ({kept.TOKEN_ROWS[source]}) r),{sums}"
        " whole AS (SELECT coalesce(sum(tokens), 0) AS tokens, coalesce(sum(spread_tokens), 0) AS spread_tokens,"
        f" coalesce(sum(api), 0) AS api, coalesce(sum(spread_api), 0) AS spread_api FROM {whole})"
        + (tasks if "task" in sets else "")
    )


_TOTALS = (
    " SELECT w.tokens, w.spread_tokens, w.api, w.spread_api, (SELECT count(*) FROM tf),"
    " (SELECT count(DISTINCT user_id) FROM tf) FROM whole w"
)
_SERIES = " SELECT b, tokens, api FROM tb"
_TASKS = (
    " SELECT tf.task_id, tf.number, tf.wg_id, tf.user_id, tf.tokens, tf.api FROM tf"
    " ORDER BY {key} {direction}, tf.tokens DESC, tf.api DESC, tf.task_id LIMIT %(tasks)s"
)
_PEOPLE = (
    " SELECT user_id, count(*), sum(tokens), sum(api) FROM tf GROUP BY user_id"
    " ORDER BY {key} {direction}, sum(tokens) DESC, sum(api) DESC, user_id LIMIT %(people)s"
)
_MODELS = (
    " SELECT nullif(model_id, ''), tm.tokens, tm.api,"
    f" {label_sql('tm.model_id')}, count(*) OVER () FROM tm"
    " ORDER BY model_id = '', {key} {direction}, tm.tokens DESC, tm.api DESC, model_id LIMIT %(models)s"
)

_LISTED = {
    pages.TASKS: (
        "SELECT tf.task_id AS id, false AS ends, {key} AS k, tf.tokens AS a, tf.api AS b, tf.task_id::text AS token,"
        " tf.number, tf.wg_id, tf.user_id, tf.tokens, tf.api FROM tf"
    ),
    pages.PEOPLE: (
        "SELECT user_id AS id, false AS ends, {key} AS k, sum(tokens) AS a, sum(api) AS b, user_id::text AS token,"
        " count(*) AS tasks, sum(tokens) AS tokens, sum(api) AS api FROM tf GROUP BY user_id"
    ),
    pages.MODELS: (
        "SELECT model_id AS id, model_id = '' AS ends, {key} AS k, tm.tokens AS a, tm.api AS b,"
        " md5(model_id) AS token, tm.tokens, tm.api,"
        f" {label_sql('tm.model_id')} AS label FROM tm"
    ),
}
"""The lists of a page (`pages.read`), each in the order of the whole answer (`_TASKS`, `_PEOPLE`, `_MODELS`)."""
_READ = {
    pages.TASKS: ("number", "wg_id", "user_id", "tokens", "api"),
    pages.PEOPLE: ("tasks", "tokens", "api"),
    pages.MODELS: ("tokens", "api", "label"),
}
"""The columns a page reads of each list after its `pages.FIXED` ones, in the order its rows take them."""
_SORTS = {
    pages.TASKS: (TASK_SORTS, _spread("tf.tokens")),
    pages.PEOPLE: (PEOPLE_SORTS, _spread("sum(tokens)")),
    pages.MODELS: (MODEL_SORTS, _spread("tm.tokens")),
}
PARTS = (pages.TASKS, pages.PEOPLE, pages.MODELS, pages.SUBSCRIPTIONS)
"""The lists a page reads (`part`); the subscriptions only for an admin."""
_WHOLE = ("(SELECT tokens FROM whole)", "(SELECT api FROM whole)")
"""The sums beside a page (`pages.read`): what its rows' shares and subscription values are of."""

_SEGMENTS = (
    "seg AS (SELECT p.tier, p.monthly_price_micro_usd AS price, p.valid_from,"
    " CASE WHEN row_number() OVER w = 1 THEN '-infinity'::timestamptz ELSE p.valid_from END AS seg_from,"
    " coalesce(lead(p.valid_from) OVER w, 'infinity'::timestamptz) AS seg_to"
    " FROM hub.subscription_tier_price p WHERE p.org_id = %(org)s"
    " WINDOW w AS (PARTITION BY p.tier ORDER BY p.valid_from))"
)
"""The prices of every tier as segments of time: the first one reaches back without a start, each ends where the next
one starts."""
_OVERLAP = "extract(epoch FROM (least(s.seg_to, x.a_to) - greatest(s.seg_from, x.a_from))) * 1000000"
_SHOWN_OWNER = f"CASE WHEN {OWNER_IN_ORG.format(owner='c.owner_id', org='%(org_text)s')} THEN c.owner_id END"
"""SQL over the record `c`, of either kind: the organization's ID when the organization itself holds the record, its
owner while the owner is an active member of the organization (both the membership condition of the shared list,
`agent_hub.subscriptions.shared.OWNER_IN_ORG`) - the admin reads the member's name in the organization anyway, as the
list of shared subscriptions shows an organization share's owner (ADR-754) -, else null (a record the operator's pool
reaches the organization through while its owner is no member of it, or a record that served its sessions in the span
and whose owner is no active member of it, for example a former member). A record counted because its use mirror names
the organization always shows its owner: the rule counts it only while the owner is an active member."""
_POOL = "c.id = ANY(%(pooled)s::uuid[])"
"""SQL over the record `c`: whether the operator's pool reaches the organization through it under the one rule
(`Release.pooled`, `_released`), as `use.pool` of the shared list says it; a pool flag of a use mirror the rule does not
honour (the owner holds no platform role `operator`, or the platform log grants the organization nothing) is not
shown."""
_KINDS = ", ".join(f"'{kind}'" for kind in PLANS)
_COUNTED_KIND = f"c.kind IN ({_KINDS})"
"""SQL over the record `c`: a subscription of a counted kind (`PLANS`)."""
_OWNED = "c.owner_id = %(org)s AND c.owner_kind = 'org'"
"""SQL over the record `c`: the organization owns it (ADR-1892, ADR-1882), whatever its kind and whether it is its
primary one. The rule of the shared subscriptions names such a record only while its use mirror names the organization;
the overview counts what the organization owns by the ownership itself, for every kind."""
NO_GENERIC_PLAN = False
"""`prepare` of the statements that find the newest row of a tier or a subscription by its primary key: never a
prepared statement, so PostgreSQL plans each execution with the table's current size. A generic plan cached while the
append-only settings tables were nearly empty keeps a sequential scan per probe after a large write has grown them,
until the next `ANALYZE` (ADR-1164, "Consequences": up to 394 ms for 100 assignments)."""
_EVER = (
    "ever(id) AS ((SELECT s.credential_id FROM hub.subscription_usage s WHERE s.org_id = %(org)s"
    " ORDER BY s.credential_id LIMIT 1)"
    " UNION ALL SELECT (SELECT s.credential_id FROM hub.subscription_usage s WHERE s.org_id = %(org)s"
    " AND s.credential_id > ever.id ORDER BY s.credential_id LIMIT 1) FROM ever WHERE ever.id IS NOT NULL)"
)
"""Every subscription that ever served one of the organization's sessions (a null closes the list): found by skipping
from one subscription to the next on the index `subscription_usage_org_credential` (`org_id`, `credential_id`,
`slot`), one probe per subscription, so the time grows with the subscriptions, not with their usage rows. The order
keeps a sequential scan out: it would have to read and sort every row of the organization."""
_FIRST_SLOT = (
    "(SELECT min(s.slot) FROM hub.subscription_usage s WHERE s.org_id = %(org)s AND s.credential_id = {record}{span})"
)
"""SQL: the first slot in which the subscription `record` served one of the organization's sessions (in the span with
`span`), null when it never did - one probe of `subscription_usage_org_credential`. The planner answers `min` of the
index's last column, under equality on the others, by the index's first entry; a sequential scan would have to read
every row. A probe with `LIMIT 1` instead let the planner's estimate (an organization holding most rows, a handful of
subscriptions) choose a sequential scan that stops at the first match: for a subscription without a row that is every
row of the table, per named subscription (23 s for 500 named ones on the volume data set)."""
_SERVED_IN_SPAN = _FIRST_SLOT.format(record="ever.id", span=" AND s.slot >= %(start)s AND s.slot < %(end)s")
_SUBSCRIPTIONS = (
    f"WITH RECURSIVE {_EVER},"
    " found AS MATERIALIZED (SELECT r.id, true AS by_use, false AS served FROM unnest(%(released)s::uuid[]) r(id)"
    f" UNION ALL SELECT c.id, true, false FROM hub.credential c WHERE {_OWNED} AND {_COUNTED_KIND}"
    f" UNION ALL SELECT ever.id, false, true FROM ever WHERE ever.id IS NOT NULL AND {_SERVED_IN_SPAN} IS NOT NULL),"
    " x AS (SELECT c.id, c.kind, c.created_at, bool_or(f.by_use) AS by_use, bool_or(f.served) AS served,"
    " greatest(c.created_at, %(start)s) AS a_from, %(until)s::timestamptz AS a_to,"
    " (SELECT a.tier FROM hub.subscription_tier_assignment a WHERE a.org_id = %(org)s AND a.credential_id = c.id"
    f" ORDER BY a.set_at DESC LIMIT 1) AS tier, {_SHOWN_OWNER} AS owner, {_POOL} AS pool,"
    f" c.owner_id AS holder, {LISTED} AS listed"
    " FROM found f JOIN hub.credential c ON c.id = f.id"
    f" WHERE {_COUNTED_KIND} AND greatest(c.created_at, %(start)s) < %(until)s AND {COSTED}"
    " GROUP BY c.id, c.kind, c.created_at, c.owner_id),"
    f" {_SEGMENTS},"
    " v AS MATERIALIZED (SELECT x.tier, x.a_from,"
    f" coalesce(sum(s.price::numeric * {_OVERLAP}) FILTER (WHERE s.price IS NOT NULL"
    " AND s.seg_to > x.a_from AND s.seg_from < x.a_to), 0) AS numerator,"
    " coalesce(bool_or(s.price IS NOT NULL AND s.seg_to > x.a_from AND s.seg_from < x.a_to), false) AS priced,"
    " coalesce(bool_or(s.seg_from = '-infinity' AND s.price IS NOT NULL AND s.valid_from > x.a_from"
    " AND s.seg_to > x.a_from), false) AS before_first"
    " FROM (SELECT DISTINCT tier, a_from, a_to FROM x WHERE tier IS NOT NULL) x JOIN seg s ON s.tier = x.tier"
    " AND ((s.seg_to > x.a_from AND s.seg_from < x.a_to) OR s.seg_from = '-infinity')"
    " GROUP BY x.tier, x.a_from)"
    " SELECT x.id, x.kind, x.tier, x.created_at, x.by_use, x.served, x.owner, x.pool,"
    " extract(epoch FROM (x.a_to - x.a_from)) * 1000000 AS active_us, coalesce(v.numerator, 0),"
    " coalesce(v.priced, false), coalesce(v.before_first, false), x.holder, x.listed"
    " FROM x LEFT JOIN v ON v.tier = x.tier AND v.a_from = x.a_from"
)
"""Every subscription the organization counts in the span (module docstring; `released` and `pooled`: `_released`)
with its tier, its active time in microseconds, the sum of price x time of the prices in force in it (`numerator`,
micro-USD x microseconds per month), whether a price was in force in it and whether its tier's first price was
applied before it was set. The owned ones (`_OWNED`) are one probe of the index `credential_owner_kinds` per kind.
The served ones are the subscriptions of `_EVER` with a slot in the span (`_SERVED_IN_SPAN`): two probes of an index
per subscription that ever served the organization, whatever the number of its usage rows. The prices are summed once
per tier and start of the active time (`v`; all active times end at `until`), over the segments in force in it and the
tier's first one, not once per subscription: with every subscription joined to every price of its tier, 505
subscriptions and 2 666 price rows took 195 ms. `v` is materialized, so a nested loop over the subscriptions reads its
result instead of summing it again for each."""
_TIER_PRICES = (
    f"WITH {_SEGMENTS}"
    " SELECT tier,"
    " (array_agg(price ORDER BY valid_from DESC) FILTER (WHERE seg_from < %(end)s AND seg_to >= %(end)s))[1],"
    " (array_agg(valid_from ORDER BY valid_from DESC) FILTER (WHERE seg_from < %(end)s AND seg_to >= %(end)s))[1],"
    " count(*) FILTER (WHERE seg_from < %(end)s AND seg_to > %(start)s),"
    " bool_or(price IS NOT NULL AND seg_from < %(end)s AND seg_to > %(start)s)"
    " FROM seg GROUP BY tier"
)
"""Per tier with a price row: the price in force at the end of the span and since when, how many prices were in force
in the span, and whether one of them is a price (not null)."""


def round_even(numerator: int | Decimal, denominator: int) -> int:
    """`numerator / denominator` rounded half-even to an integer (`denominator` above 0)."""
    return int((Decimal(numerator) / Decimal(denominator)).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def per_million(value: int, tokens: int) -> int | None:
    """Micro-USD per million tokens, half-even; None without tokens."""
    return None if tokens == 0 else round_even(value * MILLION, tokens)


@dataclass(frozen=True)
class Subscription:
    """One counted subscription (`_SUBSCRIPTIONS`)."""

    id: UUID
    kind: str
    tier: str | None
    created_at: datetime
    counted_by: str
    owner: UUID | None
    pool: bool
    active_us: Decimal
    cost: int
    priced: bool
    before_first: bool
    holder: UUID
    """The record's owner whoever it is, for its address alone (`_addressed`); the answer names `owner`."""
    listed: bool
    """In the lists of the answer; a record from before without an address counts in the sums alone (`COSTED`)."""

    @property
    def active_days(self) -> float:
        return float(self.active_us / DAY_US)


def _subscriptions(connection: Connection, params: Mapping[str, Any]) -> list[Subscription]:
    found = []
    rows = connection.execute(_SUBSCRIPTIONS, params, prepare=NO_GENERIC_PLAN).fetchall()
    for sub, kind, tier, created, by_use, served, owner, pool, active, numerator, priced, early, holder, listed in rows:
        found.append(
            Subscription(
                id=sub,
                kind=kind,
                tier=tier,
                created_at=created,
                counted_by="both" if by_use and served else ("use" if by_use else "served"),
                owner=owner,
                pool=bool(pool),
                active_us=Decimal(active),
                cost=round_even(numerator, MONTH_US),
                priced=bool(priced) and tier is not None,
                before_first=bool(early),
                holder=holder,
                listed=bool(listed),
            )
        )
    return found


def _tiers(
    connection: Connection, params: Mapping[str, Any], subscriptions: Sequence[Subscription], cost: int
) -> list[dict[str, Any]]:
    prices = {row[0]: row[1:] for row in connection.execute(_TIER_PRICES, params).fetchall()}
    rows = []
    for tier in TIERS:
        mine = [sub for sub in subscriptions if sub.tier == tier]
        price, since, in_force, priced = prices.get(tier, (None, None, 0, False))
        if not mine and not priced:
            continue
        tier_cost = sum(sub.cost for sub in mine)
        rows.append(
            {
                "tier": tier,
                "subscriptions": len(mine),
                "active_days": float(sum((sub.active_us for sub in mine), Decimal(0)) / DAY_US),
                "monthly_price_micro_usd": None if price is None else int(price),
                "price_valid_from": None if price is None else format_time(since),
                "price_changes": max(int(in_force) - 1, 0),
                "cost_micro_usd": tier_cost,
                "share": share(tier_cost, cost),
            }
        )
    return rows


FACTOR_REASONS = ("no_subscriptions", "no_priced_subscription", "subscription_cost_zero", "no_tokens")
"""Why `factor` is null, the first that applies in this order (ADR-1164 section 5)."""


def factor_reason(
    subscriptions: Sequence[Subscription], priced: Sequence[Subscription], cost: int, tokens: int
) -> str | None:
    """Why the answer has no `factor` (`FACTOR_REASONS`), None when it has one (`cost` and `tokens` above 0):
    no counted subscription; none with a tier and a price in force in its active time; their cost is 0 (a price of 0,
    or an active time too short for a micro-USD); or no tokens in the span."""
    if not subscriptions:
        return "no_subscriptions"
    if not priced:
        return "no_priced_subscription"
    if cost == 0:
        return "subscription_cost_zero"
    if tokens == 0:
        return "no_tokens"
    return None


def _released(connection: Connection, org: UUID, root_key: bytes) -> dict[str, list[UUID]]:
    """The records the organization counts by their use mirror (`released`): exactly those the one rule of the shared
    subscriptions releases for it (`agent_hub.subscriptions.shared.released_in` with the verified platform log; ADR-788
    section 1), and of them those the operator's pool reaches it through (`pooled`). A further record whose mirror names
    the organization while its owner is an active member of it, or one the operator's pool reaches it through (the
    owner holds the platform role `operator` and the platform log grants the organization the operator's
    subscriptions). The mirror is written by the owner's client, so an organization its owner does not belong to -
    never did or left - never counts by it. The rule is asked for every counted kind (`PLANS`)."""
    releases = released_in(connection, [str(org)], platform_state(connection, root_key), kinds=tuple(PLANS))
    return {
        "released": [release.id for release in releases],
        "pooled": [release.id for release in releases if release.pooled],
    }


def _params(
    org: UUID, span: Span, now: datetime, released: Mapping[str, list[UUID]], *, buckets: bool = True
) -> dict[str, Any]:
    """The cost monitoring's parameters of the span (`span_params`, for everybody) and what the subscriptions need:
    the organization as text, the records counted by their use mirror and those of the operator's pool (`_released`)
    and the end of their active time."""
    return {
        **span_params(org, span, None, buckets=buckets),
        "org_text": str(org),
        "until": min(span.end, now),
        **released,
    }


def _ordered(part: str, template: str, sort: tuple[str, str]) -> str:
    keys, sub = _SORTS[part]
    return template.format(key=keys[sort[0]].format(sub=sub), direction=DIRECTIONS[sort[1]])


@dataclass(frozen=True)
class Whole:
    """What the figures of a part are of: the cost of the counted subscriptions and the span's tokens and API value."""

    cost: int
    tokens: int
    api: int

    def subscription(self, tokens: int) -> int:
        """The subscription value of a part's `tokens` (module docstring); 0 without tokens in the span."""
        if self.tokens == 0:
            return 0
        value, rest = divmod(tokens * self.cost, self.tokens)
        return value + (2 * rest > self.tokens or (2 * rest == self.tokens and value % 2 == 1))


def _cost(subscriptions: Sequence[Subscription]) -> int:
    return sum(sub.cost for sub in subscriptions if sub.priced)


def _head(org: UUID, span: Span, now: datetime, since: datetime | None) -> dict[str, Any]:
    return {
        "org_id": str(org),
        "currency": "USD",
        "at": format_time(now),
        "period": span.period,
        "from": format_time(span.start),
        "to": format_time(span.end),
        "bucket": span.bucket,
        "time_zone": span.zone_name,
        "recorded_since": None if since is None else format_time(since),
    }


def _task_row(row: Sequence[Any], readable: set[str], whole: Whole) -> dict[str, Any]:
    task, number, wg, user, tokens, api = row
    return {
        "task_id": str(task),
        "number": int(number),
        "wg_id": str(wg),
        "readable": str(wg) in readable,
        "responsible_id": str(user),
        "tokens": int(tokens),
        "api_micro_usd": int(api),
        "subscription_micro_usd": whole.subscription(int(tokens)),
    }


def _part(tokens: int, api: int, whole: Whole) -> dict[str, Any]:
    """The figures of a person or a model."""
    return {
        "tokens": tokens,
        "api_micro_usd": api,
        "subscription_micro_usd": whole.subscription(tokens),
        "api_share": share(api, whole.api),
        "tokens_share": share(tokens, whole.tokens),
    }


def _person_row(row: Sequence[Any], whole: Whole) -> dict[str, Any]:
    user, count, tokens, api = row
    return {"user_id": str(user), "tasks": int(count), **_part(int(tokens), int(api), whole)}


def _model_row(row: Sequence[Any], whole: Whole) -> dict[str, Any]:
    model, tokens, api, label = row[:4]
    return {"model_id": model or None, "model_label": label, **_part(int(tokens), int(api), whole)}


def _readable(connection: Connection, org: UUID, caller: UUID) -> set[str]:
    return {str(wg) for wg in readable_workgroups(connection, org, caller)}


def _by_cost(subscriptions: Sequence[Subscription]) -> list[Subscription]:
    """The counted subscriptions in the order of the answer: most cost first, then by ID."""
    return sorted(subscriptions, key=lambda sub: (-sub.cost, str(sub.id)))


def _subscription_row(sub: Subscription) -> dict[str, Any]:
    """A row of an admin's answer. `offered_tiers` are the plans of the record's provider (`PLANS`), the ones an
    assignment of it takes (`put_settings`), so no client keeps a list of its own of which plan belongs to which
    provider."""
    return {
        "subscription_id": str(sub.id),
        "provider": provider_of(sub.kind),
        "tier": sub.tier,
        "created_at": format_time(sub.created_at),
        "active_days": sub.active_days,
        "cost_micro_usd": sub.cost,
        "counted_by": sub.counted_by,
        "owner_id": None if sub.owner is None else str(sub.owner),
        "pool": sub.pool,
        "offered_tiers": list(PLANS[sub.kind]),
    }


def _addressed(
    connection: Connection, org: UUID, rows: Sequence[dict[str, Any]], holders: Sequence[UUID | None]
) -> list[dict[str, Any]]:
    """The rows with the `address` of each subscription sealed for the organization's members (`addresses.annotate`,
    ADR-1892 section 6e; one statement for every row at once): the admin's own list does not hold every subscription
    that served the organization. A subscription whose address is not stored there is not listed, while its cost stays
    in the sums; a row whose record is gone (`holders` None) has no address."""
    wanted = [addresses.Wanted(row["subscription_id"], (str(org),)) for row in rows]
    found = []
    for row, holder, address in zip(rows, holders, addresses.annotate(connection, wanted), strict=True):
        if holder is None:
            found.append(row)
        elif address is not None:
            found.append({**row, "address": address})
    return found


def _subscription_rows(connection: Connection, org: UUID, found: Sequence[Subscription]) -> list[dict[str, Any]]:
    shown = [sub for sub in found if sub.listed]
    return _addressed(connection, org, [_subscription_row(sub) for sub in shown], [sub.holder for sub in shown])


def overview(
    connection: Connection,
    org: UUID,
    caller: UUID,
    span: Span,
    now: datetime,
    *,
    root_key: bytes,
    all_tasks: bool = False,
    all_people: bool = False,
    tasks_sort: tuple[str, str] = DEFAULT_SORT,
    people_sort: tuple[str, str] = DEFAULT_SORT,
    models_sort: tuple[str, str] = DEFAULT_SORT,
    limit: int | None = None,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/costs/value` (module docstring; `root_key` verifies the platform log of the
    operator's pool, `_released`; `limit` is the most rows of each list, in place of the caps)."""
    params = _params(org, span, now, _released(connection, org, root_key))
    subscriptions = _subscriptions(connection, params)
    priced, cost = [sub for sub in subscriptions if sub.priced], _cost(subscriptions)
    tiers = _tiers(connection, params, subscriptions, cost)
    unassigned = [sub for sub in subscriptions if sub.tier is None]

    limits = {
        "tasks": limit or (TASKS_MAX if all_tasks else TASKS_OVERVIEW),
        "people": limit or (PEOPLE_MAX if all_people else PEOPLE_OVERVIEW),
        "models": limit or MODELS_MAX,
    }
    source = kept.source(connection, org, span)
    found = gather(
        connection,
        _base(source, *_SETS),
        {
            "totals": (_TOTALS, 6),
            "series": (_SERIES, 3),
            "bases": (BASES[source], 1),
            "tasks": (_ordered(pages.TASKS, _TASKS, tasks_sort), 6),
            "people": (_ordered(pages.PEOPLE, _PEOPLE, people_sort), 4),
            "models": (_ordered(pages.MODELS, _MODELS, models_sort), 5),
        },
        {**params, **limits, "cost": cost},
    )
    tokens, spread_tokens, api, spread_api, tasks_count, people_count = (int(value) for value in found["totals"][0])
    whole = Whole(cost, tokens, api)
    bases = [row[0] for row in found["bases"]]
    readable = _readable(connection, org, caller)
    models_count = int(found["models"][0][-1]) if found["models"] else 0

    width = len(span.edges)
    column_tokens, column_api = [0] * width, [0] * width
    for bucket, quantity, value in found["series"]:
        column_tokens[bucket] += int(quantity)
        column_api[bucket] += int(value)

    since = recorded_since(connection)
    # a subscription with a tier but no price of it in force at any time of its active time is left out of the cost; a
    # price cleared inside the span still values the time before it (the tier row shows the price at the span's end)
    tiers_without_price = any(sub.tier is not None and not sub.priced for sub in subscriptions)
    conditions = {
        "no_tokens": tokens == 0,
        "no_subscriptions": not subscriptions,
        "tiers_without_price": tiers_without_price,
        "subscriptions_without_tier": bool(unassigned),
        "price_before_first_set": any(sub.before_first for sub in priced),
        "spread_before_recorded_since": since is None or span.start < since,
        "api_value_provider_cost": "provider" in bases,
    }
    body: dict[str, Any] = {
        **_head(org, span, now, since),
        "totals": {
            "tokens": tokens,
            "spread_tokens": spread_tokens,
            "tasks": tasks_count,
            "people": people_count,
        },
        "api": {
            "value_micro_usd": api,
            "per_million_micro_usd": per_million(api, tokens),
            "spread_micro_usd": spread_api,
            "bases": bases,
        },
        "subscription": {
            "value_micro_usd": cost if tokens else 0,
            "per_million_micro_usd": per_million(cost, tokens),
            "cost_micro_usd": cost,
            "subscriptions": len(subscriptions),
            "priced_subscriptions": len(priced),
        },
        "factor": api / cost if cost and tokens else None,
        "factor_reason": factor_reason(subscriptions, priced, cost, tokens),
        "tiers": tiers,
        "unassigned": {
            "subscriptions": len(unassigned),
            "active_days": float(sum((sub.active_us for sub in unassigned), Decimal(0)) / DAY_US),
        },
        "series": {
            "buckets": [format_time(edge) for edge in span.edges],
            "tokens": column_tokens,
            "api": column_api,
            "subscription": [whole.subscription(value) for value in column_tokens],
        },
        "tasks": [_task_row(row, readable, whole) for row in found["tasks"]],
        "tasks_more": tasks_count - len(found["tasks"]),
        "people": [_person_row(row, whole) for row in found["people"]],
        "people_more": people_count - len(found["people"]),
        "models": [_model_row(row, whole) for row in found["models"]],
        "models_count": models_count,
        "limits": {**limits, "subscriptions": limit or SUBSCRIPTIONS_MAX},
        "assumptions": sorted([*ALWAYS, *(code for code, applies in conditions.items() if applies)]),
    }
    if all_tasks and tasks_count > TASKS_MAX:
        body["tasks_truncated"] = True
    if all_people and people_count > PEOPLE_MAX:
        body["people_truncated"] = True
    if limit is None and models_count > MODELS_MAX:
        body["models_truncated"] = True
    if rights.can(connection, caller, rights.ORG_ADMIN, org_id=org):
        listed = _subscription_rows(connection, org, _by_cost(subscriptions))
        body["subscriptions"] = listed[: limit or SUBSCRIPTIONS_MAX]
        if limit is None and len(listed) > SUBSCRIPTIONS_MAX:
            body["subscriptions_truncated"] = True
    return body


def page(
    connection: Connection,
    org: UUID,
    caller: UUID,
    span: Span,
    now: datetime,
    *,
    root_key: bytes,
    wanted: pages.Wanted,
    sort: tuple[str, str],
) -> dict[str, Any]:
    """One page of one list of the overview (`PARTS`): its rows in the order `sort`, the total and the next cursor
    (`pages.read`); a share stays that of the whole span. The subscriptions, most cost first, are an admin's: another
    member is refused with `403 forbidden`, as by the settings."""
    part = str(wanted.part)
    if part == pages.SUBSCRIPTIONS:
        rights.require(connection, caller, rights.ORG_ADMIN, org_id=org, write=True)
    params = _params(org, span, now, _released(connection, org, root_key), buckets=False)
    subscriptions = _subscriptions(connection, params)
    if part == pages.SUBSCRIPTIONS:
        rows, total, following = _subscriptions_page(connection, org, subscriptions, wanted)
    else:
        cost = _cost(subscriptions)
        statement = _ordered(part, _LISTED[part], sort)
        descending = sort[1] == "desc"
        base = _base(kept.source(connection, org, span), "model" if part == pages.MODELS else "task", "whole")
        found = pages.read(
            connection,
            base,
            statement,
            params | {"cost": cost},
            wanted,
            columns=_READ[part],
            descending=descending,
            whole=_WHOLE,
        )
        total, following, whole = found.total, found.next_before, Whole(cost, *found.whole)
        if part == pages.TASKS:
            readable = _readable(connection, org, caller)
            rows = [_task_row(row, readable, whole) for row in found.rows]
        else:
            rows = [(_person_row if part == pages.PEOPLE else _model_row)(row, whole) for row in found.rows]
    return {
        **_head(org, span, now, recorded_since(connection)),
        "part": part,
        part: rows,
        "next_before": following,
        "total": total,
    }


def _subscriptions_page(
    connection: Connection, org: UUID, subscriptions: Sequence[Subscription], wanted: pages.Wanted
) -> tuple[list[dict[str, Any]], int, str | None]:
    """The rows, the total and the next cursor of a page of the subscriptions: read as a whole, because the cost of
    the span is their sum. The total counts the rows of the list alone."""
    after = None if wanted.after is None else (-wanted.after[0], wanted.after[3])
    whole = _subscription_rows(connection, org, _by_cost(subscriptions))
    left = [row for row in whole if after is None or (-row["cost_micro_usd"], row["subscription_id"]) > after]
    rows, more = paging.cut(left, wanted.limit)
    following = pages.cursor(rows[-1]["cost_micro_usd"], 0, 0, rows[-1]["subscription_id"]) if more else None
    return rows, min(len(whole), pages.TOTAL_MAX + 1), following


# --- the settings ---

_COUNTED_EVER = (
    f"SELECT c.id, c.kind FROM hub.credential c WHERE {_COUNTED_KIND} AND c.id = ANY(%(ids)s)"
    f" AND (c.id = ANY(%(released)s::uuid[]) OR ({_OWNED})"
    f" OR {_FIRST_SLOT.format(record='c.id', span='')} IS NOT NULL)"
)
"""The subscriptions of `ids` the organization counts in some span (ADR-1164 section 4), each with its kind: released
for it now by the one rule (`released`, `_released`), owned by it (`_OWNED`) or having served one of its sessions - one
probe per named subscription that is neither (`_FIRST_SLOT`), whatever the number of its usage rows. A member's own
primary record is never released by the rule and so is counted only by that probe."""
_NEWEST_PRICES = (
    "SELECT t.tier, n.monthly_price_micro_usd, n.valid_from, n.set_by FROM unnest(%(tiers)s::text[]) AS t(tier)"
    " JOIN LATERAL (SELECT p.monthly_price_micro_usd, p.valid_from, p.set_by FROM hub.subscription_tier_price p"
    " WHERE p.org_id = %(org)s AND p.tier = t.tier ORDER BY p.valid_from DESC LIMIT 1) n ON true"
)
"""The newest price row of every tier that has one: one probe of the primary key per tier, whatever the history."""
_NEWEST_ASSIGNMENTS = (
    "WITH RECURSIVE sub(id) AS ("
    "(SELECT a.credential_id FROM hub.subscription_tier_assignment a WHERE a.org_id = %(org)s"
    " ORDER BY a.credential_id LIMIT 1)"
    " UNION ALL SELECT (SELECT a.credential_id FROM hub.subscription_tier_assignment a"
    " WHERE a.org_id = %(org)s AND a.credential_id > sub.id ORDER BY a.credential_id LIMIT 1)"
    " FROM sub WHERE sub.id IS NOT NULL)"
    f" SELECT sub.id, c.kind, n.tier, n.set_at, n.set_by, {_SHOWN_OWNER}, c.owner_id FROM sub"
    " JOIN LATERAL (SELECT a.tier, a.set_at, a.set_by FROM hub.subscription_tier_assignment a"
    " WHERE a.org_id = %(org)s AND a.credential_id = sub.id ORDER BY a.set_at DESC LIMIT 1) n ON true"
    f" LEFT JOIN hub.credential c ON c.id = sub.id AND {IS_SUBSCRIPTION} WHERE sub.id IS NOT NULL ORDER BY sub.id"
)
"""The newest assignment row of every subscription that has one, in the order of the IDs: the subscriptions are
found by skipping from one ID to the next on the primary key and each newest row by one probe of it, so the time
grows with the number of subscriptions, not with the history of their rows."""


def settings(connection: Connection, org: UUID) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The newest price of every tier with one and the newest tier of every subscription with an assignment, each
    subscription with its owner as `subscriptions` of the overview names it (`_SHOWN_OWNER`) and its provider (each
    null also for a record that no longer exists)."""
    prices = connection.execute(_NEWEST_PRICES, {"org": org, "tiers": list(TIERS)}, prepare=NO_GENERIC_PLAN).fetchall()
    assignments = connection.execute(
        _NEWEST_ASSIGNMENTS, {"org": org, "org_text": str(org)}, prepare=NO_GENERIC_PLAN
    ).fetchall()
    return (
        sorted(
            (
                {
                    "tier": tier,
                    "monthly_price_micro_usd": None if price is None else int(price),
                    "valid_from": format_time(valid_from),
                    "set_by": str(user),
                }
                for tier, price, valid_from, user in prices
            ),
            key=lambda row: TIERS.index(row["tier"]),
        ),
        _addressed(
            connection,
            org,
            [
                {
                    "subscription_id": str(sub),
                    "provider": None if kind is None else provider_of(kind),
                    "tier": tier,
                    "set_at": format_time(at),
                    "set_by": str(user),
                    "owner_id": None if owner is None else str(owner),
                }
                for sub, kind, tier, at, user, owner, _holder in assignments
            ],
            [row[6] for row in assignments],
        ),
    )


def stored(connection: Connection, org: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/costs/value/settings`: the settings as they are stored (`settings`)."""
    prices, assignments = settings(connection, org)
    return {"org_id": str(org), "at": format_time(now), "prices": prices, "assignments": assignments}


def _duplicates(values: Sequence[object], pointer: str) -> None:
    seen: set[object] = set()
    for index, value in enumerate(values):
        if value in seen:
            raise HubError("request_invalid", detail={"pointers": [pointer.format(index=index)]})
        seen.add(value)


def check(prices: Sequence[tuple[str, int | None]], assignments: Sequence[tuple[UUID, str | None]]) -> None:
    """The rules a schema cannot state: at least one entry, each tier and each subscription at most once
    (`400 request_invalid` with the pointer of the entry)."""
    if not prices and not assignments:
        raise HubError("request_invalid", detail={"pointers": ["/prices"]})
    _duplicates([tier for tier, _price in prices], "/prices/{index}/tier")
    _duplicates([sub for sub, _tier in assignments], "/assignments/{index}/subscription_id")


_NEXT_TIME = (
    "CASE WHEN n.at IS NULL OR n.at < %(now)s THEN %(now)s::timestamptz ELSE n.at + interval '1 microsecond' END"
)
"""SQL over the newest row `n` of an entry: the hub's clock, or one microsecond past `n.at` when the clock has not
passed it (the key stays unique)."""
_WRITE_PRICES = (
    "INSERT INTO hub.subscription_tier_price (org_id, tier, valid_from, monthly_price_micro_usd, set_by)"
    f" SELECT %(org)s, w.tier, {_NEXT_TIME}, w.price, %(user)s"
    " FROM unnest(%(tiers)s::text[], %(prices)s::bigint[]) AS w(tier, price)"
    " LEFT JOIN LATERAL (SELECT p.monthly_price_micro_usd AS value, p.valid_from AS at"
    " FROM hub.subscription_tier_price p WHERE p.org_id = %(org)s AND p.tier = w.tier"
    " ORDER BY p.valid_from DESC LIMIT 1) n ON true"
    " WHERE n.at IS NULL OR n.value IS DISTINCT FROM w.price"
    " RETURNING tier"
)
"""One row for every named tier whose newest price differs from the one asked for, or that has no price row yet (a
first price of none is a row too), in one statement: the newest row of each tier through the primary key."""
_WRITE_ASSIGNMENTS = (
    "INSERT INTO hub.subscription_tier_assignment (org_id, credential_id, set_at, tier, set_by)"
    f" SELECT %(org)s, w.id, {_NEXT_TIME}, w.tier, %(user)s"
    " FROM unnest(%(ids)s::uuid[], %(tiers)s::text[]) AS w(id, tier)"
    " LEFT JOIN LATERAL (SELECT a.tier AS value, a.set_at AS at"
    " FROM hub.subscription_tier_assignment a WHERE a.org_id = %(org)s AND a.credential_id = w.id"
    " ORDER BY a.set_at DESC LIMIT 1) n ON true"
    " WHERE n.value IS DISTINCT FROM w.tier"
    " RETURNING credential_id"
)
"""One row for every named subscription whose newest tier differs from the one asked for, in one statement: no row and
no tier asked for is no change (the missing row reads as no tier). The newest row of each through the primary key."""


def put_settings(
    connection: Connection,
    org: UUID,
    user: UUID,
    prices: Sequence[tuple[str, int | None]],
    assignments: Sequence[tuple[UUID, str | None]],
    *,
    now: datetime,
    root_key: bytes,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/costs/value/settings` in the caller's transaction, after the caller checked the admin right
    and `check`: refuses a subscription the organization does not count (`_COUNTED_EVER`) and a plan of another provider
    than the subscription's (`PLANS`), adds a row for every entry that changes the newest stored value, audits the write
    when it added one. A fixed number of statements whatever the number of entries (ADR-1191 section 4): one check of
    the subscriptions, one write per table."""
    ids = [sub for sub, _tier in assignments]
    if assignments:
        released = _released(connection, org, root_key)["released"]
        params = {"org": org, "ids": ids, "released": released}
        kinds = dict(connection.execute(_COUNTED_EVER, params, prepare=NO_GENERIC_PLAN).fetchall())
        for index, (sub, tier) in enumerate(assignments):
            if sub not in kinds:
                raise HubError("request_invalid", detail={"pointers": [f"/assignments/{index}/subscription_id"]})
            if tier is not None and tier not in PLANS[kinds[sub]]:
                raise HubError("request_invalid", detail={"pointers": [f"/assignments/{index}/tier"]})
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # the audit lock before the rows
    stamp: dict[str, Any] = {"org": org, "user": user, "now": now}
    changed_tiers: list[str] = []
    if prices:
        tiers = [tier for tier, _price in prices]
        found = connection.execute(
            _WRITE_PRICES,
            stamp | {"tiers": tiers, "prices": [price for _tier, price in prices]},
            prepare=NO_GENERIC_PLAN,
        )
        changed_tiers = [row[0] for row in found.fetchall()]
    written_assignments = 0
    if assignments:
        found = connection.execute(
            _WRITE_ASSIGNMENTS,
            stamp | {"ids": ids, "tiers": [tier for _sub, tier in assignments]},
            prepare=NO_GENERIC_PLAN,
        )
        written_assignments = len(found.fetchall())
    if changed_tiers or written_assignments:
        detail: dict[str, Any] = {"prices": len(changed_tiers), "assignments": written_assignments}
        if changed_tiers:
            detail["tiers"] = ",".join(sorted(changed_tiers, key=TIERS.index))
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action=AUDIT,
                result="ok",
                org_id=org,
                target_kind="org",
                target_id=str(org),
                detail=detail,
            ),
        )
    else:
        unchanged()
    found_prices, found_assignments = settings(connection, org)
    return {
        "org_id": str(org),
        "at": format_time(now),
        "written": {"prices": len(changed_tiers), "assignments": written_assignments},
        "prices": found_prices,
        "assignments": found_assignments,
    }
