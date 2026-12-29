"""The day a provider retires a model, one rule for the models of every agent program (ADR-1027 amendment of
2026-12-29).

A model ends on the day its provider names (`retires`, `YYYY-MM-DD`: of the model catalog for the first program,
`agent_hub.config.ModelCatalog`; of `agent_hub.agents.programs.FAMILY_MODELS` for the others). From that day (UTC) on no
access kind offers it, no request may name it, and every model stored before - a task's, a role's, a setting's, a
workgroup's default, a session's binding - is passed over (`agent_hub.models.access.running`,
`agent_hub.agents.programs.session_model`): the session runs the next model named for it, else its program's default,
and never fails for the day.
"""

from __future__ import annotations

from datetime import UTC, datetime


def today() -> str:
    """The day now (UTC) as `YYYY-MM-DD`."""
    return datetime.now(UTC).date().isoformat()


def ended(day: str | None) -> bool:
    """The provider retired the model whose end day is `day` (None: it named none)."""
    return day is not None and day <= today()
