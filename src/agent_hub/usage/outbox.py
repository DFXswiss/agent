"""Base handlers of the outbox items `usage` and `quota` (03-api.md section 6.1, 02-data-model.md section 2.8; ADR-027
section 4 `<area>/outbox.py:HANDLERS`, claimed as base handlers with `BASE_KINDS`, ADR-037).

`usage` (`device:session`: the session must run on the pushing device, else `404 not_found` / `403 forbidden`):

- the seven counters are added to `usage_counter`; `cost_basis`, the context fill and the provider are the latest
  reported values;
- the same counters are added to `usage_model_counter` of the session and the request's model (the item's `model`,
  else the session's `model_id`; neither: no row), the split per model of a task's consumption (ADR-477);
- the tokens and the `cost_micro_usd` delta are added to `hub.cost_hour` of the session, that model (`''` without
  one) and the UTC hour of the request - the item's `at`, never after the receive time nor before the session's start,
  the time the real token charge is booked at (`agent_hub.billing.outbox.book_tokens`); ADR-1010 section 4,
  `agent_hub.costs.record.tokens`;
- for platform work the `cost_micro_usd` delta is added to `usage_daily` of the session's org and the UTC day of the
  hub's receive time (`agent_hub.usage.budget`). Platform work is a session with `model_access = platform`; a session
  whose access is not reported yet counts when the cost is the provider's (`cost_basis = provider`, which only the
  platform's OpenRouter access reports, ADR-010), so a missing report cannot hide platform spend;
- the `session` frame (row, newest transition, the counters as `usage` and the task's totals of the chat's usage strip
  as `task_usage`, `agent_hub.consumption.totals.usage_totals`) is sent to the org's browsers that may read the
  workgroup, so task readers see the counters and the strip's figures live without a read of their own. It is built
  after the commit of the push, once per session for all its `usage` items, in one transaction of five statements for
  every session of the push (`frame_later`, ADR-1191): its reads never run under the push's locks, and a push of many
  items of one session sends the one frame of its final counters. The notification worker builds it after the answer
  (`agent_hub.usage.frames`, also what a reader sees until then).

The handlers of one `usage` item - this one and the extensions of the billing, models and subscriptions areas - read
the session row once (`agent_hub.outbox.base.session_facts`) and the pushing device's row once per push
(`PushContext.device_row`). The rows of these counters are additive and no handler of a push reads them, so the
items leave them for the end of the push (`ItemContext.together`, `write`), where one pipeline carries them.

`run_usage` (ADR-2970): what a placed test run used through its own grant of the central model relay, taken only from
the executor that issued the grant and booked to the session of the run (`agent_hub.central.runs.facts`): the same
counters, model split, hour and - for the platform's access - org day as a `usage` item, but never the session's
context fill, provider or cost basis, which its own requests alone say.

Strict `origin_seq` order and the receipts of the outbox make every delta count exactly once (a replay is `replayed`
and runs no handler).

`quota`: the reading of one subscription. The record is the one `subscription_id` names, of either agent program and
whichever uses it has; an item that names its owner alone (an older runner) means the record
`agent_hub.subscriptions.ownuse.unnamed` names. Every part of an item is kept with that record and nothing by owner; an
item of an owner without the record is dropped silently. Only the device that polls the owner's quota now
(`agent_hub.usage.polling`; a central executor once one that takes the measurement is eligible for the owner, ADR-538
step P2) may report it; any other report - another eligible device, an owner the device may not serve - is `403
forbidden`, which the outbox acknowledges as `rejected` and audits as `outbox.rejected`.

- **The windows** are kept in `hub.subscription_quota` (`agent_hub.subscriptions.store.store_reading`): the newest fetch
  wins, so an older report than the stored one (a late retry, a report of the previous polling device) leaves the row
  unchanged. A report `unavailable: true` (the usage endpoint refused the token) replaces the windows fetched at or
  before it by the mark unreadable, so the web shows "not available" instead of an old snapshot (KOR-05).
- **`limited`** (KOR-50, ADR-081 section 6): the latest observed limit of the record, kept in `hub.subscription_limit`
  (`store.store_limit`; a newer observation replaces an older one, never the reverse). A report without it that was
  fetched after the stored limit was observed releases it: its `until` becomes the fetch time unless it lies earlier,
  and the time of the limit stays visible.
- **`account_ref`** (HOT-39, ADR-081 section 8), of either program, only with windows: the account behind the measured
  token
  (`agent_hub.subscriptions.accounts.measured`; the newer naming wins), so a duplicate subscription is recognised at the
  next measurement. A measurement of the account an upload named already leaves that naming as it is
  (`accounts.NAME`).
- **`need`** (2026-12-01, 05-runner.md section 10.6a): what the subscription needs before it can be measured again. It
  is kept, or a report without it clears it (`agent_hub.subscriptions.need.store`; a new blocker notifies the owner
  after the commit); a refused reading without one gets the hub's own need `unreadable` (`need.refused`).
- **`failure`** (ADR-1892 section 6d; only from a runner told `subscriptions.outcomes`), of either program: the
  measurement gave no reading. Its cause is kept for the record (`agent_hub.subscriptions.outcomes.fail`) and nothing
  else changes; the next reading, or `unavailable: true`, ends it.
- **The sample** for the course of "net free" (`agent_hub.subscriptions.history.record_reading`, ADR-091 section 3c).

With `family` (a subscription login of the second agent program, owner decision of 2026-12-14; only from a runner told
`subscriptions.api >= 8`) the reading is one of the second program's record: `subscription_id` names it (from a runner
told `subscriptions.api >= 10`), without it the item means the one of the rule (`store.store_family_reading`,
`agent_hub.subscriptions.history.record_program_reading`, `record_family_reading`).
The hub decides from it under the keys of the record (`agent_hub.models.outbox.quota_read`,
`agent_hub.models.access.own_step`). An item with `subscription_id` but without `family` never is a reading of
such a login: the device that renews it reports its need that way, a person's as an organization's
(`agent_runner.quota.program_renewal`). The reading
belongs to the feature `multi_agent` (condition 3 of the owner decision of 2026-12-14, as the second program's kinds in
`agent_hub.credentials.routes`): while it is off in the hub's bound switches (`agent_hub.usage.binding.family_ignored`,
the one predicate this handler and `quota_read` share) such an item is dropped silently - acknowledged like an item
the hub ignores, from any device, nothing stored, no sample written, no limit ended and no decision left.
While it is on, the item is taken from the owner's polling device alone, as every `quota` item
(`agent_hub.usage.polling.polls_for`, one election for both programs); from any other device it is `403 forbidden` -
nothing stored, no sample written, no limit ended and no decision left.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.central import runs
from agent_hub.costs import record as cost_record
from agent_hub.costs.periods import hour_of
from agent_hub.errors import HubError
from agent_hub.outbox.base import Handler, ItemContext, PushContext, moment, session_facts
from agent_hub.outbox.bodies import QuotaBody, RunUsageBody, UsageBody
from agent_hub.subscription_kinds import BY_FAMILY
from agent_hub.subscriptions import accounts, history, need, outcomes, ownuse
from agent_hub.subscriptions.reported import kind_of
from agent_hub.subscriptions.store import Observed, store_family_reading, store_limit, store_reading
from agent_hub.usage import binding
from agent_hub.usage.budget import utc_day
from agent_hub.usage.polling import polls_for, subscription_kinds

COUNTERS = (
    "requests",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "thinking_tokens",
    "cost_micro_usd",
)
_ADD = ", ".join(f"{name} = hub.usage_counter.{name} + EXCLUDED.{name}" for name in COUNTERS)
_LATEST = ", ".join(
    f"{name} = EXCLUDED.{name}"
    for name in ("cost_basis", "context_used_tokens", "context_window_tokens", "last_provider", "updated_at")
)
UPSERT_COUNTER = (
    f"INSERT INTO hub.usage_counter (session_id, {', '.join(COUNTERS)}, cost_basis, context_used_tokens,"
    " context_window_tokens, last_provider, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    f" ON CONFLICT (session_id) DO UPDATE SET {_ADD}, {_LATEST}"
)
UPSERT_RUN_COUNTER = (
    f"INSERT INTO hub.usage_counter (session_id, {', '.join(COUNTERS)}, cost_basis, updated_at)"
    f" VALUES (%s, {', '.join(['%s'] * len(COUNTERS))}, %s, %s)"
    f" ON CONFLICT (session_id) DO UPDATE SET {_ADD}, updated_at = EXCLUDED.updated_at"
)
"""The counters of a session's test runs (`run_usage`): added, never its context fill, provider or cost basis."""
UPSERT_MODEL_COUNTER = (
    f"INSERT INTO hub.usage_model_counter (session_id, model_id, {', '.join(COUNTERS)})"
    f" VALUES (%s, %s, {', '.join(['%s'] * len(COUNTERS))}) ON CONFLICT (session_id, model_id) DO UPDATE SET"
    f" {', '.join(f'{name} = hub.usage_model_counter.{name} + EXCLUDED.{name}' for name in COUNTERS)}"
)
"""The delta per session and model (ADR-477 section 1): the item's model, else the session's; none without either."""
UPSERT_DAILY = (
    "INSERT INTO hub.usage_daily (org_id, day, device_id, cost_micro_usd) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (org_id, day, device_id) DO UPDATE"
    " SET cost_micro_usd = hub.usage_daily.cost_micro_usd + EXCLUDED.cost_micro_usd"
)
PLATFORM = "platform"
PROVIDER_COST = "provider"


