"""Outbox items of model access with fallback (ADR-081, KOR-50; ADR-027 section 4 `<area>/outbox.py:HANDLERS`, base
handlers claimed with `BASE_KINDS`, ADR-037).

- `operator_quota` (platform devices only, else `403 forbidden`): accepted and dropped. A runner of an earlier version
  reports with it the token files of its device, which are no subscriptions and no access any more (ADR-538, amended
  2026-12-27): nothing of the item is stored or read, and it is answered as done so that runner's outbox goes on.
- `access_observation` (ADR-818 section 6; `device:session`, else `404 not_found` / `403 forbidden`; `404 not_found`
  also for an order `seq` the hub never made for the session): what the gateway of a session observed of the access
  of that order, a `429` with the provider's `Retry-After` (`retry_after`, FIX-02 amendment 2026-12-11), a `401`,
  `403` or `402` of a further subscription with the record version the gateway was provisioned from
  (`record_version`, the amendment of 2026-12-14 of ADR-818 section 6). The hub
  keeps the observation and the limit it makes (`agent_hub.models.limits.observe`:
  `hub.access_observation`, `hub.access_limit`) and decides again for the sessions on an access that is limited now -
  after a deferral, which holds for new placements only, and after a `429` that made no limit for the refused session
  alone (ADR-818 amendment of 2026-12-31; before, that one waited for the periodic review). A refusal of a session that
  ran on no other access before counts also within the grace after its order (`limits.Observed.before`). Only the
  item's own content refuses it: an error of the hub or its database fails the push.
- `access_refused` (ADR-818 section 5; `device:session` and an unknown `seq` as `access_observation`): the runner's
  own check refused the access order `seq` of a session and provisioned nothing. The hub keeps the refusal with the
  runner's reason (`agent_hub.models.limits.refuse`: the access is none on that device for a time) - except a refusal
  for production logs (`logs_read`, ADR-775 section 3), a fact of the task that keeps no limit: the decision leaves
  every access outside the permitted provider families (DFX access) out for that task by itself - and decides again for
  that session at once ("Deciding again" below). A refusal of the session's model (`model_not_served`) is kept as well,
  but it holds for that session alone (`limits.MODEL_NOT_SERVED`, `limits.refuses`): the device's catalog lacks that
  model, and the credential stays an access for every other session on the device; a
  new order is announced with the hint `reconcile {}`, as for every order the hub changes from an outbox item of this
  area.
- `quota` (an extension after the usage area's handler): a stored reading of a subscription - a further one or the
  owner's own - is a new reading of its access (`_read`). A reading of the owner's own
  subscription that the usage endpoint refused (`unavailable`: a setup token above all) is no reading of it, but the
  windows read before it no longer count, so the sessions that wait on it are decided again. A reading of the second
  program's login
  (`family`) while `multi_agent` is off is ignored, as the usage area's handler drops it
  (`agent_hub.usage.binding.family_ignored`).
  A reading of either program from a device that does not poll the owner never arrives here: the usage area's handler
  refuses the item before (`403 forbidden`).
- `dfx_key_state` (platform devices only): `issuer: true` enters the device in `hub.dfx_issuer`, `false` removes it
  (`agent_hub.models.dfx.issuer` elects among them).
- `dfx_key_issued`, `dfx_key_usage` (platform devices only): `agent_hub.models.dfx.issued` and `usage_booked`.
- `session_wait` (`device:session`: the session must run on the pushing device, else `404 not_found` /
  `403 forbidden`): the model-quota wait of a session in any live state (ADR-081 sections 3 and 4) - `wait_until`
  (null clears the wait) and `dfx_choice`; a report older than the stored change (`session.wait_at`) changes
  nothing. A change derives the task again (its attention record shows `quota_wait` / `quota_choice` while its main
  session waits). With `cause: github_quota` (HOT-52) the item is instead the GitHub quota wait of the session's
  operations: `session.github_wait_until` / `github_wait_at` the same way (the model-quota wait stays as it is); the
  task shows `pending/github_wait` with that time while a live session of it waits. Every report that names a new end
  of that wait is a defect (ADR-1914): the audit row `github.quota_wait` and the counter of the lane `operation`
  (`agent_hub.github_budgets.defects`). With `cause: model_retry` (FIX-02
  amendment 2026-12-11) it is the time the platform continues by itself the turn a model error ended
  (`agent_runner.model.retry`; null: none is due any more, `HANDED`): `session.retry_wait_until` / `retry_wait_at` the
  same way; the task shows `blocked/model_retry` with that time while a live session of it waits. A session that
  ended (`stopped`, `failed`) keeps the continuation the hub had at its end (`LIVE_ONLY`): the runner reports null when
  it drops the continuation of a failed session, and the hub's task state reads the stored time of a failed main session
  (`agent_hub.sessions.recovery.rests`, addendum of 2026-12-14 to ADR-076).
- `audit` (an extension after the outbox area's handler): a stored `session.model_switched` notifies the task's
  owner (`agent_hub.notifications.rules.switch_rule`, published after the commit) - except the cause `renewed`
  (HOT-26: a refused access continued on its renewal; the task's line is enough, nobody needs to act).
- `usage` (an extension after the usage and billing handlers): the provider cost of a request an **org device** made
  on DFX access (`access_origin: platform`) is the weight of its session in the next booking of the device's key
  (`agent_hub.models.dfx.record_cost`; only while the device holds a live key of the session's org). Platform devices
  are charged per request by the billing area instead. An item with output tokens is an answered request: it ends
  the open streak of `429` answers of the access the session runs on (`agent_hub.models.limits.success`), and, when
  it names the time of its request (`at`), the block of the record that served it - its `subscription_id`, else the
  access the session runs on, while the session's order in effect at that time named it - made before that time of
  the record's current version, and the record's probation (`limits.worked`); the hub then decides again as after a
  reading that ended a limit, with the trigger `observation`.
- `relay_key` and `central_channel` (ADR-538 sections 3a and 4b): the boot key a runner reported for a session
  (`relay_key`), and the address of a valid central executor's archive channel (`central_channel`, any other device
  `403 forbidden`, `agent_hub.central.channel`); both appended, never changed (E-66).

**Deciding again** (`access_observation`, `access_refused`, `quota`). The handler keeps the fact and
its limit in the push and finds the sessions concerned (`limits.sessions_on`), but it does not decide in the push: a
decision made again locks the task rows of those sessions, and the push may hold the lock of the audit chain already
- from its events, which are stored first (`agent_hub.outbox.process` rule 2, `agent_hub.events.store`), or from the
decision of an earlier item -, while every other writer of a session takes the task row first
(`agent_hub.sessions.transitions.apply`): the two could wait for each other. The handler keeps one open row of
`hub.access_pending` per session in the push (`agent_hub.models.pending`, as a stored record does), and the
notification worker decides each session right after the answer in a short transaction of its own, which locks the
task row first, sends the hint `reconcile {}` and publishes the notification rows after its own commit. A decision
that fails there is logged and leaves the stored fact. What decides again then:

- after an observation that made a limit, and after a refusal: the periodic job, within its period of 60 s
  (`occasions.review`, `limits.undecided`: every live session whose order names an access with a limit that holds
  and is not older than the order - also a session on an own subscription, an own API key or DFX access, for which
  no other occasion would decide), with the trigger `timer`. A start or resume whose order the runner refused takes
  the next one for longer than that period (`agent_runner.model.ordered.NEXT_S`);
- after a reading, which makes no limit: the periodic job for the sessions on a subscription of the organization
  and for the sessions without an access (it looks at them in every pass) and for every session when its wait ends;
  a session that runs on its owner's own subscription is decided again with the limit its next refused requests
  make. The next reading of the access decides again as well.

**A session without an access** has an order that names none: it is no placement (`access.applies`) and has no access
key, so `limits.sessions_on` never finds it. A reading may end what left it without an access (the block of a record, a
subscription used up without a known release), so every reading - and every success that ended a block - also leaves the
decision for the live sessions without an access that its access may serve (`_serve`, `occasions.unserved`: the owner's
sessions for an own subscription, the sessions of the organizations a further subscription is released for) - only while
such a session exists, and after a look without locks.

**The stored model lists** (KONZEPT E-105, ADR-5092). A reading, a limit an observation made and a block an answered
request ended change what `GET /v1/orgs/{org}/models` shows. The handler names the access key after the commit of the
push (`_listed`, `agent_hub.models.listnames.named`: memory only, no statement), and the job computes the rows that
read that key at once. A report that names a record by its ID (what the record needs) names that ID: the job reads
every key of the record, so the row of its owner, which reads a primary record under the own key, follows as well
(`agent_hub.models.lists.Named`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from functools import partial
from typing import Any, cast
from uuid import UUID

from agent_hub.central import channel, relay
from agent_hub.central import store as central_store
from agent_hub.errors import HubError
from agent_hub.github_budgets import defects
from agent_hub.models import access, dfx, limits, listnames, pending, quotas
from agent_hub.notifications import rules
from agent_hub.outbox.base import Handler, ItemContext, moment, session_facts, session_on_device
from agent_hub.outbox.bodies import (
    AccessObservationBody,
    AccessRefusedBody,
    AuditBody,
    CentralChannelBody,
    DfxKeyStateBody,
    OperatorQuotaBody,
    QuotaBody,
    RelayKeyBody,
    SessionWaitBody,
    UsageBody,
)
from agent_hub.scheduler import settings as scheduler_settings
from agent_hub.sessions.derive import continued_stop_sql
from agent_hub.sessions.taskstate import Actor, TaskRow, lock_task, refresh_task
from agent_hub.stream.publish import hint
from agent_hub.subscriptions import order, store
from agent_hub.usage import binding

RENEWED = "renewed"
GITHUB_QUOTA = "github_quota"
MODEL_RETRY = "model_retry"
KEPT_APART: Mapping[str, tuple[str, str]] = {
    GITHUB_QUOTA: ("github_wait_until", "github_wait_at"),
    MODEL_RETRY: ("retry_wait_until", "retry_wait_at"),
}
"""The causes of `session_wait` kept apart from the model-quota wait: the columns of their time and report time."""
LIVE_ONLY = " AND state NOT IN ('stopped', 'failed')"
"""SQL: the condition under which a `model_retry` report changes the session - only while it has not ended (module
docstring): whether a failed main session owed a continuation is a fact of its failure, which no later report undoes."""
HANDED = (
    "CASE WHEN %(until)s::timestamptz IS NULL AND retry_wait_until IS NOT NULL AND state IN ('idle', 'suspended')"
    f" AND {continued_stop_sql('hub.session.id')}"
    " THEN LEAST(retry_wait_until, %(now)s::timestamptz) ELSE %(until)s::timestamptz END"
)
"""SQL: what a `model_retry` report stores. The null of a refused session that still rests says that its continuation
was handed over now; the turn begins with a later transition, which clears the time. Until then it stands as a time that
just passed (`agent_hub.sessions.derive.RETRY_STARTS_S`), so the task does not show a wait for a person in between."""


Reading = tuple[str, list[dict[str, Any]], datetime]
"""A readable reading of one access: its access key, its windows and the time it was taken."""


def _listed(item: ItemContext, keys: Sequence[str]) -> None:
    """Leave for after the commit of the push that the stored model lists which read the accesses `keys` are computed
    again (module docstring, "The stored model lists"); a refused item's call is dropped with its savepoint."""
    if keys:
        item.after.append(partial(listnames.named, keys=tuple(keys)))


