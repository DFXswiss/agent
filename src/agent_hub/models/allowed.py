"""The check of a task's model (KONZEPT E-65, ADR-641 sections 1 and 2), apart from `agent_hub.models.choice` so that
the task service can use it without importing the writes that need the task service.

- `check(catalog, model_id)`: a chosen model must be one the catalog allows for some access kind (the union of
  `/v1/config.models`; `PUT /v1/me/settings` applies the same rule for `auto`, `agent_hub.me.routes.check_model`):
  else `400 params_invalid` at `/model_id`; null (the owner's default) always passes.

A device that has not announced `task.model` refuses nothing here (ADR-641 section 2 as amended 2026-12-12): a task
whose model is chosen is placed, moved and resumed only on a device that announced it, and waits `device_outdated`
while none does (`agent_hub.scheduler.load.with_model`), so one outdated device never holds back the choice of a model
in the whole organization.
"""

from __future__ import annotations

from agent_hub.agents import programs
from agent_hub.config import ModelCatalog
from agent_hub.errors import HubError


def check(catalog: ModelCatalog, model_id: str | None) -> None:
    """`400 params_invalid` at `/model_id` for a model the catalog allows for no access kind (module docstring)."""
    if model_id is not None and not catalog.offered(model_id):
        raise HubError("params_invalid", detail={"pointers": ["/model_id"]})


def check_task(catalog: ModelCatalog, model_id: str | None) -> None:
    """`check` for a task's model, which may also be a model of a relayed provider family
    (`agent_hub.agents.programs.FAMILY_MODELS`, ADR-1027): the task's pin then decides whether it fits
    (`agent_hub.agents.pinning`) - such a model is refused for a task that is not pinned to its family."""
    if model_id is not None and not catalog.offered(model_id) and not programs.offered(model_id):
        raise HubError("params_invalid", detail={"pointers": ["/model_id"]})
