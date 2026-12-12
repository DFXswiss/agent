"""The checks of a task's model (KONZEPT E-65, ADR-641 sections 1 and 2), apart from `agent_hub.models.choice` so that
the task service can use them without importing the writes that need the task service.

- `check(catalog, model_id)`: a chosen model must be one the catalog allows for some access kind (the union of
  `/v1/config.models`; `PUT /v1/me/settings` applies the same rule for `auto`, `agent_hub.me.routes.check_model`):
  else `400 params_invalid` at `/model_id`; null (the owner's default) always passes.
- `require_feature(connection, org_id, root_key)`: the feature gate of `task.model` (`agent_hub.device.features`): while
  an active device assigned to a workgroup of the org has not announced it, a task's model is refused with
  `409 peer_outdated` naming those devices - an older runner would read past `model_required` and run the access
  default instead of the chosen model. The pattern of `agent_hub.profiles.routes.require_feature`.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.config import ModelCatalog
from agent_hub.credentials.eligibility import org_device_ids
from agent_hub.device.features import TASK_MODEL, outdated_devices
from agent_hub.errors import HubError
from agent_hub.github.identities import MAX_DETAIL_DEVICES


def check(catalog: ModelCatalog, model_id: str | None) -> None:
    """`400 params_invalid` at `/model_id` for a model the catalog allows for no access kind (module docstring)."""
    if model_id is not None and not catalog.offered(model_id):
        raise HubError("params_invalid", detail={"pointers": ["/model_id"]})


def require_feature(connection: Any, org_id: UUID, root_key: bytes) -> None:
    """The feature gate of a task's model (module docstring): `409 peer_outdated` with the outdated devices."""
    devices = [str(device) for device in org_device_ids(connection, org_id, root_key)]
    outdated = outdated_devices(connection, devices, TASK_MODEL)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated[:MAX_DETAIL_DEVICES]})