def _again(item: ItemContext, trigger: str, sessions: Sequence[UUID]) -> None:
    """Leave the decision made again for `sessions` for right after the answer of the push (module docstring:
    "Deciding again"), with the time the push was received: one open row per session in the push's transaction
    (`agent_hub.models.pending.sessions`)."""
    pending.sessions(item.connection, item.effects, sessions, trigger, item.now)


def _read(item: ItemContext, readings: list[Reading]) -> None:
    """New readings of some accesses (ADR-818 section 6): each ends the limits a newer fact ends (`limits.read`: the
    block of a record that works again, and a streak mark once the reading shows the whole
    subscription used up; at the reading's time, never later than the hub's), and the hub
    decides again for the sessions on an access a reading shows used up - a window at 100 % or more, also the week of
    one model - or freed of a limit, else only for the sessions that wait on it; and for the live sessions without an
    access that one of the accesses may serve (`_serve`)."""
    changed: list[str] = []
    other: list[str] = []
    for key, windows, fetched in readings:
        full = quotas.subscription_state(windows, fetched) is not None
        taken = min(fetched, item.now)
        ended = limits.read(item.connection, key, taken, full=full, windows=limits.full_until(windows, taken))
        if ended:
            item.push.took_shared_row()
        used = any(window["used_percent"] >= quotas.FULL for window in windows)
        (changed if used or ended else other).append(key)
    found = {
        *limits.sessions_on(item.connection, changed),
        *limits.sessions_on(item.connection, other, waiting=True),
    }
    _again(item, access.READING, sorted(found))
    _serve(item, [*changed, *other])


