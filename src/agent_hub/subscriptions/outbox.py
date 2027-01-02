"""Outbox handler extension of the subscriptions area (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-030; ADR-103
section 1): the tokens of a `usage` item on the subscription that served it.

`usage` (after the usage area's base handler, which already checked that the session runs on the pushing device): an
item with `subscription_id` adds its delta (requests and the four token counts; thinking tokens are part of the output)
to `hub.subscription_usage` under the subscription, the five-minute slot of its request time (`at`, never after the
receive time; the receive time without one), the person and the session. The person is the item's `triggered_by` when
that person wrote a prompt of the session's task (`agent_hub.billing.outbox.attributed`, as for the charges), else
the session's owner. The row is kept only when the record is a subscription that may serve the session: one
of either program the session's owner uses for the own sessions (`shared.OWN_RECORD`), or a record whose use mirror
names the session's organization or the pool (ADR-090 section 3) - or, for a session of an admin's
private organization while the switch
`admin_private_accesses` is on, an organization its owner is an active admin of by the rule alone (`shared.admin_orgs`
with `devices` false, without the device conditions of the placement, ADR-1907 section 5: the row
keeps the record, so its limits and figures count the use as one of that organization's subscription, and the session's
own organization as `org_id`, so that organization's figures and billing stay its own); anything else - a record that
is gone, of another person, or not shared with that organization - is dropped without an error, so a device can
neither refuse nor misplace an item by naming a wrong record. An item without `subscription_id` (an older runner, an
access that is no subscription record) records nothing in `hub.subscription_usage`.

Every item, with or without `subscription_id` and whether its record is kept or not, also adds its delta to the token
use of its session in `hub.token_usage` - the same slot and person, its access kind and model
(`agent_hub.subscriptions.tokens`, ADR-896 section 8) -, from which the token use per hour of a workspace is
read.

`run_usage` (after the usage area's base handler, which checked that the pushing executor issued the run's grant): what
a placed test run used adds to `hub.subscription_usage` by the same rule, under the run's session and for its owner,
because a run belongs to no person's prompt. Without `subscription_id` (an older runner, the platform key) it records
nothing here.

An item with `cache` (contract change CACHE-LIFETIME) also adds the rows of its prompt cache measurement to the stored
sums of its session (`hub.cache_usage_session`) and of its organization per hour and model (`hub.cache_usage_org_hour`),
each per gap, change of the subscription and cache lifetime (`agent_hub.subscriptions.cache`). It is a measurement
beside the counters: the rows above are written the same with it and without it.

The tables only add and no handler of a push reads them: the items leave their rows for the end of the push (`write`,
ADR-1191).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from agent_hub.billing.outbox import attributed, measured
from agent_hub.central import runs
from agent_hub.outbox.base import Handler, ItemContext, PushContext, session_facts
from agent_hub.outbox.bodies import RunUsageBody, UsageBody
from agent_hub.subscriptions import cache, tokens
from agent_hub.subscriptions.shared import OWN_RECORD, SERVING_KIND, admin_orgs

SLOT = timedelta(minutes=5)
COUNTS = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
_ADD = ", ".join(f"{name} = hub.subscription_usage.{name} + EXCLUDED.{name}" for name in COUNTS)
_UPSERT = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot,"
    f" {', '.join(COUNTS)})"
    " SELECT c.id, c.owner_id, COALESCE(%(person)s::uuid, s.owner_id), s.org_id, s.id, %(slot)s,"
    " %(requests)s, %(input_tokens)s, %(output_tokens)s, %(cache_read_tokens)s, %(cache_write_tokens)s"
    " FROM hub.credential c JOIN hub.session s ON s.id = %(session)s"
    f" WHERE c.id = %(subscription)s AND {SERVING_KIND} AND ({OWN_RECORD.format(owner='s.owner_id')}"
    " OR EXISTS (SELECT 1 FROM hub.subscription_use u"
    " WHERE u.credential_id = c.id AND (u.pool OR {named})))"
    f" ON CONFLICT (credential_id, slot, user_id, session_id) DO UPDATE SET {_ADD}"
)
UPSERT = _UPSERT.format(named="u.orgs ? s.org_id::text")
"""The row of every session's use: the record's use names the session's organization."""
UPSERT_SERVED = _UPSERT.format(named="u.orgs ?| %(orgs)s::text[]")
"""The row of the use of a session of an admin's private organization while the switch `admin_private_accesses` is on
(ADR-1907): one of `orgs` is named by its use: the session's organization and the
organizations of the rule alone (`shared.admin_orgs` with `devices` false, ADR-1907 section 5). Every other session, and
every session while the switch is off, keeps `UPSERT`."""


def slot_of(at: datetime) -> datetime:
    """The start of the five-minute slot of `at`."""
    return at - timedelta(minutes=at.minute % 5, seconds=at.second, microseconds=at.microsecond)


