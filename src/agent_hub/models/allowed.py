"""The check of a task's model (KONZEPT E-57, ADR-641 section 1), apart from `agent_hub.models.choice` so that the task
service can use it without importing the writes that need the task service.

`check(catalog, model_id)`: a chosen model must be one the catalog allows for some access kind (the union of
`/v1/config.models`, as `PUT /v1/me/settings` checks it for `auto`): else `400 params_invalid` at `/model_id`; null (the
owner's default) always passes.
"""

from __future__ import annotations

from agent_hub.config import ModelCatalog
from agent_hub.errors import HubError


def check(catalog: ModelCatalog, model_id: str | None) -> None:
    """`400 params_invalid` at `/model_id` for a model the catalog allows for no access kind (module docstring)."""
    if model_id is not None and not catalog.offered(model_id):
        raise HubError("params_invalid", detail={"pointers": ["/model_id"]})