def _serve(item: ItemContext, keys: Sequence[str], *, trigger: str = access.READING) -> None:
    """Leave for right after the answer of the push the decision for the live sessions without an access that a
    reading of the accesses `keys` - or a success that ended a block of one (`trigger` `observation`) - may serve
    (`occasions.unserved`, one open row per access, `agent_hub.models.pending.accesses`): an order without an access
    names no access key, so `limits.sessions_on` never finds its session. Nothing is left while no live session is
    without an access."""
    if keys and limits.unserved(item.connection):
        pending.accesses(item.connection, item.effects, keys, trigger, item.now)


def operator_quota(item: ItemContext, _body: OperatorQuotaBody) -> None:
    """Accept and drop the snapshot of an earlier runner (module docstring)."""
    dfx.require_platform(item)


def quota_read(item: ItemContext, body: QuotaBody) -> None:
    """After the usage area stored a reading of a subscription (module docstring): the limits and the sessions on
    it - for a reading of a further program's own login (`family`) under that family's own key
    (`limits.own_key(owner, family)`, `own:<family>:<owner>`), never the first program's. While `multi_agent` is off
    such a reading is ignored here as in the usage area's handler (`binding.family_ignored`): it ends no limit and
    leaves no decision. A reading of the owner's own subscription the usage endpoint refused (`unavailable`) ends no
    limit either, but the usage area dropped the windows read before it (`hub.quota_snapshot`) or stored it as the
    family's reading, and released the observed limit (`hub.quota_limit`): those of a former login - a new version is
    polled at once - no longer hold its sessions, so the hub decides again for the sessions that wait on it.

    A reading that names its record beside the family (`subscription_id`) is read under the keys of exactly that record
    (`agent_hub.subscriptions.store.record_keys`); nothing follows when the owner holds no such record.

    A reading of a family without a named record whose owner is an organization holding the family's subscription as its
    primary record (`access.org_record`, ADR-1882 as amended on 2026-12-21) is the reading of that record as well: its
    sessions are ordered under the record's ID (`access._program_reads`), so the reading is applied to the record's
    key too (`limits.read`, `limits.sessions_on`, `_serve`; module docstring of `agent_hub.models.limits`, "A record
    that works again").

    A report the usage area dropped (`ItemContext.dropped`), such as a late one about the login before the stored one,
    ends no limit of the stored one and leaves no decision."""
    if item.dropped or binding.family_ignored(body.family) or body.failure is not None or body.unopened is not None:
        # a failed measurement or a record the device could not open read nothing: no limit ends and no decision follows
        return
    keys: list[str]
    if body.family is not None:
        owner = UUID(str(body.owner_id))
        if body.subscription_id is not None:
            keys = store.record_keys(item.connection, owner, body.family, UUID(body.subscription_id))
        else:
            keys = [limits.own_key(body.owner_id, body.family)]
            held = access.org_record(item.connection, owner, f"{body.family}_subscription")
            keys += [] if held is None else [str(held)]
    else:
        keys = [body.subscription_id or limits.own_key(body.owner_id)]
    _listed(item, keys)  # a stored reading, also one the usage endpoint refused: the windows before it count no more
    if body.unavailable:
        if body.subscription_id is None or body.family is not None:
            _again(item, access.READING, limits.sessions_on(item.connection, keys, waiting=True))
        return
    windows = order.windows_of(entry.model_dump() for entry in body.windows)
    _read(item, [(key, windows, moment(body.fetched_at)) for key in keys])


