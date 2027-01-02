"""The model of a task and the list of models one may choose (KONZEPT E-65, ADR-641 sections 1 and 4).

- `set_task_model(connection, user, task_id, model_id, *, now, catalog)`: `PUT /v1/tasks/{task}/model` in
  the caller's transaction - `task:write` (`task_for_write`) and the task's owner only (`403 forbidden` for every other
  writer: the task runs on its owner's accesses, which the list below describes for its caller), a model of the catalog
  (`agent_hub.models.allowed.check`; clearing always passes; a device without the feature `task.model` refuses
  nothing: the task's sessions go only to a device that announced it, `agent_hub.scheduler.load.with_model`),
  for a task pinned to a combination only a model of it (ADR-1027, `agent_hub.agents.pinning.check_model`,
  `409 combination_fixed`), the audit row `task.model {model_id}` (none for an unchanged value), for a chosen model
  every main session placed on a device without `task.model` whose start the hub has not seen begin ended and
  continued by a successor placed for the model, and every such subagent ended without a successor
  (`replace_outdated`),
  the `task` frame and the hint `reconcile {}` to the devices of the task's live sessions (the new model serves the
  task's next session and its subagents that have no binding yet; a bound session keeps its model, ADR-791). The
  pattern of `PUT /v1/tasks/{task}/github-identity` (`agent_hub.github.routes.set_task_identity`).
- `org_models(connection, org, user, *, now, window, platform, catalog)`: `GET /v1/orgs/{org}/models` - the caller's
  default (`user_settings`), every model of the catalog in catalog order with its label, retirement day, limits and list
  prices and, per access, whether it offers the model now and why not:
  * `subscription` (the caller's own marked `claude_subscription` record, not a duplicate of an organization's
    subscription, HOT-39, and every other one the caller uses for the own sessions while a device of the organization
    takes those, `_mine`) and `operator` (the organization's pool as the runner serves it: the further subscriptions the
    one rule of list and placement releases for the organization, ADR-788, `shared_with`; for an admin's private
    organization also those of the organizations its owner is an active admin of, as the decision places its sessions,
    ADR-1907): `not_offered` when the catalog does not allow the model for `subscription`, `no_access` without the
    access, `quota_used_up` with `until` when every subscription of it has used up a window that counts for the model
    (`quotas.subscription_state` with the model's family: the 5 hours, the week and the week of that family; for Fable
    the week of Fable) - the earliest release among them, null when none is known; the own subscription whose current
    version its provider refused or that needs a login is `no_access`, and a further subscription that needs a login
    offers nothing, as the hub's decision excludes them (`access.own_refusal`, `access.NEEDS_LOGIN`), and neither
    does one of the pool the hub's verdict does not verify, of either agent program (`_verified`); a blocked one
    offers nothing, and a `deferred` one counts as used up until its deferral ends - or until the release of a window it
    has used up -: a task on the model waits for that time, as the hub's decision orders it
    (`agent_hub.models.access.pool`, ADR-818 section 3);
  * `api_key` (the caller's own primary `anthropic_api_key` record; never limited): `not_offered` or `no_access`;
  * `platform` (`quotas.platform_available`): `not_offered` or `no_access`.
  The caller's access preference (`user_settings.model_access`, the person's default) decides which accesses a task
  of the caller walks, by the hub's own decision (`agent_hub.models.access.plan`, ADR-818 section 2; `PREFERRED`):
  `auto` all four, `subscription` the own subscription and the organization's pool, `api_key` and `platform` only
  themselves. An access outside the preference that would offer the model now or once its quota is free is
  `not_preferred` instead: the setting bars it, and a task on the model would fail `model_access_unavailable`.
  The crossing rules of that decision (`agent_hub.models.access.barred`, ADR-081 section 1) apply as well (`_crossing`):
  while the caller has an own access the preference walks (the own subscription record that is no duplicate, or the
  own API key), the DFX accesses (`operator`, `platform`) serve only with the setting `fallback_own_to_dfx`; after a
  pool whose quota for the model is used up, `platform` serves only with `fallback_operator_to_platform`. An own
  subscription that is refused or needs a login bars `platform` alone in the same way, one the caller logged out of
  also when it is of the other agent program (`access.logged_out`). Such an access that would offer the
  model is `dfx_setting`. A task's own consent (`task.model_consent`) lifts the first rule for that task; the list of
  the organization cannot see it.
  Per model the hub also names the result for a picker (`_summary`, KONZEPT E-58: the clients compute none of it):
  `state` - `available` when an access offers it now, else `quota_used_up` when an access has used up its quota for
  it, else `dfx_setting` when only a DFX access the caller's fallback settings bar would offer it, else
  `not_preferred` when only an access outside the preference would offer it, else `no_access` when an access
  the catalog allows for it is missing, else `not_offered` -, `until` (for `quota_used_up` the earliest known release
  among those accesses, else null) and `selectable` (`available` or `quota_used_up`: a person may choose the model, a
  used-up one runs once its quota is free again).
  `withheld`: the catalog's models the provider does not offer at all, with their reason. The readings are those of
  "My subscriptions" for the own subscription (its primary reading, the windows that stand with its
  latest limit, `agent_hub.subscriptions.store.reading_of`), of `GET /v1/orgs/{org}/quotas` for the
  DFX access (`agent_hub.models.quotas`) and of `subscription_quota` for the shared subscriptions; nothing here is a
  list of its own.
  While the feature `multi_agent` is on (ADR-1027) every model names its `provider_family` - a catalog model `claude`
  when the catalog allows it for a Claude access, else `openrouter` -, and the models of the relayed families
  follow. A model of the family `openrouter` runs on DFX access only, and a new task that names it is pinned to that
  access (`agent_hub.agents.pinning.of_model`: the choice of the model is the choice of DFX access for that task, as
  naming the combination is), so the caller's preference and the crossing rules do not judge its result for a
  picker: its `state` is `available` and it is `selectable` whenever DFX access is there for the organization, also
  for a caller with an own subscription or API key and without `fallback_own_to_dfx` (`_model`). Its entry `platform`
  still says what the preference and the crossing rules do (`not_preferred`, `dfx_setting`): a task without a pin
  is never pinned later and walks its owner's settings, so the model also names `unpinned`, the result for such a
  task (`state`, `until`, `selectable`, judged with the preference and the crossing rules as before ADR-1027), which
  a client shows for a task without a pinned combination. The models of the relayed families
  (`agent_hub.agents.programs.FAMILY_MODELS`, the one table of them) follow the catalog's. For `openai` the accesses
  `subscription`, `operator` and `api_key` are judged by the rules above, over the family's records (`_family_access`):
  the caller's own records under `CK`, and as the pool the records the organization - and for an admin's private
  organization those it is served for - holds of it and those persons released for them (ADR-1882, `_family_pool`). A
  task is pinned to one access kind, so the caller's
  preference decides nothing here: the crossing rules are those of a task pinned to the subscription, whose own step an
  API key is not (`agent_hub.models.access.plan`). For the relayed `google` only the access `api_key` (the caller's own
  record of the family, sealed to the central executor). No output limit (null), and
  the list prices the catalog names for it (null without: `programs.offered` models stand in the catalog only to value
  their use, and are never listed as a catalog model). While it is off the answer is as before ADR-1027.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning, programs, relay
from agent_hub.audit.recorder import unchanged
from agent_hub.config import RETIRED, ModelCatalog
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.device.features import TASK_MODEL
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.models import access, limits, quotas
from agent_hub.models.allowed import check_task as check
from agent_hub.scheduler import load
from agent_hub.sessions import compaction_kept, failover, rows, transitions
from agent_hub.sessions.derive import FAILED, MODEL_OUTDATED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit, refresh_task
from agent_hub.subscriptions import opening, order
from agent_hub.subscriptions import shared as shared_rule
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import released_in, walk_kinds
from agent_hub.subscriptions.store import family_reading, reading_of
from agent_hub.tasks.service import task_for_write
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.models.choice")
ACCESSES = ("subscription", "operator", "api_key", "platform")
CATALOG_KIND = access.KIND_OF
"""The catalog's access kind of each access of the list (the operator's subscriptions are subscriptions)."""
AVAILABLE = "available"
NOT_OFFERED = "not_offered"
NOT_PREFERRED = "not_preferred"
DFX_SETTING = "dfx_setting"
NO_ACCESS = "no_access"
QUOTA = "quota_used_up"
USABLE = "usable"
EXHAUSTED = "exhausted"
DEFERRED = "deferred"


def set_task_model(
    connection: Connection,
    user: UUID,
    task_id: UUID,
    model_id: str | None,
    *,
    now: datetime,
    catalog: ModelCatalog,
) -> Effects:
    """`PUT /v1/tasks/{task}/model` in the caller's transaction (module docstring); the effects."""
    task = task_for_write(connection, user, task_id)
    if task.owner_id != user:
        raise HubError("forbidden")  # the task runs on its owner's accesses (ADR-641 section 1)
    check(catalog, model_id)  # `agent_hub.models.allowed`
    # a pinned task changes its model only inside its combination (ADR-1027, `409 combination_fixed`)
    pinning.check_model(connection, task.id, catalog, model_id)
    effects = Effects()
    current = cast(
        tuple[Any, ...], connection.execute("SELECT model_id FROM hub.task WHERE id = %s", (task.id,)).fetchone()
    )
    # the person's choice: the model is no longer the role model the hub stored, a preference (ADR-1012 section 4) -
    # also when it names the same model, which from now on is required and filters the placement
    cleared = connection.execute(
        "UPDATE hub.task SET model_by_role = false WHERE id = %s AND model_by_role RETURNING id", (task.id,)
    ).fetchone()
    if current[0] == model_id and cleared is None:
        unchanged()
        return effects
    if current[0] != model_id:
        connection.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", (model_id, task.id))
    # also a role model the person keeps as their own is a change of the task: audited like a new choice
    audit(connection, Actor("user", user), "task.model", task, now, detail={"model_id": model_id})
    if model_id is not None:
        replace_outdated(connection, task, now, effects=effects)
    compaction_kept.keep(connection, [task.id])  # what the task shows for its model (ADR-5798)
    effects.org_frame(task.org_id, "task", cast(dict[str, Any], rows.task_json(connection, task.id)))
    for (device,) in connection.execute(
        "SELECT DISTINCT device_id FROM hub.session WHERE task_id = %s AND device_id IS NOT NULL"
        " AND state NOT IN ('stopped', 'failed') ORDER BY device_id",
        (task.id,),
    ):
        effects.hint(device, "reconcile", {})
    return effects


