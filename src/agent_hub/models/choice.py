"""The model of a task and the list of models one may choose (KONZEPT E-65, ADR-641 sections 1 and 4).

- `set_task_model(connection, user, task_id, model_id, *, now, catalog)`: `PUT /v1/tasks/{task}/model` in
  the caller's transaction - `task:write` (`task_for_write`) and the task's owner only (`403 forbidden` for every other
  writer: the task runs on its owner's accesses, which the list below describes for its caller), a model of the catalog
  (`agent_hub.models.allowed.check`; clearing always passes; a device without the feature `task.model` refuses
  nothing: the task's sessions go only to a device that announced it, `agent_hub.scheduler.load.with_model`),
  for a task pinned to a combination only a model of it (ADR-1027, `agent_hub.agents.pinning.check_model`,
  `409 combination_fixed`), the audit row `task.model {model_id}` (none for an unchanged value),
  the `task` frame and the hint `reconcile {}` to the devices of the task's live sessions (the new model serves the
  task's next session and its subagents that have no binding yet; a bound session keeps its model, ADR-791).
  Right after the answer of a chosen model (`after_choice`, ADR-2431 decision 9) the notification worker ends
  every main session placed on a device without `task.model` whose start the hub has not seen begin and creates its
  successor, which the scheduler's worker places for the model, and ends every such subagent without a successor
  (`replace_outdated`). The
  pattern of `PUT /v1/tasks/{task}/github-identity` (`agent_hub.github.routes.set_task_identity`).
- `org_models(connection, org, user, *, now, window, platform, catalog)`: `GET /v1/orgs/{org}/models` - the caller's
  default (`user_settings`), every model of the catalog in catalog order with its label, retirement day, limits and list
  prices and, per access, whether it offers the model now and why not:
  * `subscription` (the caller's own primary `claude_subscription` record, not a duplicate of an organization's
    subscription, HOT-39) and `operator` (the organization's pool as the runner serves it: the token files of the
    platform devices the verified platform log grants the organization, ADR-079, and the further subscriptions the one
    rule of list and placement releases for the organization, ADR-788, `shared_with`; for an admin's private
    organization also those of the organizations its owner is an active admin of, as the decision places its
    sessions, ADR-1907):
    `not_offered` when the catalog does not allow the model for `subscription`,
    `no_access` without the access, `quota_used_up` with `until` when every subscription of it has used up a window
    that counts for the model (`quotas.subscription_state` with the model's family: the 5 hours, the week and the week
    of that family; for Fable the week of Fable) - the earliest release among them, null when none is known; the own
    subscription whose current version its provider refused or that needs a login is `no_access`, and a further
    subscription that needs a login offers nothing, as the hub's decision excludes them (`access.own_refusal`,
    `access.NEEDS_LOGIN`); an
    operator file the device reports `blocked` or `ignored` offers nothing, and a `deferred` one counts as used up
    until its deferral ends - or until the release of a window it has used up -: a task on the model waits for that
    time, as the hub's decision orders it (`agent_hub.models.access.pool`, ADR-818 section 3);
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
  pool whose quota for the model is used up, `platform` serves only with `fallback_operator_to_platform`. Such an
  access that would offer the model is `dfx_setting`. A task's own consent (`task.model_consent`) lifts the first rule
  for that task; the list of the organization cannot see it.
  Per model the hub also names the result for a picker (`_summary`, KONZEPT E-58: the clients compute none of it):
  `state` - `available` when an access offers it now, else `quota_used_up` when an access has used up its quota for
  it, else `dfx_setting` when only a DFX access the caller's fallback settings bar would offer it, else
  `not_preferred` when only an access outside the preference would offer it, else `no_access` when an access
  the catalog allows for it is missing, else `not_offered` -, `until` (for `quota_used_up` the earliest known release
  among those accesses, else null) and `selectable` (`available` or `quota_used_up`: a person may choose the model, a
  used-up one runs once its quota is free again).
  `withheld`: the catalog's models the provider does not offer at all, with their reason. The readings are those of
  "My subscriptions" for the own subscription (its primary reading, the newest measuring device's windows with its
  latest limit, `agent_hub.subscriptions.store.reading_of`), of `GET /v1/orgs/{org}/quotas` for the token files and
  DFX access (`agent_hub.models.quotas`) and of `subscription_quota` for the shared subscriptions; nothing here is a
  list of its own.
  While the feature `multi_agent` is on (ADR-1027) every model names its `provider_family` - a catalog model `claude`
  when the catalog allows it for a Claude access, else `openrouter` -, and the models of the relayed families
  (`agent_hub.agents.programs.FAMILY_MODELS`, the one table of them) follow the catalog's (`_family_access`): for
  `openai` the caller's own `api_key` and `subscription` records under `CK`, for `subscription` also the caller's
  organization's `openai_subscription` (ADR-1882 as amended on 2026-12-21; one indexed probe, `access.org_record`) -
  for an admin's private organization also that of an organization it is served for (ADR-1907, the reading of
  `shared.admin_orgs` without a device, as for the pool); for
  the relayed `google` only the access `api_key` (the caller's own record of the family, sealed to the central
  executor). A model is `available` while one of its accesses is usable, else `no_access`; no output limit and no
  price (null). While it is off the answer is as before ADR-1027.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning, programs, relay
from agent_hub.audit.recorder import unchanged
from agent_hub.config import ModelCatalog
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.device.features import TASK_MODEL
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.models import access, limits, quotas
from agent_hub.models.allowed import check_task as check
from agent_hub.scheduler.core import AFTER_ANSWER, after_answer
from agent_hub.sessions import failover, rows, transitions
from agent_hub.sessions.derive import FAILED, MODEL_OUTDATED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit, lock_task, refresh_task
from agent_hub.subscriptions import shared as shared_rule
from agent_hub.subscriptions.accounts import duplicate_owners
from agent_hub.subscriptions.shared import released_in
from agent_hub.subscriptions.store import reading_of
from agent_hub.tasks.service import task_for_write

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
    effects.org_frame(task.org_id, "task", cast(dict[str, Any], rows.task_json(connection, task.id)))
    for (device,) in connection.execute(LIVE_DEVICES, (task.id, model_id is not None, TASK_MODEL)):
        effects.hint(device, "reconcile", {})
    return effects


LIVE_DEVICES = (
    "SELECT DISTINCT s.device_id FROM hub.session s JOIN hub.device d ON d.id = s.device_id"
    " WHERE s.task_id = %s AND s.state NOT IN ('stopped', 'failed')"
    " AND NOT (%s AND s.state = 'requested' AND NOT (%s = ANY(d.features))) ORDER BY s.device_id"
)
"""The devices of the task's live sessions; for a chosen model without the starts the hub ends right after the answer
(`replace_outdated`), whose device gets its hint once they ended."""
OUTDATED = (
    "SELECT EXISTS (SELECT 1 FROM hub.task t JOIN hub.session s ON s.task_id = t.id"
    " JOIN hub.device d ON d.id = s.device_id WHERE t.id = %s AND t.state <> 'closed' AND t.model_id IS NOT NULL"
    " AND NOT t.model_by_role AND s.state = 'requested' AND NOT (%s = ANY(d.features)))"
)
"""Whether a person chose the task's model and a session of the open task still waits to start on a device that has not
announced `task.model`."""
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


def after_choice(connection: Connection, task_id: UUID, now: datetime) -> Effects:
    """What a chosen model leaves for right after its answer (`agent_hub.models.pending`: the open row of the choice is
    the durable mark, its trigger `access.MODEL`), in the caller's transaction; the effects. `OUTDATED` is read without
    a lock first: once the choice is committed the scheduler places the task only on a device that runs the model, so
    the starts it names only become fewer, and a choice that ends none takes neither the audit lock nor the task row.
    It is read again under the lock, since the model may have been cleared meanwhile."""
    effects = Effects()
    if not _outdated(connection, task_id):
        return effects
    task = lock_task(connection, task_id)
    if task is not None and _outdated(connection, task_id):
        replace_outdated(connection, task, now, effects=effects)
    return effects


def _outdated(connection: Connection, task_id: UUID) -> bool:
    row = cast(tuple[Any, ...], connection.execute(OUTDATED, (task_id, TASK_MODEL)).fetchone())
    return bool(row[0])


def replace_outdated(connection: Connection, task: TaskRow, now: datetime, *, effects: Effects) -> None:
    """The task's model was just chosen (`after_choice`): a main session placed on a device without `task.model`
    whose start the hub has not seen begin (`requested`) is ended by the hub - `failed` with its own reason
    `TAKEN_BACK` (`model_outdated`), which is no start failure of the device - and its device gets the hint
    `reconcile`, so it no longer finds the session in its desired state. Its successor
    (`agent_hub.sessions.failover.successor`, a new session ID carrying the undelivered prompts - its first transition
    `requested` and audit `session.requested` name `model_outdated`, no device failure, and it acts for the author of
    the first prompt it takes, else for the person the ended start was for; when the ended start itself continued an
    earlier session - the successor of a session lost with its device, or an attempt of such a chain, `failover_of`
    set - it takes over that start's marks and continues the earlier session, so its device hands the interrupted
    instruction over and restores from the checkpoint pinned for it) is created waiting without a device, its task
    `scheduling` without a reason (`scheduler.core.AFTER_ANSWER`, ADR-2431): no placement is decided here, and the
    scheduler's worker places it right after the commit for the task's model (`agent_hub.scheduler.reschedule`): on a
    device that runs it, else it waits `device_outdated`. The session ID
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
        found = failover.successor(
            connection,
            task,
            session_id,
            was=WAS,
            triggered_by=triggered_by,
            decision=AFTER_ANSWER,
            now=now,
            effects=effects,
            reason=TAKEN_BACK,
            # a start that itself continued a session lost with its device ran no agent: its successor continues
            # that session (`failovers` of its device, `resume_from`, its cut), not the ended start
            carried=failover.marks(connection, session_id),
        )
        if found is None:  # an interrupted start that takes no prompt: nothing follows until the next prompt
            refresh_task(connection, task, now, HUB, effects)
        else:
            after_answer(effects, task.wg_id)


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