def _online(item: ItemContext) -> relay.Online:
    """The hub time and online window of the push: an executor serves the relay only while it is online."""
    return relay.Online(item.now, item.push.online_seconds)


def session_of(item: ItemContext, session_id: str) -> tuple[UUID, UUID, UUID, UUID]:
    """`session_on_device`, or a session the pushing central executor serves through the model relay (ADR-538
    section 3a: the relay reports what the provider answered, `agent_hub.central.relay.session_served`)."""
    try:
        return session_on_device(item, session_id)
    except HubError as error:
        settings = scheduler_settings.access()
        if error.code != "forbidden" or settings is None:
            raise
        if not relay.session_served(item.connection, item.device, settings.root_key, session_id, _online(item)):
            raise
    row = item.connection.execute(
        "SELECT org_id, wg_id, task_id, id FROM hub.session WHERE id = %s", (session_id,)
    ).fetchone()
    found = cast(tuple[UUID, UUID, UUID, UUID], row)
    return found[0], found[1], found[2], found[3]


def relay_key(item: ItemContext, body: RelayKeyBody) -> None:
    """Keep the boot key a runner reported for a session on it (ADR-538 section 3a, `agent_hub.central.relay`). A new
    current key tells the online executors that serve the relay to read their list (`reconcile`, after the commit),
    so the start that waits for its grant gets it at once instead of at the executor's next pass."""
    _org, _wg, _task, session = session_on_device(item, body.session_id)
    if not relay.record_key(item.connection, item.device, session, body.boot_key, min(moment(body.at), item.now)):
        return
    told = relay.executors_to_tell(item.connection, item.push.root_key, _online(item))

    def tell() -> None:
        for executor in told:
            hint(executor, "reconcile")

    if told:
        item.after.append(tell)