OUTDATED_STARTS = (
    "SELECT s.id, s.device_id, s.triggered_by FROM hub.session s JOIN hub.device d ON d.id = s.device_id"
    " WHERE s.task_id = %s AND s.depth = 0 AND s.state = 'requested' AND NOT (%s = ANY(d.features))"
    " ORDER BY s.created_at, s.id FOR NO KEY UPDATE OF s"
)
"""The task's main sessions placed on a device that has not announced `task.model` and not reported a start yet, with
the person each was started for (`triggered_by`: its successor acts for that person when it takes no prompt)."""
OUTDATED_CHILDREN = (
    "SELECT s.id, s.device_id FROM hub.session s JOIN hub.device d ON d.id = s.device_id"
    " WHERE s.task_id = %s AND s.depth > 0 AND s.state = 'requested' AND NOT (%s = ANY(d.features))"
    " ORDER BY s.created_at, s.id FOR NO KEY UPDATE OF s"
)
"""The task's subagents the hub accepted before the model was chosen, on a device that has not announced `task.model`,
that have not reported a start yet."""
TAKEN_BACK = MODEL_OUTDATED
"""The end reason of such a session (`contracts/enums/session-failure-reasons.json`), the hub's own: no start failure of
the device (not in `agent_hub.scheduler.health.START_CAUSES`) and no failure the platform answers with an automatic
attempt (not in `agent_hub.sessions.recovery.CAUSES`) - its successor follows here at once."""
WAS = "requested"