def platform_work(model_access: str | None, cost_basis: str) -> bool:
    """The usage spends platform budget (module docstring)."""
    return model_access == PLATFORM or (model_access is None and cost_basis == PROVIDER_COST)


@dataclass(frozen=True)
class Used:
    """What one accepted `usage` or `run_usage` item adds (`write`): the counters of `body` to its session, to
    `model` (None: neither the item nor the session names one), to the `hour` of its request and, when `org` names one
    (platform work), to that org's day."""

    session: UUID
    model: str | None
    hour: datetime
    org: UUID | None
    body: UsageBody | RunUsageBody


def _sum[Key](rows: dict[Key, list[int]], key: Key, counts: Iterable[int]) -> None:
    """Add `counts` to the row of `key`."""
    found = rows.get(key)
    rows[key] = list(counts) if found is None else [old + new for old, new in zip(found, counts, strict=True)]


def handle_usage(item: ItemContext, body: UsageBody) -> None:
    """Leave the delta for the session's counters and, for platform access, for the org's day (module docstring) to
    the end of the push (`write`)."""
    facts = session_facts(item, body.session_id)
    at = cost_record.request_time(item.now, body.at, facts.created_at)
    org = facts.org_id if platform_work(facts.model_access, body.cost_basis) else None
    item.together(write, [Used(facts.id, body.model or facts.model_id or None, hour_of(at), org, body)])
    frame_later(item, facts.org_id, facts.task_id, facts.id)


