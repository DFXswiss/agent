"""The provider families of the model accesses (ADR-791): a session is bound to one for its whole lifetime.

- `FAMILIES`: the family of each model access - the owner's subscription and API key and the organization's
  subscriptions (reported as `subscription`) are `claude`, DFX access over OpenRouter (`platform`) is `openrouter`.
- `foreign(catalog, family, model)`: `model` is one the catalog allows only for access kinds of the other family - a
  conversation on it cannot continue on `family` (the runner's twin is `agent_runner.model.access.foreign`).
"""

from __future__ import annotations

from agent_hub.config import ModelCatalog

FAMILIES = {"subscription": "claude", "api_key": "claude", "platform": "openrouter"}


def _serves(catalog: ModelCatalog, family: str, model: str) -> bool:
    return any(model in catalog.allowed.get(kind, ()) for kind, owner in FAMILIES.items() if owner == family)


def foreign(catalog: ModelCatalog, family: str, model: str | None) -> bool:
    """`model` belongs to another family than `family` (module docstring); None (the family's default) never does."""
    if model is None or _serves(catalog, family, model):
        return False
    return any(_serves(catalog, other, model) for other in set(FAMILIES.values()) - {family})