def replace_outdated(connection: Connection, task: TaskRow, now: datetime, *, effects: Effects) -> None:
    """The task's model was just chosen (module docstring): a main session placed on a device without `task.model`
    whose start the hub has not seen begin (`requested`) is ended by the hub - `failed` with its own reason
    `TAKEN_BACK` (`model_outdated`), which is no start failure of the device - and its device gets the hint
    `reconcile`, so it no longer finds the session in its desired state. Its successor
    (`agent_hub.sessions.failover.successor`, a new session ID carrying the undelivered prompts - its first transition
    `requested` and audit `session.requested` name `model_outdated`, no device failure, and it acts for the author of
    the first prompt it takes, else for the person the ended start was for; when the ended start itself continued an
    earlier session - the successor of a session lost with its device, or an attempt of such a chain, `failover_of`
    set - it takes over that start's marks and continues the earlier session, so its device hands the interrupted
    instruction over and restores from the checkpoint pinned for it) is placed by the scheduler for the task's
    model (`load.decide` with `model`): on a device that runs it, else it waits `device_outdated`. The session ID
    never goes to a second device. The device may already have begun the start it was sent (`session.start`) before
    the hub sees it leave `requested`: that start may still run there briefly on the access default until the device
    reconciles; its later reports are refused (the session ended). A session that started keeps running on the model
    it is bound to (ADR-791); the model serves the task's next session, which the placement sends to a device that
    runs it. The caller holds the task row (`lock_task`).

    A subagent the hub accepted before the model was chosen and that still waits to start (`requested`) on a device
    without `task.model` is ended the same way (`OUTDATED_CHILDREN`), but nothing continues it: a child is no task of
    its own and has no instruction queue to carry over. What the parent sees depends on where the child was placed:
    on the parent's own device, that device (which answers `get_subagent_result` from its own store) stops the child
    at its next reconcile once the hub no longer lists it - at the earliest `FRESH_S` (60 s) after the child was
    created (`agent_runner.subagents.controller`; a start it already began may run on the access default until
    then) -, so the parent reads it `stopped`; on another device (ADR-631 section 7) the
    parent's device holds only its remote record, which takes this `failed` (`agent_runner.subagents.remote`), so the
    parent's waiting `subagent.request` fails with `upstream_error` and a read answers `failed`. Either way the parent
    may ask again, and its next `subagent.request` follows the rule of the registration (refused while the parent's
    own device does not run the model, `agent_hub.operations.children.child_device`). A child that started keeps
    running on the model it is bound to, like a main session."""
    ended_children = connection.execute(OUTDATED_CHILDREN, (task.id, TASK_MODEL)).fetchall()
    for session_id, device in ended_children:
        row = transitions.SessionRow(session_id, task.id, device, WAS)
        transitions.record(
            connection, task, row, FAILED, TAKEN_BACK, at=now, received_at=now, actor=HUB, effects=effects, derive=False
        )
        effects.hint(device, "reconcile", {})
        LOG.warning("session_taken_back session_id=%s device_id=%s reason=task_model child=yes", session_id, device)
    if ended_children:
        refresh_task(connection, task, now, HUB, effects)
    for session_id, device, triggered_by in connection.execute(OUTDATED_STARTS, (task.id, TASK_MODEL)).fetchall():
        row = transitions.SessionRow(session_id, task.id, device, WAS)
        # the task is derived once, with the successor (as the watchdog does when an attempt follows)
        transitions.record(
            connection, task, row, FAILED, TAKEN_BACK, at=now, received_at=now, actor=HUB, effects=effects, derive=False
        )
        effects.hint(device, "reconcile", {})
        LOG.warning("session_taken_back session_id=%s device_id=%s reason=task_model", session_id, device)
        decision = load.decide(
            connection,
            task.wg_id,
            now,
            binding.online_window(),
            pin=load.task_pin(connection, task.id),
            owner=task.owner_id,
            task=task.id,
            model=True,
        )
        found = failover.successor(
            connection,
            task,
            session_id,
            was=WAS,
            triggered_by=triggered_by,
            decision=decision,
            now=now,
            effects=effects,
            reason=TAKEN_BACK,
            # a start that itself continued a session lost with its device ran no agent: its successor continues
            # that session (`failovers` of its device, `resume_from`, its cut), not the ended start
            carried=failover.marks(connection, session_id),
        )
        if found is None:  # an interrupted start that takes no prompt: nothing follows until the next prompt
            refresh_task(connection, task, now, HUB, effects)


