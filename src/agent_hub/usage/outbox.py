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
  items of one session sends the one frame of its final counters.

The handlers of one `usage` item - this one and the extensions of the billing, models and subscriptions areas - read
the session row once (`agent_hub.outbox.base.session_facts`) and the pushing device's row once per push
(`PushContext.device_row`).

Strict `origin_seq` order and the receipts of the outbox make every delta count exactly once (a replay is `replayed`
and runs no handler).

`quota`: the windows of one owner. Only the device that polls the owner's quota now (`agent_hub.usage.polling`; a
central executor once one that takes the measurement is eligible for the owner, ADR-538 step P2) may report them; any
other report - another eligible device, an owner the device may not serve - is `403 forbidden`, which
the outbox acknowledges as `rejected` and audits as `outbox.rejected`. Each window keeps the newest fetch: an older
report than the stored one (a late retry, a report of the previous polling device) leaves the row unchanged. A report
`unavailable: true` (the usage endpoint refused the owner's token) drops the owner's windows fetched at or before it,
so `GET /v1/me/quotas` answers no rows and the web shows "not available" instead of an old snapshot (KOR-05).

With `subscription_id` (KOR-69, ADR-090 section 4) the reading belongs to that further subscription of the owner:
it is kept in `hub.subscription_quota` (`agent_hub.subscriptions.store.store_reading`; the newer fetch wins, a record
that is gone or primary drops it silently) and touches neither the owner's windows nor its limit.

With `family` (the owner's own subscription login of the second agent program, owner decision of 2026-12-14; only
from a runner told `subscriptions.api >= 8`) the reading belongs to that record of the owner: it is kept in
`hub.subscription_quota` with the record (`agent_hub.subscriptions.store.store_family_reading`; the newer fetch wins,
an owner without such a record drops it silently) - windows, or `unreadable` for `unavailable: true` - and touches
neither the first program's windows, its limit nor its samples. It keeps its own sample for the course of "My
subscriptions", under that record (`agent_hub.subscriptions.history.record_family_reading`). The hub decides from it
under the family's own key (`agent_hub.models.outbox.quota_read`, `agent_hub.models.access.program_step`). The reading
belongs to the feature `multi_agent` (condition 3 of the owner decision of 2026-12-14, as the second program's kinds in
`agent_hub.credentials.routes`): while it is off in the hub's bound switches (`agent_hub.usage.binding.family_ignored`,
the one predicate this handler and `quota_read` share) such an item is dropped silently - acknowledged like an item
the hub ignores, from any device, nothing stored, no sample written, no limit ended and no decision left.
While it is on, only a central executor that takes the measurement reads that quota (decision of 2026-12-22, variant B,
ADR-1027; `agent_hub.usage.polling.reads_family`): such an item from any other device is `403 forbidden` like a report
of a device that does not poll the owner (`agent_hub.usage.binding.family_refused`, the one predicate this handler and
`quota_read` share) - nothing stored, no sample written, no limit ended and no decision left.

Either form then keeps the sample of the measured subscription - the further one, or the owner's primary record - for
the course of "net free" (`agent_hub.subscriptions.history.record_reading`, ADR-091 section 3c).

A windows report may carry `account_ref` (HOT-39, ADR-081 section 8): the account behind the measured token, kept for
the further subscription or, without `subscription_id`, for the owner's primary record
(`agent_hub.subscriptions.accounts.measured`; the newer naming wins), so a duplicate own subscription is recognised at
the next measurement.
A measurement of the account an upload named already leaves that naming as it is (`accounts.NAME`).

Either form may carry `need` (2026-12-01, 05-runner.md section 10.6a): what the subscription - the further one, or the
owner's primary record - needs before it can be measured again. It is kept, or a report without it clears it
(`agent_hub.subscriptions.need.store`; a new blocker notifies the owner after the commit).