@dataclass(frozen=True, order=True)
class Served:
    """The key of a row of `hub.subscription_usage` as an item names it (`_UPSERT`); `person` is empty for the session's
    owner, `orgs` holds the organizations of `UPSERT_SERVED` and is empty for `UPSERT`."""

    subscription: str
    slot: datetime
    person: str
    session: str
    orgs: tuple[str, ...]


@dataclass(frozen=True)
class Use:
    """What one accepted item adds (`write`): its row of `hub.token_usage` (None for a `run_usage` item), when it
    names a record, its row of `hub.subscription_usage`, and the rows of its prompt cache measurement
    (`agent_hub.subscriptions.cache`; none without one)."""

    tokens: tuple[tokens.Key, list[int]] | None
    served: tuple[Served, list[int]] | None
    cache: tuple[cache.Row, ...] = ()


def _sum[Key](rows: dict[Key, list[int]], key: Key, counts: Iterable[int]) -> None:
    """Add `counts` to the row of `key`."""
    found = rows.get(key)
    rows[key] = list(counts) if found is None else [old + new for old, new in zip(found, counts, strict=True)]


def record_usage(item: ItemContext, body: UsageBody) -> None:
    """Leave the item's tokens for its subscription and, whatever served it, for the token use of its session
    (`agent_hub.subscriptions.tokens`, ADR-896 section 8) to the end of the push (`write`; module docstring)."""
    facts = session_facts(item, body.session_id)  # the row the base handler read for this item
    task, org, owner = facts.task_id, facts.org_id, facts.owner_id
    session_access, session_model = facts.model_access, facts.model_id
    person = attributed(item, task, body.triggered_by)
    slot = slot_of(measured(item, body.at))
    session = (UUID(body.session_id), org, owner, session_access, session_model)
    # an admin's private organization is served for the organizations its owner is an active admin of (ADR-1907): the
    # one rule of the placement, asked only while the switch is on and only for an item that names a record
    # the rule alone, not the device conditions of the decision: a use the hub ordered and the runner admitted is kept
    # even when a device or an executor changed since the order
    admin = (
        []
        if body.subscription_id is None
        else admin_orgs(item.connection, org, owner, on=item.push.admin, devices=False)
    )
    orgs = [str(org), *admin] if admin else None
    served = None
    if body.subscription_id is not None:
        key = Served(body.subscription_id, slot, person or "", body.session_id, tuple(orgs or ()))
        served = (key, [getattr(body.delta, name) for name in COUNTS])
    row = tokens.row_of(item.connection, slot=slot, session=session, person=person, body=body, orgs=orgs)
    # the prompt cache measurement of the item's requests, under the model of the row above
    measure = cache.rows_of(at=slot, session=facts.id, org=org, model=row[0][5], measured=body.cache)
    item.together(write, [Use(row, served, measure)])


def record_run_usage(item: ItemContext, body: RunUsageBody) -> None:
    """Leave what a placed test run used for the subscription that served it to the end of the push (`write`; module
    docstring)."""
    if body.subscription_id is None:
        return
    facts = runs.facts(item, body.placement_id)  # the row the base handler read for this item
    org, owner = facts.org_id, facts.owner_id
    admin = admin_orgs(item.connection, org, owner, on=item.push.admin, devices=False)
    orgs = (str(org), *admin) if admin else ()
    key = Served(body.subscription_id, slot_of(measured(item, body.at)), "", str(facts.id), orgs)
    item.together(write, [Use(None, (key, [getattr(body.delta, name) for name in COUNTS]))])


def write(push: PushContext, rows: list[Use]) -> None:
    """Add what the `usage` and `run_usage` items of the push used to `hub.token_usage`, then to
    `hub.subscription_usage`, then their prompt cache measurement to its two tables (`cache.add`, one statement each,
    none without a row): the counts of one key summed, the rows of a table in the order of their keys (ADR-1191).
    Pushes of one organization share the rows of its hour, so these come last: they are held for the shortest time.
    Whether the record may serve the session is judged by the statement itself, as before; no handler of a push changes
    a record or its use. No answer is read, so in the pipeline at the end of a push they cost no wait of their own
    (`agent_hub.outbox.process`)."""
    used: dict[tokens.Key, list[int]] = {}
    served: dict[Served, list[int]] = {}
    for row in rows:
        if row.tokens is not None:
            _sum(used, *row.tokens)
        if row.served is not None:
            _sum(served, *row.served)
    tokens.add(push.connection, used)
    for key, counts in sorted(served.items()):
        values = {
            "person": key.person or None,
            "slot": key.slot,
            "session": key.session,
            "subscription": key.subscription,
            **dict(zip(COUNTS, counts, strict=True)),
        }
        if key.orgs:
            push.connection.execute(UPSERT_SERVED, {**values, "orgs": list(key.orgs)})
        else:
            push.connection.execute(UPSERT, values)
    cache.add(push.connection, [found for row in rows for found in row.cache])


HANDLERS: Mapping[str, Handler] = {"usage": record_usage, "run_usage": record_run_usage}