def _entry(kind: str, *, available: bool, reason: str | None = None, until: datetime | None = None) -> dict[str, Any]:
    return {
        "kind": kind,
        "available": available,
        "reason": None if available else reason,
        "until": None if until is None else format_time(until),
    }


def _quota_entry(kind: str, releases: list[datetime | None], usable: bool) -> dict[str, Any]:
    """A subscription access: offered while one of its subscriptions is usable for the model, else used up until the
    earliest known release (`now` stands for an unknown one: no time is named), else no access."""
    if usable:
        return _entry(kind, available=True)
    if not releases:
        return _entry(kind, available=False, reason=NO_ACCESS)
    known = [moment for moment in releases if moment is not None]
    return _entry(kind, available=False, reason=QUOTA, until=min(known) if known else None)


def _release(found: datetime | None, now: datetime) -> datetime | None:
    """A release time as the list names it: None for one that is unknown (`subscription_state` answers `now`)."""
    return None if found is None or found <= now else found


def _own_refused(connection: Connection, user: UUID, now: datetime, program: str | None = None) -> bool:
    """The own subscription's current version is refused by its provider or needs a login (`access.own_refusal`): the
    first program's, or with `program` that of this provider family."""
    key = limits.own_key(user, program)
    kind = access.record_kind("subscription", program)
    held = limits.active(connection, [key], now).get(key, [])
    return access.own_refusal(connection, user, held, kind) is not None


def _own(
    connection: Connection, user: UUID, model: str, now: datetime, held: bool, *, program: str | None = None
) -> dict[str, Any]:
    """The own subscription for `model`: the first program's, or with `program` that of this provider family."""
    # `held` is False as well for a record whose current version its provider refused or that needs a login
    # (`org_models`, `_own_refused`, as a new start sees it: `access.own_step`): it offers nothing
    if not held:
        return _entry("subscription", available=False, reason=NO_ACCESS)
    # the windows "My subscriptions" shows: never one the newest complete reading left out
    reading = (
        reading_of(connection, user, user, primary=True)
        if program is None
        else family_reading(connection, user, program)
    )
    windows = [] if reading is None else reading["windows"]
    family = quotas.model_family(model)
    release = quotas.own_release(connection, user, windows, now, family=family, blocked=False, program=program)
    return _quota_entry("subscription", [] if release is None else [_release(release, now)], release is None)


def _any_own(
    connection: Connection, accesses: Mapping[str, Any], model: str, now: datetime, *, program: str | None = None
) -> dict[str, Any]:
    """The access `subscription` over every record of the caller's own sessions, as the decision takes the best of them
    (`access.best_own`): offered while one is usable for the model, else used up until the earliest known release."""
    marked = _own(connection, accesses["user"], model, now, accesses["marked"], program=program)
    further = _operator(accesses["mine"], model, now, "subscription")
    if marked["available"] or further["reason"] == NO_ACCESS:
        return marked
    if further["available"] or marked["reason"] == NO_ACCESS:
        return further
    known = [parse_time(entry["until"]) for entry in (marked, further) if entry["until"] is not None]
    return _entry("subscription", available=False, reason=QUOTA, until=min(known) if known else None)


def _mine(
    connection: Connection, org: UUID, user: UUID, kind: str, *, platform: PlatformState | None, now: datetime
) -> list[dict[str, Any]]:
    """The records of `kind` the caller uses for the own sessions besides the marked one (`shared.own_used`), as the
    entries of a pool (`_entries`): only those the hub's verdict verifies, and none while no device of `org` runs a
    session on one (`shared.own_startable`, asked only when there is one). One they logged out of offers nothing, like
    the marked one."""
    owners = {release.id: release.owner for release in shared_rule.own_used(connection, [user], (kind,))}
    if not owners or not shared_rule.own_startable(connection, org):
        return []
    ids = _verified(connection, owners, platform, kind)
    return _entries(connection, ids, now, ended=access.without_login(connection, ids))


