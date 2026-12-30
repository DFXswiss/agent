"""Why check H4b refused a `subagent.request`, and what is allowed (ADR-4487, contracts/changes/CHILD-REFUSED.md).

The closed list of error codes names no parameter, so the answer of a refusal carries `child_refused`: the reason, the
agent program and the access kind the child would run on, and the models they allow. The runner turns it into the
sentence the session reads (`agent_runner.operations.child_refusal`). The hub decides nothing here: `refused` is built
where H4b refuses (`agent_hub.operations.register._combination_refusal`), from the lists that check judged by.

- `outside_combination` (`params_invalid`): the task is pinned to a combination, and the named model is none its access
  kind runs (`combinations.model_allowed`). `models` are those it does run (`combinations.models_of`).
- `not_offered` (`model_not_allowed`): the task has no pin, and no access kind of the catalog offers the named model
  (`ModelCatalog.offered`). `models` are those the catalog offers.
- `implementer_program` (`combination_unavailable`): a Review 1 has to run the implementer's agent program
  (`agent_hub.agents.implementer`), and no device of the workgroup opens an access of it. No model is allowed or
  refused, so `models` is empty.

The answer names it only to a device whose runner announced `child.refusal`, because the parser of an older runner
refuses every field it does not know, and not on a repetition of the registration, which answers the code alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from agent_hub.agents import combinations
from agent_hub.agents.combinations import Combination
from agent_hub.config import ModelCatalog

FIELD = "child_refused"
"""The field of the answer that names the refusal (module docstring)."""
OUTSIDE, NOT_OFFERED, IMPLEMENTER = "outside_combination", "not_offered", "implementer_program"
CODES = {OUTSIDE: "params_invalid", NOT_OFFERED: "model_not_allowed", IMPLEMENTER: combinations.UNAVAILABLE}
"""The error code of each reason."""
MAX_MODELS = 64
"""The most models an answer names (`maxItems` of the contract)."""


@dataclass(frozen=True)
class Refused:
    """One refusal of H4b (module docstring)."""

    reason: str
    program: str | None = None
    """The agent program the child would run; None for a task without a pin."""
    kind: str | None = None
    """The access kind it would run on; None for a task without a pin."""
    models: tuple[str, ...] = ()

    @property
    def decision(self) -> tuple[str, str]:
        """The state and the error code of the refusal."""
        return "rejected", CODES[self.reason]

    def as_json(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "agent_program": self.program,
            "access_kind": self.kind,
            "models": list(self.models[:MAX_MODELS]),
        }


def outside(catalog: ModelCatalog, held: Combination) -> Refused:
    """The refusal of a model outside the task's combination `held`."""
    return Refused(OUTSIDE, held.program, held.kind, combinations.models_of(catalog, held))


def not_offered(catalog: ModelCatalog) -> Refused:
    """The refusal of a model the catalog offers for no access kind, for a task without a pin."""
    return Refused(NOT_OFFERED, models=_distinct(model for kind in catalog.allowed.values() for model in kind))


def field(refused: Refused | None, decided: tuple[str, str | None], *, announced: bool) -> dict[str, Any]:
    """`{child_refused: ...}` while the decision written is still this refusal (`decided`), only to a device that
    announced `child.refusal` (`announced`); empty otherwise."""
    if refused is None or not announced or decided != refused.decision:
        return {}
    return {FIELD: refused.as_json()}


def _distinct(models: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(models))