def handle_run_usage(item: ItemContext, body: RunUsageBody) -> None:
    """Leave what a placed test run used through its own grant to the end of the push, booked to the run's session
    (module docstring); refused for every device but the executor that issued the grant
    (`agent_hub.central.runs.facts`)."""
    facts = runs.facts(item, body.placement_id)
    at = cost_record.request_time(item.now, body.at, facts.created_at)
    org = facts.org_id if body.access_origin == PLATFORM else None
    item.together(write, [Used(facts.id, body.model, hour_of(at), org, body)])
    frame_later(item, facts.org_id, facts.task_id, facts.id)


def write(push: PushContext, rows: list[Used]) -> None:
    """Add what the `usage` and `run_usage` items of the push used to `usage_counter`, `usage_model_counter`,
    `hub.cost_hour` and `usage_daily`, always in this order: the counters of one key summed, its latest
    reported values those of the last item, the rows of a table in the order of their keys (ADR-1191). No statement's
    answer is read, so in the pipeline at the end of a push they cost no wait of their own
    (`agent_hub.outbox.process`)."""
    connection = push.connection
    counters: dict[UUID, list[int]] = {}
    latest: dict[UUID, UsageBody] = {}
    basis: dict[UUID, str] = {}
    models: dict[tuple[UUID, str], list[int]] = {}
    hours: dict[tuple[datetime, UUID, str], list[int]] = {}
    days: dict[UUID, list[int]] = {}
    for row in rows:
        delta = row.body.delta
        counts = [getattr(delta, name) for name in COUNTERS]
        _sum(counters, row.session, counts)
        basis[row.session] = row.body.cost_basis
        if isinstance(row.body, UsageBody):
            latest[row.session] = row.body
        if row.model is not None:
            _sum(models, (row.session, row.model), counts)
        _sum(hours, (row.hour, row.session, row.model or ""), (cost_record.token_count(delta), delta.cost_micro_usd))
        if row.org is not None:
            _sum(days, row.org, (delta.cost_micro_usd,))
    for session, counts in sorted(counters.items()):
        body = latest.get(session)
        if body is None:  # only its test runs used something: the session's own latest values stay
            connection.execute(UPSERT_RUN_COUNTER, (session, *counts, basis[session], push.now))
            continue
        shown = (body.cost_basis, body.context_used_tokens, body.context_window_tokens, body.last_provider)
        connection.execute(UPSERT_COUNTER, (session, *counts, *shown, push.now))
    for (session, model), counts in sorted(models.items()):
        connection.execute(UPSERT_MODEL_COUNTER, (session, model, *counts))
    for (hour, session, model), (tokens, value) in sorted(hours.items()):
        cost_record.add(connection, session, hour, "tokens", tokens, model=model, value=value)
    for org, (cost,) in sorted(days.items()):
        connection.execute(UPSERT_DAILY, (org, utc_day(push.now), push.device, cost))