def _own_accesses(marked: bool, refused: bool, mine: list[dict[str, Any]]) -> dict[str, Any]:
    """The own subscriptions as the crossing rules read them (`_crossing`): an own access while one of them is neither
    blocked nor in need of a login, `refused` while the caller has only such ones."""
    serving = marked or any(entry["state"] != limits.BLOCKED for entry in mine)
    return {"marked": marked, "mine": mine, "subscription": serving, "refused": not serving and (refused or bool(mine))}


def _operator(entries: list[dict[str, Any]], model: str, now: datetime, kind: str = "operator") -> dict[str, Any]:
    if not entries:
        return _entry(kind, available=False, reason=NO_ACCESS)
    family = quotas.model_family(model)
    usable, releases = False, []
    for entry in entries:
        if entry["state"] not in (USABLE, EXHAUSTED, DEFERRED):
            continue  # blocked: offers nothing
        until = None if entry["until"] is None else parse_time(entry["until"])
        limited = entry["state"] == EXHAUSTED
        found = quotas.subscription_state(entry["windows"], now, limited=limited, until=until, family=family)
        if found is None and entry["state"] == DEFERRED:
            # deferred for a moment: no choice for a new session, and a task on the model waits until the deferral
            # ends, as the hub's decision orders it (`access.pool`, `access.deferral`)
            found = access.deferral(entry, now)
        if found is None:
            usable = True
        else:
            releases.append(_release(found, now))
    return _quota_entry(kind, releases, usable)


SHARED_WITH = (
    "SELECT r.id::text, q.windows, q.unreadable FROM unnest(%(ids)s::uuid[]) r(id)"
    " LEFT JOIN hub.subscription_quota q ON q.credential_id = r.id ORDER BY r.id"
)


