"""Outbox handler extension of the subscriptions area (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-030; ADR-103
section 1): the tokens of a `usage` item on the Claude subscription that served it.

`usage` (after the usage area's base handler, which already checked that the session runs on the pushing device): an
item with `subscription_id` adds its delta (requests and the four token counts; thinking tokens are part of the output)
to `hub.subscription_usage` under the subscription, the five-minute slot of its request time (`at`, never after the
receive time; the receive time without one), the person and the session. The person is the item's `triggered_by` when
that person wrote a prompt of the session's task (`agent_hub.billing.outbox.attributed`, as for the charges), else
the session's owner. The row is kept only when the record is a `claude_subscription` that may serve the session: the
primary record of the session's owner (own sessions) or a further record whose use mirror names the session's
organization or the pool (ADR-090 section 3) - or, for a session of an admin's private organization while the switch
`admin_private_accesses` is on, an organization its owner is an active admin of by the rule alone (`shared.admin_orgs`
with `devices` false, without the device conditions of the placement, ADR-1907 section 5: the row
keeps the record, so its limits and figures count the use as one of that organization's subscription, and the session's
own organization as `org_id`, so that organization's figures and billing stay its own); anything else - a record that
is gone, of another person, or not shared with that organization - is dropped without an error, so a device can
neither refuse nor misplace an item by naming a wrong record. An item without `subscription_id` (an older runner, an
access that is no subscription record) records nothing in `hub.subscription_usage`.

Every item, with or without `subscription_id` and whether its record is kept or not, also adds its delta to the token
use of its session in `hub.token_usage` - the same slot and person, its access kind and model
(`agent_hub.subscriptions.tokens.record`, ADR-896 section 8) -, from which the token use per hour of a workspace is
read.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from uuid import UUID

from agent_hub.billing.outbox import attributed, measured
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import UsageBody
from agent_hub.subscriptions import tokens
from agent_hub.subscriptions.shared import admin_orgs

SLOT = timedelta(minutes=5)
SESSION = "SELECT task_id, org_id, owner_id, model_access, model_id FROM hub.session WHERE id = %s"
"""The session of an item: its task (who wrote a prompt of it), organization, owner, access kind and model."""
COUNTS = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
_ADD = ", ".join(f"{name} = hub.subscription_usage.{name} + EXCLUDED.{name}" for name in COUNTS)
_UPSERT = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot,"
    f" {', '.join(COUNTS)})"
    " SELECT c.id, c.owner_id, COALESCE(%(person)s::uuid, s.owner_id), s.org_id, s.id, %(slot)s,"
    " %(requests)s, %(input_tokens)s, %(output_tokens)s, %(cache_read_tokens)s, %(cache_write_tokens)s"
    " FROM hub.credential c JOIN hub.session s ON s.id = %(session)s"
    " WHERE c.id = %(subscription)s AND c.kind = 'claude_subscription'"
    " AND ((c.is_primary AND c.owner_id = s.owner_id) OR EXISTS (SELECT 1 FROM hub.subscription_use u"
    " WHERE u.credential_id = c.id AND (u.pool OR {named})))"
    f" ON CONFLICT (credential_id, slot, user_id, session_id) DO UPDATE SET {_ADD}"
)
UPSERT = _UPSERT.format(named="u.orgs ? s.org_id::text")
"""The row of every session's use: the record's use names the session's organization."""
UPSERT_SERVED = _UPSERT.format(named="u.orgs ?| %(orgs)s::text[]")
"""The row of the use of a session of an admin's private organization while the switch `admin_private_accesses` is on
(ADR-1907): the record's use names one of `orgs`, the session's organization and the organizations of the rule alone
(`shared.admin_orgs` with `devices` false, ADR-1907 section 5). Every other session, and every session while the
switch is off, keeps `UPSERT`."""


def slot_of(at: datetime) -> datetime:
    """The start of the five-minute slot of `at`."""
    return at - timedelta(minutes=at.minute % 5, seconds=at.second, microseconds=at.microsecond)


def record_usage(item: ItemContext, body: UsageBody) -> None:
    """Add the item's tokens to its subscription and, whatever served it, to the token use of its session
    (`agent_hub.subscriptions.tokens`, ADR-896 section 8) (module docstring)."""
    row = item.connection.execute(SESSION, (body.session_id,)).fetchone()
    assert row is not None  # the base handler refused an unknown session
    task, org, owner, session_access, session_model = row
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
    tokens.record(item.connection, slot=slot, session=session, person=person, body=body, orgs=orgs)
    if body.subscription_id is None:
        return
    delta = body.delta
    values = {
        "person": person,
        "slot": slot,
        "session": body.session_id,
        "subscription": body.subscription_id,
        **{name: getattr(delta, name) for name in COUNTS},
    }
    if orgs is None:
        item.connection.execute(UPSERT, values)
    else:
        item.connection.execute(UPSERT_SERVED, {**values, "orgs": orgs})


HANDLERS: Mapping[str, Handler] = {"usage": record_usage}