def frame_later(item: ItemContext, org: UUID, task: UUID, session: UUID) -> None:
    """Leave the `session` frame of the item's session for after the commit (module docstring): the push collects
    its sessions (`PushContext.session_frames`) and the first of its items' calls that runs hands all of them to the
    notification worker at once (`agent_hub.usage.frames.queue`), so a push of many `usage` items reads them once,
    outside its transaction, its locks and its request (ADR-1191). Every item leaves the call: a refused item's call is
    dropped with its savepoint, and the call of any other item of the push still sends the frames."""
    pending = item.push.session_frames
    pending[session] = (org, task)
    item.after.append(lambda: _queue_frames(pending))


def _queue_frames(pending: dict[UUID, tuple[UUID, UUID]]) -> None:
    from agent_hub.usage import frames  # noqa: PLC0415 - it reads sessions, whose model access imports this module

    frames.queue(pending)


def _gave_none(item: ItemContext, body: QuotaBody, subscription: UUID | None, fetched: datetime) -> bool:
    """Keep the cause of a measurement that gave no reading, or end the kept one with this report (module
    docstring); True for a failure, whose item changes nothing else."""
    owner = UUID(body.owner_id)
    kind = kind_of(body.family)
    record = subscription or ownuse.unnamed(item.connection, owner, kind)
    if record is not None and body.failure is not None:
        outcomes.fail(item.connection, record=record, owner=owner, cause=body.failure, at=fetched, device=item.device)
    elif record is not None:
        outcomes.ended(item.connection, record=record, owner=owner, kind=kind, at=fetched)
    return body.failure is not None


def _need(item: ItemContext, body: QuotaBody, subscription: UUID | None, fetched: datetime) -> None:
    """Keep what the report says the subscription needs; a refused reading without a need gets the hub's own."""
    owner = UUID(body.owner_id)
    if body.need is None and body.unavailable:
        # before the reported need is cleared, so that `since` stays; none for a renewal report of the second program
        told = need.refused(
            item.connection,
            owner=owner,
            subscription=subscription,
            fetched_at=fetched,
            device=item.device,
            now=item.now,
        )
        item.notices.extend(told)
    wanted = None if body.need is None else (body.need.cause, body.need.blocker, body.need.version)
    item.notices.extend(
        need.store(
            item.connection,
            owner=owner,
            subscription=subscription,
            need=wanted,
            fetched_at=fetched,
            device=item.device,
            now=item.now,
            readable=not body.unavailable,
        )
    )


