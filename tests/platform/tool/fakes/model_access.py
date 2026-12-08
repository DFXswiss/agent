"""Model access routes of the hub fake as the hub runs them (ADR-081 sections 5 and 6, ADR-641, 03-api.md):

- `GET /v1/orgs/{org}/quotas` (`org:member`, else `404 not_found`): the answer stored for the org in
  `ModelAccess.quotas`, by default nothing readable, no operator subscriptions and no DFX access;
- `POST /v1/tasks/{task}/model-consent` (writers of the task's workgroup, unknown or not writable `404`): records the
  consent in `ModelAccess.consents` and answers `{task_id, model_consent: true}`;
- `PUT /v1/tasks/{task}/model {model_id}` in the order of `agent_hub.models.choice.set_task_model`: an unknown task
  `404 not_found`; the task's owner only (`403 forbidden` for everyone else, also every other writer of its
  workgroup: the task runs on its owner's accesses); a model of the catalog (`hubfake.CATALOG_MODELS`) or null, else
  `400 params_invalid` at `/model_id`; a chosen model (not null) behind the feature gate `task.model`
  (`409 peer_outdated` with `detail.devices` while `HubFake.model_outdated` names devices, `HubFake.model_refused`);
  then sets the row's `model_id`, records `(task, model_id)` in `ModelAccess.task_models` and answers `{}`;
- `GET /v1/orgs/{org}/models` (`org:member`, else `404 not_found`): the answer stored for the org in
  `ModelAccess.models`, by default the caller's default and two empty lists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from ..hubfake import HubFake, Json, Request

EMPTY: Json = {
    "own": {"windows": [], "unreadable": None, "limited": None},
    "operator": {"granted": False, "subscriptions": []},
    "platform": {"available": False},
}
NO_MODELS: Json = {"default": {"model_access": "subscription", "model_id": None}, "models": [], "withheld": []}


@dataclass
class ModelAccess:
    quotas: dict[str, Any] = field(default_factory=dict)
    consents: list[str] = field(default_factory=list)
    models: dict[str, Any] = field(default_factory=dict)
    task_models: list[tuple[str, str | None]] = field(default_factory=list)


def model_access(hub: HubFake) -> ModelAccess:
    found = getattr(hub, "model_access", None)
    if found is None:
        found = ModelAccess()
        setattr(hub, "model_access", found)  # noqa: B010
    return cast(ModelAccess, found)


def install(hub: HubFake) -> None:
    found = model_access(hub)

    def member(request: Request, org: str) -> bool:
        stored = hub.orgs.get(org)
        return stored is not None and stored.log.state.member(cast(str, request.user)) is not None

    def writable(request: Request, task: str) -> Json | None:
        stored = hub.tasks.get(task)
        wg = None if stored is None else stored["task"]["wg_id"]
        org = None if wg is None else hub.org_of_wg(wg)
        state = None if org is None else hub.orgs[org].log.state
        if state is None or not state.can_write_wg(cast(str, request.user), cast(str, wg)):
            return None
        return cast(Json, stored)

    def org_quotas(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if not member(request, org):
            return 404, {"error": "not_found"}
        return 200, found.quotas.get(org, EMPTY)

    def consent(request: Request, body: Any, task: str) -> tuple[int, Any]:
        if writable(request, task) is None:
            return 404, {"error": "not_found"}
        found.consents.append(task)
        return 200, {"task_id": task, "model_consent": True}

    def task_model(request: Request, body: Any, task: str) -> tuple[int, Any]:
        stored = hub.tasks.get(task)
        if stored is None:
            return 404, {"error": "not_found"}
        # `task_for_write` answers 403 on a known task without write access; the owner is a writer of the task
        if writable(request, task) is None or stored["task"]["owner_id"] != request.user:
            return 403, {"error": "forbidden"}
        model = body.get("model_id")
        refused = hub.model_refused(model)
        if refused is not None:
            return refused
        stored["task"]["model_id"] = model
        found.task_models.append((task, model))
        return 200, {}

    def org_models(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if not member(request, org):
            return 404, {"error": "not_found"}
        return 200, found.models.get(org, NO_MODELS)

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/quotas", org_quotas)
    hub.add_route("POST", r"/v1/tasks/(?P<task>[0-9a-f-]+)/model-consent", consent)
    hub.add_route("PUT", r"/v1/tasks/(?P<task>[0-9a-f-]+)/model", task_model)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/models", org_models)