def central_channel(item: ItemContext, body: CentralChannelBody) -> None:
    """Keep the address of a central executor's archive channel (ADR-538 section 4b point 3,
    `agent_hub.central.channel`): only from a valid central executor (any other device `403 forbidden`), appended as
    routing metadata at the executor's time, never later than the hub's."""
    if not central_store.is_executor(item.connection, item.device, item.push.root_key):
        raise HubError("forbidden")
    channel.record(item.connection, item.device, body.url, min(moment(body.at), item.now))


def relayed_elsewhere(item: ItemContext, session_id: str) -> bool:
    """The session runs through the central model relay and the pushing device is not the executor that serves it
    (ADR-538 section 3a, `agent_hub.central.relay.relayed`): what such a device saw is the relay's answer, also the
    relay's own refusal of an ended grant, never a fact about the owner's access - only the relay reports it."""
    settings = scheduler_settings.access()
    if settings is None:
        return False
    online = _online(item)
    if relay.session_served(item.connection, item.device, settings.root_key, session_id, online):
        return False
    return relay.relayed(item.connection, settings.root_key, session_id, online)


def access_observation(item: ItemContext, body: AccessObservationBody) -> None:
    """Keep what a session's gateway observed and the limit it makes (module docstring); for a session that runs
    through the central model relay only what its executor reports (`relayed_elsewhere`)."""
    org, _wg, _task, session = session_of(item, body.session_id)
    if relayed_elsewhere(item, body.session_id):
        return
    # the device's time, never later than the hub's: a limit never starts or ends by a clock that runs ahead
    try:
        at = min(moment(body.at), item.now)
    except HubError:
        # an order the hub never made is answered first, as before the read took the time: `not_found`. Only whether the
        # order is there is asked, which no time changes: the hub's own ends the read early (`limits._ORDERED`)
        if limits.ordered_before(item.connection, session, body.seq, item.now) is None:
            raise HubError("not_found") from None
        raise
    found = limits.ordered_before(item.connection, session, body.seq, at)
    if found is None:
        raise HubError("not_found")
    key, provisioned, before = found
    seen = limits.Observed(
        session,
        body.seq,
        org,
        item.device,
        key,
        body.status,
        body.model,
        at,
        provisioned,
        body.retry_after,
        body.record_version,
        before,
    )
    made = limits.observe(item.connection, seen, item.now)
    if made:
        item.push.took_shared_row()
        _listed(item, [] if key is None else [key])
    if limits.BLOCKED in made:
        pending.announce(item.effects)  # also when no live session is on the access any more
    if key is None:
        return
    limited = bool(set(made) - {limits.DEFERRED})
    if limited or body.status == limits.RATE_LIMIT:
        # a deferral holds for new placements only, so the other sessions on the access stay; the refused one leaves it
        # (`limits.rate_limited`, `access.RATE_LIMITED`) while it is live and its order still names it
        there = limits.sessions_on(item.connection, [key])
        _again(item, access.OBSERVATION, [one for one in there if limited or one == session])