Without `subscription_id`, either form may carry `limited` (KOR-50, ADR-081 section 6): the latest observed limit of
the owner's subscription, kept in `hub.quota_limit` (a newer observation replaces an older one, never the reverse). A
report without it that was fetched after the stored limit was observed releases it: its `until` becomes the fetch time
unless it lies earlier, and the time of the limit stays visible.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from agent_hub.consumption.totals import usage_totals_of
from agent_hub.costs import record as cost_record
from agent_hub.errors import HubError
from agent_hub.outbox.base import Handler, ItemContext, moment, session_facts
from agent_hub.outbox.bodies import QuotaBody, UsageBody
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.subscriptions import accounts, history, need
from agent_hub.subscriptions.store import store_family_reading, store_reading
from agent_hub.usage import binding
from agent_hub.usage.budget import utc_day
from agent_hub.usage.polling import polls_for, reads_family, subscription_kinds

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
MODEL_COUNTERS = COUNTERS
UPSERT_MODEL_COUNTER = (
    f"INSERT INTO hub.usage_model_counter (session_id, model_id, {', '.join(MODEL_COUNTERS)})"
    f" VALUES (%s, %s, {', '.join(['%s'] * len(MODEL_COUNTERS))}) ON CONFLICT (session_id, model_id) DO UPDATE SET"
    f" {', '.join(f'{name} = hub.usage_model_counter.{name} + EXCLUDED.{name}' for name in MODEL_COUNTERS)}"
)
"""The delta per session and model (ADR-477 section 1): the item's model, else the session's; none without either."""
UPSERT_DAILY = (
    "INSERT INTO hub.usage_daily (org_id, day, device_id, cost_micro_usd) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (org_id, day, device_id) DO UPDATE"
    " SET cost_micro_usd = hub.usage_daily.cost_micro_usd + EXCLUDED.cost_micro_usd"
)
UPSERT_QUOTA = (
    'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
    ' VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (owner_id, "window") DO UPDATE SET'
    " used_percent = EXCLUDED.used_percent, resets_at = EXCLUDED.resets_at, severity = EXCLUDED.severity,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id"
    " WHERE hub.quota_snapshot.fetched_at <= EXCLUDED.fetched_at"
)
DROP_QUOTA = "DELETE FROM hub.quota_snapshot WHERE owner_id = %s AND fetched_at <= %s"
MARK_UNREADABLE = (
    "INSERT INTO hub.quota_unreadable (owner_id, since, device_id) SELECT %s, %s, %s"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.quota_snapshot WHERE owner_id = %s AND fetched_at > %s)"
    " ON CONFLICT (owner_id) DO NOTHING"
)
CLEAR_UNREADABLE = "DELETE FROM hub.quota_unreadable WHERE owner_id = %s AND since <= %s"
UPSERT_LIMIT = (
    "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at) VALUES (%s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (owner_id) DO UPDATE SET at = EXCLUDED.at, until = EXCLUDED.until, readable = EXCLUDED.readable,"
    " device_id = EXCLUDED.device_id, fetched_at = EXCLUDED.fetched_at WHERE hub.quota_limit.at <= EXCLUDED.at"
)
RELEASE_LIMIT = (
    "UPDATE hub.quota_limit SET until = %s WHERE owner_id = %s AND at < %s AND (until IS NULL OR until > %s)"
)
PLATFORM = "platform"
PROVIDER_COST = "provider"


def platform_work(model_access: str | None, cost_basis: str) -> bool:
    """The usage spends platform budget (module docstring)."""
    return model_access == PLATFORM or (model_access is None and cost_basis == PROVIDER_COST)


def handle_usage(item: ItemContext, body: UsageBody) -> None:
    """Add the delta to the session's counters and, for platform access, to the org's day (module docstring)."""
    facts = session_facts(item, body.session_id)
    session = facts.id
    delta = body.delta
    item.connection.execute(
        UPSERT_COUNTER,
        (
            session,
            *(getattr(delta, name) for name in COUNTERS),
            body.cost_basis,
            body.context_used_tokens,
            body.context_window_tokens,
            body.last_provider,
            item.now,
        ),
    )
    model = body.model or facts.model_id
    if model:
        counts = (getattr(delta, name) for name in MODEL_COUNTERS)
        item.connection.execute(UPSERT_MODEL_COUNTER, (session, model, *counts))
    at = cost_record.request_time(item.now, body.at, facts.created_at)
    cost_record.tokens(item.connection, session, at, model, delta)
    if platform_work(facts.model_access, body.cost_basis):
        item.connection.execute(UPSERT_DAILY, (facts.org_id, utc_day(item.now), item.device, delta.cost_micro_usd))
    frame_later(item, facts.org_id, facts.task_id, session)


def frame_later(item: ItemContext, org: UUID, task: UUID, session: UUID) -> None:
    """Leave the `session` frame of the item's session for after the commit (module docstring): the push collects
    its sessions (`PushContext.session_frames`) and the first of its items' calls that runs builds the frames of all
    of them at once (`publish_frames`), so a push of many `usage` items reads them once, outside its transaction and
    its locks (ADR-1191). Every item leaves the call: a refused item's call is dropped with its savepoint, and the call
    of any other item of the push still sends the frames."""
    pending = item.push.session_frames
    pending[session] = (org, task)
    item.later.append(lambda context: publish_frames(context.pool, pending))