def shared_with(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    now: datetime,
    admin: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """The further subscriptions the organization's pool serves: those the one rule
    of the list and of the placement releases for the organization (`agent_hub.subscriptions.shared.released_in`,
    ADR-788) - for an admin's private organization also for the organizations `admin` it is served for (ADR-1907,
    `shared.admin_orgs`) -, as pool entries (`_entries`): only those the hub's verdict verifies (`_verified`), and one
    the operator's pool alone releases only while the organization has a platform device (`shared.startable`)."""
    # the read holds the volume bound itself for an admin's private organization (ADR-1907 section 7a)
    private = str(org) if admin else None
    releases = released_in(connection, [str(org), *admin], platform, kinds=walk_kinds(), private=private)
    owners = {release.id: release.owner for release in shared_rule.startable(connection, org, releases)}
    return _entries(connection, _verified(connection, owners, platform, access.record_kind("subscription", None)), now)


def _verified(
    connection: Connection, owners: Mapping[UUID, UUID], platform: PlatformState | None, kind: str
) -> list[UUID]:
    """The records of `owners` (each with its owner), all of `kind`, that verify by the hub's one verdict of a
    subscription record, asked for all of them at once (`agent_hub.subscriptions.verdict.of_records`): the decision
    places no session on another one of either agent program (`access._shared`), so the list offers none."""
    judged = verdict_rule.of_records(connection, owners.items(), platform, kinds=(kind,))
    return [record for record in owners if judged[record] == verdict_rule.VERIFIED]


def _entries(
    connection: Connection,
    ids: Sequence[UUID],
    now: datetime,
    unnamed: Mapping[str, str] | None = None,
    *,
    ended: Collection[str] = (),
) -> list[dict[str, Any]]:
    """The subscriptions `ids` of an organization's pool, of either agent program, as pool entries with their newest
    reading (`subscription_quota`). One without a reading, or whose reading is unreadable, counts as usable: the hub's
    decision keeps it eligible and ranks it after every one with a figure (`agent_hub.models.access`, ADR-818 section
    4). The limit the hub keeps centrally for one (`agent_hub.models.limits.state`, ADR-818 section 6) is its state:
    `blocked`, `exhausted` until its end, or `deferred`. `unnamed`: by record the second key its limits are kept under
    as well (`access._program_reads`). `ended`: those among them that offer nothing because their owner logged out."""
    also = {} if unnamed is None else unnamed
    rows = connection.execute(SHARED_WITH, {"ids": list(ids)}).fetchall()
    active = limits.active(connection, [*(record for record, _windows, _unreadable in rows), *also.values()], now)
    # a record whose current version needs a login offers nothing, as the decision excludes it (`access.TOKEN`)
    stale = access.needing_login(connection, ids) | set(ended)
    found = []
    for record, windows, unreadable in rows:
        limit = limits.state([*active.get(record, []), *active.get(also.get(record, ""), [])])
        state = USABLE if limit is None else limit.kind
        found.append(
            {
                "state": limits.BLOCKED if record in stale else state,
                "windows": [] if unreadable else order.windows_of(windows),
                "until": None if limit is None or limit.until is None else format_time(limit.until),
            }
        )
    return found


PREFERRED = {preference: frozenset(access.plan(preference)) for preference in access.PREFERENCES}
"""The accesses a task walks per access preference (module docstring): the steps of the hub's own decision
(`agent_hub.models.access.plan`, ADR-818 section 2), so the list and the decision have one source."""


def _preferred(entry: dict[str, Any], walked: frozenset[str]) -> dict[str, Any]:
    """An access outside the preference that would offer the model (now or once its quota is free): `not_preferred`."""
    if entry["kind"] in walked or not (entry["available"] or entry["reason"] == QUOTA):
        return entry
    return _entry(entry["kind"], available=False, reason=NOT_PREFERRED)


def _crossing(found: list[dict[str, Any]], walked: frozenset[str], accesses: dict[str, Any]) -> list[dict[str, Any]]:
    """The crossing rules (module docstring), by the implementation of the hub's own decision
    (`agent_hub.models.access.barred`, ADR-818 section 2): a DFX access the fallback settings bar is `dfx_setting`."""
    own = any(kind in walked and accesses[kind] for kind in access.OWN_STEPS)
    pool = next(entry for entry in found if entry["kind"] == "operator")
    pool_used_up = "operator" in walked and pool["reason"] == QUOTA
    settings = access.Settings(accesses["own_to_dfx"], accesses["operator_to_platform"])
    # a refused own subscription bars the paid DFX access as the decision does (`access.walk`, `barred`)
    refused = "subscription" in walked and bool(accesses.get("refused"))
    barred = access.barred(settings, own=own, pool_used_up=pool_used_up, refused=refused)
    return [
        _entry(entry["kind"], available=False, reason=DFX_SETTING)
        if entry["kind"] in barred and (entry["available"] or entry["reason"] == QUOTA)
        else entry
        for entry in found
    ]


PINNED = PREFERRED[combinations.SUBSCRIPTION]
"""The accesses a task pinned to the subscription of its program walks: the own subscription and the pool."""


def _summary(found: list[dict[str, Any]]) -> tuple[str, str | None]:
    """The model's `state` and `until` for a picker (module docstring) from its accesses."""
    if any(entry["available"] for entry in found):
        return AVAILABLE, None
    used = [entry for entry in found if entry["reason"] == QUOTA]
    if used:
        known = [parse_time(entry["until"]) for entry in used if entry["until"] is not None]
        return QUOTA, format_time(min(known)) if known else None
    for reason in (DFX_SETTING, NOT_PREFERRED, NO_ACCESS):
        if any(entry["reason"] == reason for entry in found):
            return reason, None
    return NOT_OFFERED, None


def _catalog_family(catalog: ModelCatalog, model: str) -> str:
    """The provider family of a catalog model (ADR-1027): `claude` when the catalog allows it for a Claude access
    (`subscription`, `api_key`), else `openrouter` (DFX access only)."""
    claude = any(model in catalog.allowed.get(kind, ()) for kind in (combinations.SUBSCRIPTION, combinations.API_KEY))
    return combinations.CLAUDE if claude else combinations.OPENROUTER


def _family_model(
    connection: Connection,
    family: str,
    item: programs.FamilyModel,
    *,
    accesses: dict[str, Any],
    crossing: dict[str, bool],
    catalog: ModelCatalog,
    now: datetime,
) -> dict[str, Any]:
    """A model of a further program's family (`programs.FAMILY_MODELS`, ADR-1027) in the form of a catalog model, its
    accesses `_family_access` judged as those of a catalog model (`_own`, `_operator`, `_crossing` with the fallback
    settings `crossing`, `_summary`); an access the family does not have, or whose provider does not run the model
    (`programs.FamilyModel.kinds`, as a catalog model outside the kind's `allowed` list), is `not_offered`, the
    label, the day the provider retires it, the output limit and the list prices are the catalog's as for a catalog
    model, for one it does not name the model ID and null."""
    named = catalog.models().get(item.model_id, {})
    found: list[dict[str, Any]] = []
    for kind in ACCESSES:
        if kind not in accesses or not item.runs(CATALOG_KIND[kind]):
            found.append(_entry(kind, available=False, reason=NOT_OFFERED))
        elif kind == "subscription":
            found.append(_any_own(connection, accesses, item.model_id, now, program=family))
        elif kind == "operator":
            found.append(_operator(accesses[kind], item.model_id, now))
        else:
            found.append(_entry(kind, available=accesses[kind], reason=NO_ACCESS))
    found = _crossing(found, PINNED, {"subscription": False, **accesses, **crossing})
    state, until = _summary(found)
    return {
        "provider_family": family,
        "model_id": item.model_id,
        "label": named.get("label", item.model_id),
        "retires": named.get("retires"),
        "context_window": item.context_window,
        "max_output": named.get("max_output"),
        "price_per_mtok": dict(named["price_per_mtok"]) if "price_per_mtok" in named else None,
        "available": state == AVAILABLE,
        "state": state,
        "until": until,
        "selectable": state in (AVAILABLE, QUOTA),
        "access": found,
    }


def _family_access(
    connection: Connection,
    user: UUID,
    family: str,
    root_key: bytes,
    org: UUID,
    *,
    admin: Sequence[str],
    platform: PlatformState | None,
    now: datetime,
) -> dict[str, Any]:
    """The accesses of a further program's family, in the form of the catalog models' (`org_models`): for a family that
    is not relayed (`openai`) the caller's own records of both kinds under `CK` (`access.has_record`; a refused own
    subscription is no own access, `_own_refused`, nor is a duplicate of an organization's that every device of `org`
    which opens it opens as well, `opening.yields_in`) and as the pool the organization's records (`_family_pool`).
    For the relayed family (`google`) only the API key record sealed to a central executor
    (`agent_hub.agents.relay.has_record`)."""
    rows = {row.kind: row for row in combinations.ALLOWED if row.family == family}
    api_key = rows[combinations.API_KEY]
    if api_key.relayed:
        return {combinations.API_KEY: relay.has_record(connection, user, api_key, root_key)}
    kind = access.record_kind("subscription", family)
    held = access.has_record(connection, user, kind)
    held = (
        held and not opening.yields_in(connection, user, family, org, lambda: platform, private=bool(admin)).everywhere
    )
    refused = held and _own_refused(connection, user, now, family)
    mine = _mine(connection, org, user, kind, platform=platform, now=now)
    return {
        "user": user,
        **_own_accesses(held and not refused, refused, mine),
        "operator": _family_pool(connection, org, admin, family, platform=platform, now=now),
        "api_key": access.has_record(connection, user, api_key.credential_kind),
    }


def _family_pool(
    connection: Connection,
    org: UUID,
    admin: Sequence[str],
    family: str,
    *,
    platform: PlatformState | None,
    now: datetime,
) -> list[dict[str, Any]]:
    """The subscriptions of `family` the organization `org` holds (ADR-1882) and, for an admin's private organization,
    those of the organizations `admin` it is served for (ADR-1907; `shared.admin_records` and `shared.admin_further`
    judge the volume bound again in their own statements and fail closed), as pool entries (`_entries`): only
    those the hub's verdict verifies (`_verified`). A further record counts while a device of `org` runs sessions on it
    (`shared.takes_further`, asked only when there may be one). So does one a person released for these organizations,
    by name or through the operator's pool, by the rule of the first program's (`shared.lent`), while a device of `org`
    opens those, for one of the pool alone a platform device (`shared.startable`). The limits of the record every
    runner of the program opens are kept under its organization's key of the family as well."""
    kind = access.record_kind("subscription", family)
    primary = access.org_record(connection, org, kind)
    unnamed = {} if primary is None else {primary: org}
    for owner, record in shared_rule.admin_records(connection, org, admin, kind).items():
        unnamed[record] = UUID(owner)
    owners = dict(unnamed)
    further = shared_rule.org_further(connection, org, kind)
    if (further or admin) and shared_rule.takes_further(connection, org):
        owners |= dict.fromkeys(further, org)
        for owner, others in shared_rule.admin_further(connection, org, admin, kind).items():
            owners |= dict.fromkeys(others, UUID(owner))
    lent = shared_rule.lent(connection, [org, *admin], platform, kind, private=org)
    owners |= {release.id: release.owner for release in shared_rule.startable(connection, org, lent)}
    records = _verified(connection, owners, platform, kind)
    by_family = {str(record): limits.own_key(unnamed[record], family) for record in records if record in unnamed}
    return _entries(connection, records, now, by_family)


def _family_models(
    connection: Connection,
    user: UUID,
    root_key: bytes,
    org: UUID,
    admin: Sequence[str],
    *,
    platform: PlatformState | None,
    crossing: dict[str, bool],
    catalog: ModelCatalog,
    now: datetime,
) -> list[dict[str, Any]]:
    """The models of every further program's family (`programs.FAMILY_MODELS`), in the order of the table, each judged
    over the family's accesses (`_family_access`), which are read once per family, with the list prices of `catalog`."""
    listed: list[dict[str, Any]] = []
    for family, items in programs.FAMILY_MODELS.items():
        accesses = _family_access(connection, user, family, root_key, org, admin=admin, platform=platform, now=now)
        listed.extend(
            _family_model(connection, family, item, accesses=accesses, crossing=crossing, catalog=catalog, now=now)
            for item in items
            if item.runs()
        )
    return listed


def _family_retired(catalog: ModelCatalog) -> dict[str, dict[str, str]]:
    """The retired models of the further programs' families in the form of `ModelCatalog.withheld`."""
    models = catalog.models()
    return {
        model: {"label": models.get(model, {}).get("label", model), "reason": RETIRED} for model in programs.retired()
    }


def _model(
    connection: Connection,
    model: str,
    info: Any,
    *,
    catalog: ModelCatalog,
    accesses: dict[str, Any],
    now: datetime,
    families: bool = False,
) -> dict[str, Any]:
    found: list[dict[str, Any]] = []
    for kind in ACCESSES:
        if model not in catalog.allowed[CATALOG_KIND[kind]]:
            found.append(_entry(kind, available=False, reason=NOT_OFFERED))
        elif kind == "subscription":
            found.append(_any_own(connection, accesses, model, now))
        elif kind == "operator":
            found.append(_operator(accesses["operator"], model, now))
        else:
            found.append(_entry(kind, available=accesses[kind], reason=NO_ACCESS))
    named = _catalog_family(catalog, model) if families else None
    there = found
    walked = PREFERRED.get(accesses["preference"], PREFERRED["auto"])
    found = _crossing([_preferred(entry, walked) for entry in found], walked, accesses)
    # a model of DFX access only pins its new task to that access (`pinning.of_model`), so neither the caller's
    # preference nor the crossing rules decide whether it may be chosen - only whether DFX access is there; its
    # entries still say what those settings do, which is what a task without a pin walks: `unpinned` names the
    # result for such a task, so no client derives it (KONZEPT E-58)
    dfx_only = named == combinations.OPENROUTER
    state, until = _summary(there if dfx_only else found)
    family = {} if named is None else {"provider_family": named}
    walking: dict[str, Any] = {}
    if dfx_only:
        walks, release = _summary(found)
        walking = {"unpinned": {"state": walks, "until": release, "selectable": walks in (AVAILABLE, QUOTA)}}
    return {
        **family,
        **walking,
        "model_id": model,
        "label": info.get("label", model),
        "retires": info.get("retires"),
        "context_window": info["context_window"],
        "max_output": info["max_output"],
        "price_per_mtok": dict(info["price_per_mtok"]),
        "available": state == AVAILABLE,
        "state": state,
        "until": until,
        "selectable": state in (AVAILABLE, QUOTA),
        "access": found,
    }


def default_of(connection: Connection, user: UUID) -> dict[str, Any]:
    """`default` of the list as the person's settings hold it, for an answer without a stored list
    (`agent_hub.models.lists.served`): the stored access preference (`auto` without one) and the stored model."""
    settings = connection.execute(
        "SELECT COALESCE(model_access, 'auto'), model_id FROM hub.user_settings WHERE user_id = %s", (user,)
    ).fetchone()
    return {
        "model_access": "auto" if settings is None else settings[0],
        "model_id": None if settings is None else settings[1],
    }


def org_models(
    connection: Connection,
    org: UUID,
    user: UUID,
    *,
    now: datetime,
    window: int,
    platform: PlatformState | None,
    catalog: ModelCatalog,
    families: bool = False,
    root_key: bytes = b"",
    admin_on: bool = False,
) -> dict[str, Any]:
    """The list `GET /v1/orgs/{org}/models` answers (module docstring), computed by the jobs of the stored lists for
    each member of the organization and stored (`agent_hub.models.lists`, ADR-5092); no request calls it.
    With `families` (the feature `multi_agent` on) every model names its `provider_family` and the relayed families'
    models follow the catalog's (`_family_models`, their records checked under `root_key`). `admin_on`: the switch
    `admin_private_accesses` (ADR-1907) - the pool of an admin's private organization is the one its sessions are
    placed on."""
    settings = connection.execute(
        "SELECT COALESCE(model_access, 'auto'), model_id, COALESCE(fallback_own_to_dfx, false),"
        " COALESCE(fallback_operator_to_platform, true) FROM hub.user_settings WHERE user_id = %s",
        (user,),
    ).fetchone()
    # an admin's private organization is served for the organizations its owner is an active admin of as well, as the
    # decision places its sessions (ADR-1907, `shared.admin_orgs`); `admin` holds those organizations, none while the
    # caller's reading of the switch (`admin_on`) is off
    admin = shared_rule.admin_orgs(connection, org, user, on=admin_on)
    pool = shared_with(connection, org, platform, now, admin)
    held = access.has_record(connection, user, "claude_subscription")
    held = held and not opening.yields_in(connection, user, None, org, lambda: platform, private=bool(admin)).everywhere
    refused = held and _own_refused(connection, user, now)
    mine = _mine(connection, org, user, access.record_kind("subscription", None), platform=platform, now=now)
    accesses = {
        "preference": "auto" if settings is None else settings[0],
        "own_to_dfx": False if settings is None else settings[2],
        "operator_to_platform": True if settings is None else settings[3],
        "user": user,
        # a refused or login-required own subscription is no own access, as for the decision (`access.walk`): it bars
        # no DFX access by the crossing rules and offers nothing
        **_own_accesses(held and not refused, refused, mine),
        "operator": pool,
        "api_key": access.has_record(connection, user, "anthropic_api_key"),
        "platform": quotas.platform_available(connection, org, now, window),
    }
    if accesses["platform"] and accesses["preference"] == "auto":
        # a logged-out own subscription of the other program bars the paid DFX access as well (`access.Reader.ended`);
        # read only where nothing else decides it
        settled = refused or accesses["subscription"] or accesses["api_key"] or accesses["own_to_dfx"]
        accesses["refused"] = refused or (not settled and access.logged_out(connection, user))
    crossing = {name: bool(accesses[name]) for name in ("own_to_dfx", "operator_to_platform")}
    return {
        "default": {
            "model_access": "auto" if settings is None else settings[0],
            "model_id": None if settings is None else settings[1],
        },
        "models": [
            *(
                _model(connection, model, info, catalog=catalog, accesses=accesses, now=now, families=families)
                for model, info in catalog.models().items()
                # a further program's model is chosen from its family's table, never as a model of the catalog
                if not programs.known(model) and not catalog.retired(model)
            ),
            *(
                _family_models(
                    connection,
                    user,
                    root_key,
                    org,
                    admin,
                    platform=platform,
                    crossing=crossing,
                    catalog=catalog,
                    now=now,
                )
                if families
                else ()
            ),
        ],
        "withheld": [
            {"model_id": model, "label": entry["label"], "reason": entry["reason"]}
            for model, entry in {**catalog.withheld(), **(_family_retired(catalog) if families else {})}.items()
        ],
    }