def _program_need(item: ItemContext, body: QuotaBody, record: UUID, fetched: datetime) -> None:
    """The hub's own need of a second-program record by its reading; its device reports every other one apart."""
    owner = UUID(body.owner_id)
    if not body.unavailable:
        need.read(item.connection, owner=owner, record=record, fetched_at=fetched)
        return
    item.notices.extend(
        need.refused(
            item.connection,
            owner=owner,
            subscription=record,
            fetched_at=fetched,
            device=item.device,
            now=item.now,
            family=body.family,
        )
    )


def handle_quota(item: ItemContext, body: QuotaBody) -> None:
    """Store the reading of a subscription when this device polls its owner (module docstring)."""
    if binding.family_ignored(body.family):
        return  # the second program's reading while `multi_agent` is off: dropped like an ignored item
    central = binding.measuring(item)
    kinds = subscription_kinds(binding.features())
    if not polls_for(
        item.connection, item.device, body.owner_id, item.now, binding.online_window(), central=central, kinds=kinds
    ):
        raise HubError("forbidden")
    subscription = None if body.subscription_id is None else UUID(body.subscription_id)
    if _gave_none(item, body, subscription, moment(body.fetched_at)):
        return  # the stored reading, limit and need stay as they are
    if body.family is None:
        _store_measured(item, body)
    else:
        _store_family(item, body, body.family)


def _windows(body: QuotaBody) -> list[dict[str, Any]] | None:
    """The windows of an item, None for one whose token the usage endpoint refused."""
    return None if body.unavailable else [entry.model_dump() for entry in body.windows]


def _store_family(item: ItemContext, body: QuotaBody, family: str) -> None:
    """The reading of a login of a further program's `family`, the account behind its token and its sample (module
    docstring)."""
    owner = UUID(body.owner_id)
    record = None if body.subscription_id is None else UUID(body.subscription_id)
    fetched, kind = moment(body.fetched_at), BY_FAMILY[family].kind
    if body.account_ref is not None:
        accounts.measured(item.connection, owner, record, body.account_ref, fetched, kind=kind)
    store_family_reading(
        item.connection,
        owner=owner,
        family=family,
        windows=_windows(body),
        fetched_at=fetched,
        device=item.device,
        record=record,
    )
    # its sample for the course of "My subscriptions", under the record the reading belongs to
    if record is None:
        history.record_family_reading(item.connection, owner, family)
    else:
        _program_need(item, body, record, fetched)
        history.record_program_reading(item.connection, owner, family, record)


def _store_measured(item: ItemContext, body: QuotaBody) -> None:
    """Every part of an item of the first program, and the need of a record of either program, by its record (module
    docstring)."""
    connection, owner, fetched = item.connection, UUID(body.owner_id), moment(body.fetched_at)
    named = body.subscription_id
    record = ownuse.unnamed(connection, owner, kind_of(body.family)) if named is None else UUID(named)
    if record is None:
        return  # the owner holds no such record any more
    if body.account_ref is not None:
        accounts.measured(connection, owner, record, body.account_ref, fetched)
    _need(item, body, None if named is None else record, fetched)  # a need may stand only for a named record
    limited = body.limited
    observed = None
    if limited is not None:
        until = None if limited.until is None else moment(limited.until)
        observed = Observed(moment(limited.at), until, limited.readable)
    store_limit(connection, subscription=record, owner=owner, observed=observed, fetched_at=fetched, device=item.device)
    store_reading(
        connection,
        subscription=record,
        owner=owner,
        windows=_windows(body),
        fetched_at=fetched,
        device=item.device,
    )
    history.record_reading(connection, owner, record)


HANDLERS: Mapping[str, Handler] = {"usage": handle_usage, "run_usage": handle_run_usage, "quota": handle_quota}
BASE_KINDS = frozenset(HANDLERS)
"""This area's handlers are the base handlers of these kinds (`agent_hub.outbox.chains`, ADR-037)."""