def publish_frames(pool: Any, pending: dict[UUID, tuple[UUID, UUID]]) -> None:
    """Build and send the `session` frames of `pending` - row, newest transition, counters and the task totals - in
    one transaction of five statements for any number of sessions and tasks, then forget them; a later call of the
    same push finds nothing left to send."""
    if not pending:
        return
    wanted = dict(pending)
    pending.clear()
    sessions = list(wanted)
    with pool.connection() as connection:
        frames = rows.session_frames(connection, sessions)
        usages = rows.usage_jsons(connection, sessions)
        totals = usage_totals_of(connection, sorted({task for _org, task in wanted.values()}, key=str))
    effects = Effects()
    for session, (org, task) in wanted.items():
        if frames[session]["session"] is None:
            continue  # a session removed since the commit has no frame
        data = {**frames[session], "usage": usages.get(session), "task_usage": totals[task]}
        effects.org_frame(org, "session", data)
    effects.flush()


def handle_quota(item: ItemContext, body: QuotaBody) -> None:
    """Store the windows of the owner when this device polls them (module docstring)."""
    if binding.family_ignored(body.family):
        return  # the second program's reading while `multi_agent` is off: dropped like an ignored item
    central = binding.measuring(item)  # kept on the item context: `quota_read` of the same item reads it no more
    if binding.family_refused(body.family, item.device, central):
        raise HubError("forbidden")  # the second program's quota: a central executor only, nothing read for it
    kinds = subscription_kinds(binding.features())
    elected = polls_for if body.family is None else reads_family
    if not elected(
        item.connection, item.device, body.owner_id, item.now, binding.online_window(), central=central, kinds=kinds
    ):
        raise HubError("forbidden")
    fetched = moment(body.fetched_at)
    if body.family is not None:
        windows = None if body.unavailable else [entry.model_dump() for entry in body.windows]
        store_family_reading(
            item.connection,
            owner=UUID(body.owner_id),
            family=body.family,
            windows=windows,
            fetched_at=fetched,
            device=item.device,
        )
        # its sample for the course of "My subscriptions", under the family's own record (`record_family_reading`)
        history.record_family_reading(item.connection, UUID(body.owner_id), body.family)
        return
    subscription = None if body.subscription_id is None else UUID(body.subscription_id)
    if body.account_ref is not None:
        accounts.measured(item.connection, UUID(body.owner_id), subscription, body.account_ref, fetched)
    wanted = None if body.need is None else (body.need.cause, body.need.blocker)
    item.notices.extend(
        need.store(
            item.connection,
            owner=UUID(body.owner_id),
            subscription=subscription,
            need=wanted,
            fetched_at=fetched,
            device=item.device,
            now=item.now,
        )
    )
    if body.subscription_id is not None:
        windows = None if body.unavailable else [entry.model_dump() for entry in body.windows]
        store_reading(
            item.connection,
            subscription=UUID(body.subscription_id),
            owner=UUID(body.owner_id),
            windows=windows,
            fetched_at=fetched,
            device=item.device,
        )
        history.record_reading(item.connection, UUID(body.owner_id), UUID(body.subscription_id))
        return
    limited = body.limited
    if limited is None:
        item.connection.execute(RELEASE_LIMIT, (fetched, body.owner_id, fetched, fetched))
    else:
        until = None if limited.until is None else moment(limited.until)
        observed = (body.owner_id, moment(limited.at), until, limited.readable, item.device, fetched)
        item.connection.execute(UPSERT_LIMIT, observed)
    if body.unavailable:
        item.connection.execute(DROP_QUOTA, (body.owner_id, fetched))
        # a late report after a newer successful read leaves no marker (review L5)
        item.connection.execute(MARK_UNREADABLE, (body.owner_id, fetched, item.device, body.owner_id, fetched))
        history.record_reading(item.connection, UUID(body.owner_id), None)
        return
    item.connection.execute(CLEAR_UNREADABLE, (body.owner_id, fetched))
    values = [
        (
            body.owner_id,
            entry.window,
            entry.used_percent,
            None if entry.resets_at is None else moment(entry.resets_at),
            entry.severity,
            fetched,
            item.device,
        )
        for entry in body.windows
    ]
    with item.connection.cursor() as cursor:
        cursor.executemany(UPSERT_QUOTA, values)
    history.record_reading(item.connection, UUID(body.owner_id), None)


HANDLERS: Mapping[str, Handler] = {"usage": handle_usage, "quota": handle_quota}
BASE_KINDS = frozenset(HANDLERS)
"""This area's handlers are the base handlers of these kinds (`agent_hub.outbox.chains`, ADR-037)."""