LOGS_READ = "logs_read"
"""The refusal of an order outside the permitted provider families (DFX access; and, from a runner older than the
amendment of ADR-775 section 3 of 2026-12-23, an own access of the second program's family) for a task that has read
production logs: a fact of the task, not of the access - it keeps no limit, which would bar DFX access for every task on
the device."""


def access_refused(item: ItemContext, body: AccessRefusedBody) -> None:
    """Keep that the runner's own check refused an access order and decide again for the session (module
    docstring). A refusal for production logs (`LOGS_READ`) is only decided again: the decision leaves DFX access out
    for that task by itself (`access.Facts.logs`), and no other task on the device loses it. An older runner may still
    refuse an order of the second program's family for it; the hub decides again and gives the same order, so such a
    session fails at its start as before the amendment (fail closed on the older side) until its runner is updated."""
    org, _wg, _task, session = session_of(item, body.session_id)
    if body.reason == LOGS_READ:
        if limits.ordered(item.connection, session, body.seq, item.now) is None:
            raise HubError("not_found")  # an order the hub never made, as for every reason
    elif not limits.refuse(item.connection, limits.Refused(session, body.seq, org, item.device, body.reason), item.now):
        raise HubError("not_found")
    else:
        item.push.took_shared_row()
    _again(item, access.REFUSAL, [session])


def usage_item(item: ItemContext, body: UsageBody) -> None:
    """The extensions of `usage` of this area (module docstring): the weight of an org device's session on its key,
    the success that ends an open streak of the session's access, and - for an item that names the time of its
    request - the success that ends the block or the probation of a record that works again; the hub then decides
    again for the sessions on that record and for those without an access it may serve, as after a reading that
    ended a limit."""
    key_cost(item, body)
    if body.delta.output_tokens <= 0:
        return
    session = UUID(body.session_id)
    limits.success(item.connection, session, item.now)
    if body.at is None:
        return
    record = None if body.subscription_id is None else str(UUID(body.subscription_id))
    key = limits.worked(item.connection, session, min(moment(body.at), item.now), record, now=item.now)
    if key is not None:
        item.push.took_shared_row()  # the limit of an access, and the pending decisions below
        _listed(item, [key])
        _again(item, access.OBSERVATION, limits.sessions_on(item.connection, [key]))
        _serve(item, [key], trigger=access.OBSERVATION)
        pending.announce(item.effects)  # also when neither left a row: the end of the block is a change by itself


def dfx_key_state(item: ItemContext, body: DfxKeyStateBody) -> None:
    """Enter or remove the device as a possible issuer (module docstring)."""
    dfx.require_platform(item)
    if body.issuer:
        item.connection.execute(
            "INSERT INTO hub.dfx_issuer (device_id, announced_at) VALUES (%s, %s)"
            " ON CONFLICT (device_id) DO UPDATE SET announced_at = EXCLUDED.announced_at",
            (item.device, item.now),
        )
    else:
        item.connection.execute("DELETE FROM hub.dfx_issuer WHERE device_id = %s", (item.device,))


