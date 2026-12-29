"""Routes of the models area (ADR-081 sections 5 and 6, KOR-50).

- `POST /v1/tasks/{task}/model-consent` (`task:write`): a person allows DFX model access for the task while its own
  access is used up. The task keeps the consent (`task.model_consent`); the hub writes the audit row
  `task.model_consent` (`changed`: false when the task had it already), derives the task's attention record again (a
  `quota_choice` becomes `quota_wait`) and hints `reconcile {}` to the devices of the task's live sessions, which
  receive the consent as `model_consent` with the sessions and resume them. Answer `{task_id, model_consent: true}`.
- `GET /v1/orgs/{org}/quotas` (`org:member`, read resource `org.quotas`): `agent_hub.models.quotas.org_quotas` with
  the verified platform log (ADR-079) and the hub's online window.
- `PUT /v1/tasks/{task}/model` (`task:write`, the task's owner only, KONZEPT E-65, ADR-641 section 1): `{model_id}`
  chooses the task's model or clears it (null: the owner's default); `agent_hub.models.choice.set_task_model`. Answer
  `{}`.
- `GET /v1/orgs/{org}/models` (`org:member`, read resource `org.models`, ADR-641 section 4):
  `agent_hub.models.choice.org_models` with the hub's model catalog, the verified platform log and the online window;
  while the feature `multi_agent` is on also with the families of every model and the relayed families' models.

A given consent and a changed model are occasions to decide the access of the task's live sessions again (ADR-818
section 6): the request keeps the open decision with its time and trigger, and the hub makes it right after the
answer (`agent_hub.models.pending`, ADR-1191 section 4).

Unknown, malformed and foreign IDs answer `404 not_found` alike (a write on a known task without the right: `403`).
"""

from __future__ import annotations

import asyncio
from functools import partial
from typing import Any, cast
from uuid import UUID

from agent_hub.attention import store as attention
from agent_hub.auth.fields import Empty, ModelId, Strict
from agent_hub.db import snapshot
from agent_hub.db.pool import transaction
from agent_hub.events import ordered
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.models import access, choice, pending
from agent_hub.models.quotas import PARTS, org_quotas
from agent_hub.orgs import rights
from agent_hub.orgs.logs import platform_state
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, audit
from agent_hub.tasks.service import task_for_write
from agent_hub.usage.polling import subscription_kinds
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def consent(context: HubContext, user: UUID, task_id: UUID) -> tuple[dict[str, Any], Effects]:
    """`POST /v1/tasks/{task}/model-consent` (module docstring)."""
    now = context.clock()
    effects = Effects()
    with transaction(context.pool) as connection:
        task = task_for_write(connection, user, task_id)
        changed = connection.execute(
            "UPDATE hub.task SET model_consent = true WHERE id = %s AND NOT model_consent RETURNING id", (task.id,)
        ).fetchone()
        audit(connection, Actor("user", user), "task.model_consent", task, now, detail={"changed": changed is not None})
        if changed is not None:
            attention.refresh(connection, task.id, now, effects)
            for (device,) in connection.execute(
                "SELECT DISTINCT device_id FROM hub.session WHERE task_id = %s AND device_id IS NOT NULL"
                " AND state NOT IN ('stopped', 'failed') ORDER BY device_id",
                (task.id,),
            ):
                effects.hint(device, "reconcile", {})
            # the consent allows DFX access: the hub decides the access of the task's sessions again (ADR-818), right
            # after the answer (`agent_hub.models.pending`, ADR-1191)
            pending.task(connection, effects, task.id, access.CONSENT, now, user=user)
    return {"task_id": str(task.id), "model_consent": True}, effects


def quotas(context: HubContext, user: UUID, org: UUID, wanted: ordered.Wanted | None = None) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/quotas` (module docstring)."""
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        platform = platform_state(connection, context.config.platform_root_key)
        answer = partial(
            org_quotas,
            org=org,
            user=user,
            now=context.clock(),
            window=context.config.device_online_seconds,
            platform=platform,
            kinds=subscription_kinds(context.config.features),
            admin=context.config.features.enabled(ADMIN_PRIVATE_ACCESSES),
            wanted=wanted,
        )
        if wanted is None:
            return answer(connection)
    # a page and its total come from one snapshot, which the check of the right is no part of: it may write
    return snapshot.read(context.pool, answer)


@router.post("/v1/tasks/{task}/model-consent", auth="browser", right="task:write")
async def post_model_consent(context: Context, principal: CurrentPrincipal, task: str, body: Empty) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    answer, effects = await asyncio.to_thread(consent, context, user, path_id(task))
    effects.flush()
    return answer


@router.get("/v1/orgs/{org}/quotas", auth="browser", right="org:member", read_resource="org.quotas")
async def get_org_quotas(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    wanted = ordered.asked(PARTS, part=part, before=before, limit=limit)
    return await asyncio.to_thread(quotas, context, user, path_id(org), wanted)


class ModelBody(Strict):
    """Body of `PUT /v1/tasks/{task}/model`: the task's model, null for the owner's default (ADR-641 section 1)."""

    model_id: ModelId | None


def task_model(context: HubContext, user: UUID, task_id: UUID, model_id: str | None) -> Effects:
    """`PUT /v1/tasks/{task}/model` (module docstring) in one transaction; the effects. A changed model is an
    occasion to decide the access of the task's sessions again (ADR-818 section 6): a required model is served only
    by the accesses whose catalog allows it."""
    now = context.clock()
    with transaction(context.pool) as connection:
        effects = choice.set_task_model(
            connection,
            user,
            task_id,
            model_id,
            now=now,
            catalog=context.config.model_catalog,
        )
        if effects.frames:  # the model changed (an unchanged one announces nothing)
            # decided right after the answer (`agent_hub.models.pending`, ADR-1191)
            pending.task(connection, effects, task_id, access.MODEL, now, user=user)
    return effects


@router.put("/v1/tasks/{task}/model", auth="browser", right="task:write")
async def put_task_model(context: Context, principal: CurrentPrincipal, task: str, body: ModelBody) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    effects = await asyncio.to_thread(task_model, context, user, path_id(task), body.model_id)
    effects.flush()
    return {}


def models(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/models` (module docstring)."""
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        platform = platform_state(connection, context.config.platform_root_key)
        return choice.org_models(
            connection,
            org,
            user,
            now=context.clock(),
            window=context.config.device_online_seconds,
            platform=platform,
            catalog=context.config.model_catalog,
            families=context.config.features.enabled(MULTI_AGENT),
            root_key=context.config.platform_root_key,
            admin_on=context.config.features.enabled(ADMIN_PRIVATE_ACCESSES),
        )


@router.get("/v1/orgs/{org}/models", auth="browser", right="org:member", read_resource="org.models")
async def get_org_models(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(models, context, user, path_id(org))