def _own_refused(connection: Connection, user: UUID, now: datetime) -> bool:
    """The own subscription's current version is refused by its provider or needs a login (`access.own_refusal`)."""
    key = limits.own_key(user)
    return access.own_refusal(connection, user, limits.active(connection, [key], now).get(key, [])) is not None


def _own(connection: Connection, user: UUID, model: str, now: datetime, held: bool) -> dict[str, Any]:
    # `held` is False as well for a record whose current version its provider refused or that needs a login
    # (`org_models`, `_own_refused`, as a new start sees it: `access.own_step`): it offers nothing
    if not held:
        return _entry("subscription", available=False, reason=NO_ACCESS)
    # the windows "My subscriptions" shows: the newest measuring device's, never a stale row of another device
    reading = reading_of(connection, user, user, primary=True)
    windows = [] if reading is None else reading["windows"]
    family = quotas.model_family(model)
    release = quotas.own_release(connection, user, windows, now, family=family, blocked=False)
    return _quota_entry("subscription", [] if release is None else [_release(release, now)], release is None)


def _operator(files: list[dict[str, Any]] | None, model: str, now: datetime) -> dict[str, Any]:
    if files is None:
        return _entry("operator", available=False, reason=NO_ACCESS)
    family = quotas.model_family(model)
    usable, releases = False, []
    for entry in files:
        if entry["state"] not in (USABLE, EXHAUSTED, DEFERRED):
            continue  # blocked or ignored: offers nothing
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
    return _quota_entry("operator", releases, usable)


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
    """The further subscriptions the organization's pool serves besides the operator's token files: those the one rule
    of the list and of the placement releases for the organization (`agent_hub.subscriptions.shared.released_in`,
    ADR-788) - for an admin's private organization also for the organizations `admin` it is served for (ADR-1907,
    `shared.admin_orgs`) -, as pool entries with their newest reading (`subscription_quota`). One without a reading, or
    whose reading is unreadable, counts as usable: the hub's decision keeps it eligible and ranks it after every one
    with a figure (`agent_hub.models.access`, ADR-818 section 4). The limit the hub keeps
    centrally for one (`agent_hub.models.limits.state`, ADR-818 section 6) is its state, as a token file brings its
    state from its device: `blocked`, `exhausted` until its end, or `deferred`."""
    # the read holds the volume bound itself for an admin's private organization (ADR-1907 section 7a)
    private = str(org) if admin else None
    ids = [release.id for release in released_in(connection, [str(org), *admin], platform, private=private)]
    rows = connection.execute(SHARED_WITH, {"ids": ids}).fetchall()
    held = limits.states(connection, [record for record, _windows, _unreadable in rows], now)
    # a record whose current version needs a login offers nothing, as the decision excludes it (`access.TOKEN`)
    stale = {row[0] for row in connection.execute(access.NEEDS_LOGIN, (ids,)).fetchall()} if ids else set()
    found = []
    for record, windows, unreadable in rows:
        limit = held.get(record)
        state = USABLE if limit is None else limit.kind
        found.append(
            {
                "state": limits.BLOCKED if record in stale else state,
                "windows": [] if windows is None or unreadable else list(windows),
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


def _relayed(family: str, item: programs.FamilyModel, *, usable: dict[str, bool]) -> dict[str, Any]:
    """A model of a further program's family (`programs.FAMILY_MODELS`, ADR-1027) in the form of a catalog model: its
    accesses are the caller's records of the family (`usable`, by access kind, `_family_access`) - for `openai` the API
    key and the subscription under `CK` like the first program's, the subscription also as the caller's
    organization's `openai_subscription` (ADR-1882 as amended on 2026-12-21), for the relayed `google` the API key
    sealed to the central executor (its subscription waits for the owner's decision) -, every other access is
    `not_offered`; the family's table names no output limit and no price (null)."""
    found = [
        _entry(kind, available=usable[kind], reason=NO_ACCESS)
        if kind in usable
        else _entry(kind, available=False, reason=NOT_OFFERED)
        for kind in ACCESSES
    ]
    available = any(usable.values())
    state = AVAILABLE if available else NO_ACCESS
    return {
        "provider_family": family,
        "model_id": item.model_id,
        "label": item.model_id,
        "retires": None,
        "context_window": item.context_window,
        "max_output": None,
        "price_per_mtok": None,
        "available": available,
        "state": state,
        "until": None,
        "selectable": available,
        "access": found,
    }


def _family_access(
    connection: Connection,
    user: UUID,
    family: str,
    root_key: bytes,
    org: UUID | None = None,
    *,
    admin: Sequence[str] = (),
) -> dict[str, bool]:
    """The caller's accesses of a further program's family, by access kind: for a family that is not relayed
    (`openai`) the own records of both kinds under `CK` (`access.has_record`, the first program's check of an own
    record) and, for the subscription kind, the record the organization `org` holds of it (ADR-1882 as amended on
    2026-12-21, `access.org_record`: one indexed probe), which every session of the organization runs on - for an
    admin's private organization also the record of an organization `admin` it is served for (ADR-1907,
    `shared.admin_orgs` without a device, as the decision places its sessions: `shared.ADMIN_RECORDS`, one statement,
    only when `org` holds none). A further record of the organization, or of one it is served for, counts while a device
    of `org` runs sessions on it (`_further_record`, ADR-1882). For the relayed family (`google`) only the API key
    record sealed to a central executor (`agent_hub.agents.relay.has_record`)."""
    rows = [row for row in combinations.ALLOWED if row.family == family]
    if not any(row.relayed for row in rows):
        return {
            row.kind: access.has_record(connection, user, row.credential_kind)
            or (
                row.kind == combinations.SUBSCRIPTION
                and org is not None
                and (
                    access.org_record(connection, org, row.credential_kind) is not None
                    or _further_record(connection, org, admin, row.credential_kind)
                    or _admin_record(connection, org, admin, row.credential_kind)
                )
            )
            for row in rows
        }
    pinned = next(row for row in rows if row.kind == combinations.API_KEY)
    return {combinations.API_KEY: relay.has_record(connection, user, pinned, root_key)}


def _further_record(connection: Connection, org: UUID, admin: Sequence[str], kind: str) -> bool:
    """The organization `org`, or for an admin's private organization one of `admin` it is served for, holds a further
    record of `kind` that a device of `org` can run a session on (`shared_rule.takes_further`, ADR-1882); asked only
    when `org` holds no primary one. The devices are read only once a further record was found or `admin` names an
    organization that may hold one."""
    if shared_rule.org_further(connection, org, kind):
        return shared_rule.takes_further(connection, org)
    return bool(
        admin and shared_rule.takes_further(connection, org) and shared_rule.admin_further(connection, org, admin, kind)
    )


def _admin_record(connection: Connection, org: UUID, admin: Sequence[str], kind: str) -> bool:
    """One of the organizations `admin` the admin's private organization `org` is served for holds its primary record
    of `kind` (ADR-1907, `shared_rule.admin_records`, which judges the volume bound again in the same statement and
    fails closed); nothing is read without them."""
    return bool(shared_rule.admin_records(connection, org, admin, kind))


def _family_models(
    connection: Connection, user: UUID, root_key: bytes, org: UUID | None = None, admin: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """The models of every further program's family (`programs.FAMILY_MODELS`), in the order of the table, each
    available while the caller holds a usable access of the family, its own or the organization's subscription - for
    an admin's private organization also that of an organization `admin` it is served for (`_family_access`)."""
    listed: list[dict[str, Any]] = []
    for family, items in programs.FAMILY_MODELS.items():
        usable = _family_access(connection, user, family, root_key, org, admin=admin)
        listed.extend(_relayed(family, item, usable=usable) for item in items)
    return listed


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
            found.append(_own(connection, accesses["user"], model, now, accesses["subscription"]))
        elif kind == "operator":
            found.append(_operator(accesses["operator"], model, now))
        else:
            found.append(_entry(kind, available=accesses[kind], reason=NO_ACCESS))
    walked = PREFERRED.get(accesses["preference"], PREFERRED["auto"])
    found = _crossing([_preferred(entry, walked) for entry in found], walked, accesses)
    state, until = _summary(found)
    family = {"provider_family": _catalog_family(catalog, model)} if families else {}
    return {
        **family,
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
    """The answer of `GET /v1/orgs/{org}/models` (module docstring); the caller checks `org:member`. With `families`
    (the feature `multi_agent` on) every model names its `provider_family` and the relayed families' models follow the
    catalog's (`_family_models`, their records checked under `root_key`). `admin_on`: the switch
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
    served = [str(org), *admin]
    granted_to = [found for found in served if platform is not None and platform.operator_subscribed(found)]
    granted = bool(granted_to)
    shared = shared_with(connection, org, platform, now, admin)
    pool = (quotas.operator_files(connection, UUID(granted_to[0]), now) if granted else []) + shared
    held = access.has_record(connection, user, "claude_subscription") and user not in duplicate_owners(
        connection, [user]
    )
    refused = held and _own_refused(connection, user, now)
    accesses = {
        "refused": refused,
        "preference": "auto" if settings is None else settings[0],
        "own_to_dfx": False if settings is None else settings[2],
        "operator_to_platform": True if settings is None else settings[3],
        "user": user,
        # a refused or login-required own subscription is no own access, as for the decision (`access.walk`): it bars
        # no DFX access by the crossing rules and offers nothing
        "subscription": held and not refused,
        "operator": pool if granted or shared else None,
        "api_key": access.has_record(connection, user, "anthropic_api_key"),
        "platform": quotas.platform_available(connection, org, now, window),
    }
    return {
        "default": {
            "model_access": "auto" if settings is None else settings[0],
            "model_id": None if settings is None else settings[1],
        },
        "models": [
            *(
                _model(connection, model, info, catalog=catalog, accesses=accesses, now=now, families=families)
                for model, info in catalog.models().items()
            ),
            *(_family_models(connection, user, root_key, org, admin) if families else ()),
        ],
        "withheld": [
            {"model_id": model, "label": entry["label"], "reason": entry["reason"]}
            for model, entry in catalog.withheld().items()
        ],
    }