def key_cost(item: ItemContext, body: UsageBody) -> None:
    """The weight of an org device's session on its key (module docstring)."""
    if body.access_origin != dfx.PLATFORM or body.delta.cost_micro_usd == 0:
        return
    if item.push.platform_device():  # the device's row, read once per push
        return
    org = session_facts(item, body.session_id).org_id  # the row the base handler read for this item
    dfx.record_cost(item.connection, org, item.device, UUID(body.session_id), body.delta.cost_micro_usd)


def switch_notice(item: ItemContext, body: AuditBody) -> None:
    """Notify the owner of the task of a model switch (module docstring)."""
    if body.action != "session.model_switched" or body.session_id is None or body.detail.get("cause") == RENEWED:
        return
    row = item.connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (body.session_id,)).fetchone()
    task = cast(tuple[UUID], row)[0]  # the base handler checked that the session runs on this device
    item.notices.extend(rules.switch_rule(item.connection, task, body.detail, item.now))


def session_wait(item: ItemContext, body: SessionWaitBody) -> None:
    """Store the wait of a session (module docstring); a new end of a GitHub quota wait is a defect (ADR-1914,
    `agent_hub.github_budgets.defects.session_wait`)."""
    org, wg, task_id, session = session_on_device(item, body.session_id)
    task = cast(TaskRow, lock_task(item.connection, task_id))
    until = None if body.wait_until is None else moment(body.wait_until)
    if body.cause in KEPT_APART:
        until_column, at_column = KEPT_APART[body.cause]
        live, value = (LIVE_ONLY, HANDED) if body.cause == MODEL_RETRY else ("", "%(until)s::timestamptz")
        changed = item.connection.execute(
            f"UPDATE hub.session SET {until_column} = {value}, {at_column} = %(at)s WHERE id = %(session)s"
            f" AND ({at_column} IS NULL OR {at_column} <= %(at)s)"
            f" AND {until_column} IS DISTINCT FROM {value}{live} RETURNING id",
            {"until": until, "at": moment(body.at), "session": session, "now": item.now},
        ).fetchone()
        if changed is not None:
            if body.cause == GITHUB_QUOTA and until is not None:
                at = min(moment(body.at), item.now)
                found = defects.SessionWait(org, wg, task_id, session, item.device, at, until)
                defects.session_wait(item.connection, found, item.now)
            refresh_task(item.connection, task, item.now, Actor("device", item.device), item.effects)
        return
    choice = body.dfx_choice and until is not None
    changed = item.connection.execute(
        "UPDATE hub.session SET wait_until = %s, dfx_choice = %s, wait_at = %s WHERE id = %s"
        " AND (wait_at IS NULL OR wait_at <= %s) AND (wait_until, dfx_choice) IS DISTINCT FROM (%s::timestamptz, %s)"
        " RETURNING id",
        (until, choice, moment(body.at), session, moment(body.at), until, choice),
    ).fetchone()
    if changed is not None:
        refresh_task(item.connection, task, item.now, Actor("device", item.device), item.effects)


HANDLERS: Mapping[str, Handler] = {
    "operator_quota": operator_quota,
    "dfx_key_state": dfx_key_state,
    "dfx_key_issued": dfx.issued,
    "dfx_key_usage": dfx.usage_booked,
    "usage": usage_item,
    "quota": quota_read,
    "audit": switch_notice,
    "session_wait": session_wait,
    "access_observation": access_observation,
    "access_refused": access_refused,
    "relay_key": relay_key,
    "central_channel": central_channel,
}
BASE_KINDS = frozenset(
    {
        "operator_quota",
        "dfx_key_state",
        "dfx_key_issued",
        "dfx_key_usage",
        "session_wait",
        "access_observation",
        "access_refused",
        "relay_key",
        "central_channel",
    }
)
"""This area's handlers are the base handlers of these kinds (`agent_hub.outbox.chains`, ADR-037)."""
